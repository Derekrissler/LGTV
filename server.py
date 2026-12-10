# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp>=2,<3", "aiowebostv>=2.0"]
# ///
"""LG webOS TV MCP server. Run with:  uv run server.py

Talks to the TV over the local network (same Wi-Fi as this machine).
First use: call tv_setup, then accept the pairing prompt on the TV.
Pairing key, IP and MAC addresses are saved in ~/.lgtv-mcp/config.json.

On start it also launches hub.py (the phone app and TV home screen) if that
isn't already running. Set LGTV_NO_HUB=1 to skip.
"""

import asyncio
import difflib
import functools
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Literal

import aiohttp
from aiowebostv import WebOsClient, endpoints as ep
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

CONFIG = Path(os.environ.get("LGTV_CONFIG", Path.home() / ".lgtv-mcp" / "config.json"))
mcp = MCPServer("lgtv")
_client: WebOsClient | None = None
_lock = asyncio.Lock()


def tool(fn):
    """Register an MCP tool whose errors reach Claude as readable messages
    (the SDK hides the text of anything that isn't a ToolError)."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
    return mcp.tool()(wrapper)


# ---------- config ----------
def load() -> dict:
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    if os.environ.get("LGTV_HOST"):
        cfg["host"] = os.environ["LGTV_HOST"]
    return cfg


def save(**updates) -> None:
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    cfg.update(updates)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2))
    CONFIG.chmod(0o600)


# ---------- hub (phone app + TV home screen, see hub.py) ----------
HUB_PORT = int(os.environ.get("LGTV_HUB_PORT", "8765"))
HUB_PID = CONFIG.parent / "hub.pid"


def hub_key() -> str:
    """Secret that goes in the phone/TV links so only your devices can use the hub."""
    key = load().get("hub_key")
    if not key:
        key = secrets.token_urlsafe(9)
        save(hub_key=key)
    return key


def lan_ip() -> str:
    """This Mac's address on the network the TV is on."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((load().get("host") or "192.168.1.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def hub_urls() -> dict:
    base, k = f"http://{lan_ip()}:{HUB_PORT}", hub_key()
    return {"phone": f"{base}/?k={k}", "tv": f"{base}/tv?k={k}", "pair": f"{base}/pair?k={k}"}


def hub_running() -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", HUB_PORT)) == 0


def hub_code_stamp() -> str:
    """Identifies the hub code on disk, so a hub still running older code can be spotted."""
    here = Path(__file__).parent
    return "-".join(str(int((here / f).stat().st_mtime)) for f in ("hub.py", "server.py"))


def hub_is_current() -> bool:
    """True when the hub that is answering was started from the code now on disk."""
    try:
        url = f"http://127.0.0.1:{HUB_PORT}/api/version?k={hub_key()}"
        with urllib.request.urlopen(url, timeout=2) as r:
            return json.loads(r.read()).get("stamp") == hub_code_stamp()
    except Exception:
        return False  # no answer, or a hub too old to know the question


def stop_hub() -> None:
    """Stop every running copy of the hub, not just the one this process started: a copy
    left over from an earlier session would otherwise keep the port and keep serving old code."""
    hub = str(Path(__file__).parent / "hub.py")
    if HUB_PID.exists():
        try:
            os.kill(int(HUB_PID.read_text()), signal.SIGTERM)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    for sig in ("-TERM", "-KILL"):
        subprocess.run(["pkill", sig, "-f", hub], capture_output=True)
        for _ in range(25):
            if not hub_running():
                return
            time.sleep(0.1)


HUB_AGENT = "com.derek.lgtv-hub"  # the autostart entry that hub.sh autostart-on installs


def hub_autostarts() -> bool:
    """True when macOS itself keeps the hub running (see hub.sh autostart-on)."""
    return (Path.home() / "Library" / "LaunchAgents" / f"{HUB_AGENT}.plist").exists()


def start_hub(restart: bool = False) -> str:
    """Make sure the hub is running the code that is on disk.

    With autostart on, macOS owns the hub: this only asks macOS to restart it, and never
    starts a second copy (two copies would fight over the port). Otherwise hub.py is started
    as its own process, which keeps running after this server exits."""
    hub = Path(__file__).parent / "hub.py"
    if not hub.exists():
        return "hub.py is missing"
    if hub_running() and not restart and hub_is_current():
        return "already running"
    if hub_autostarts():
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{HUB_AGENT}"],
                       capture_output=True)
        for _ in range(60):
            if hub_running() and hub_is_current():
                return "restarted"
            time.sleep(0.25)
        return "asked macOS to restart it, but it hasn't come up yet"
    if hub_running():
        stop_hub()
        if hub_running():
            return "couldn't stop the old hub"
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    log = open(CONFIG.parent / "hub.log", "a")
    proc = subprocess.Popen([sys.executable, str(hub)], cwd=hub.parent, stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log, start_new_session=True)
    HUB_PID.write_text(str(proc.pid))
    return "started"


# ---------- discovery ----------
def discover(timeout: float = 3.0) -> list[str]:
    """Find LG webOS TVs on the local network with SSDP."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\nMX: 2\r\n'
        "ST: urn:lge-com:service:webos-second-screen:1\r\n\r\n"
    ).encode()
    found: list[str] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.sendto(msg, ("239.255.255.250", 1900))
            while True:
                _, (ip, _port) = s.recvfrom(2048)
                if ip not in found:
                    found.append(ip)
        except OSError:  # timeout or no network
            pass
    return found


# ---------- connection ----------
async def tv() -> WebOsClient:
    """Return a connected client, (re)connecting if needed."""
    global _client
    async with _lock:
        if _client and _client.is_connected():
            return _client
        cfg = load()
        if not cfg.get("host"):
            raise ToolError("No TV configured yet. Run tv_setup first.")
        _client = WebOsClient(cfg["host"], cfg.get("client_key"), connect_timeout=5)
        try:
            await _client.connect()
        except Exception as e:
            _client = None
            raise ToolError(
                f"Can't reach the TV at {cfg['host']} ({type(e).__name__}: {e}). "
                "It may be off (try tv_power_on) or its IP changed (run tv_setup)."
            ) from e
        save(host=cfg["host"], client_key=_client.client_key,
             macs=list(_client.mac_addresses.values()) or cfg.get("macs", []))
        return _client


async def wake() -> str:
    """Send the wake signal every way that can reach a sleeping TV: the general
    broadcast, this network's own broadcast address, and the TV's address directly
    (macOS can send the general broadcast out of the wrong network interface)."""
    cfg = load()
    macs, host = cfg.get("macs") or [], cfg.get("host") or ""
    if not macs:
        return "No MAC address saved. Turn the TV on by hand once and run tv_setup."
    targets = ["255.255.255.255"]
    if host.count(".") == 3:
        targets += [host.rsplit(".", 1)[0] + ".255", host]
    client, sent = WebOsClient(host or "0.0.0.0"), 0
    for target in targets:
        for port in (9, 7):
            try:
                await client.turn_on(macs, broadcast_address=target, port=port)
                sent += 1
            except Exception:
                pass
    if not sent:
        return "Couldn't send the wake signal from this Mac."
    return ("Wake signal sent. Give it ~10 seconds. If the TV stays off, turn on "
            "'Turn on via Wi-Fi' in its settings: the TV switches its Wi-Fi off in standby without it.")


HOME_APP = "com.derek.tvhome"  # the installed "My Home" app (see tvapp/), if it has been installed


async def open_home(c: WebOsClient) -> str:
    """Show the custom home screen: the installed app when there is one (full screen, no
    browser bar), otherwise the same page in the TV's web browser."""
    if HOME_APP in by_id(await c.get_apps()):
        await c.launch_app(HOME_APP)
        return "app"
    await c.request(ep.OPEN, {"target": hub_urls()["tv"]})
    return "browser"


async def power_off() -> None:
    """Turn the TV off and drop the connection, so nothing mistakes the TV for still being on."""
    global _client
    c = await tv()
    await c.power_off()
    try:
        await asyncio.wait_for(c.disconnect(), 2)
    except Exception:
        pass
    _client = None


async def power_on() -> bool:
    """Turn the TV on and confirm it. Keeps trying for about 20 seconds, because a TV that
    was switched off moments ago ignores the wake signal until it has finished going to sleep.
    If the TV still holds a connection in standby, it is also asked directly."""
    for _ in range(6):
        c = _client
        if c and c.is_connected():
            try:
                await asyncio.wait_for(c.request(ep.POWER_ON), 2)
            except Exception:
                pass
        await wake()
        await asyncio.sleep(2.5)
        try:
            c = await asyncio.wait_for(tv(), 4)
            if (await asyncio.wait_for(c.get_power_state(), 2)).get("state") == "Active":
                return True
        except Exception:
            pass  # not awake yet
    return False


def by_id(items) -> dict:
    """The TV returns apps/inputs as a list of dicts; index them by id."""
    if isinstance(items, dict):
        return items
    return {x.get("id") or x.get("appId"): x for x in items or []}


# ---------- tools ----------
@tool
async def tv_setup(host: str | None = None) -> str:
    """Find and pair with the LG TV. The TV must be ON. A prompt appears on
    the TV screen the first time: accept it with the remote. Pass host (the
    TV's IP) to skip auto-discovery."""
    global _client
    if not host:
        found = await asyncio.to_thread(discover)
        if not found:
            return ("No LG TV found. Make sure it's on and on the same Wi-Fi, "
                    "or pass its IP (TV Settings > Network > Wi-Fi > Advanced).")
        if len(found) > 1:
            return f"Found several TVs: {found}. Call tv_setup again with one as host."
        host = found[0]
    if _client:
        await _client.disconnect()
        _client = None
    client = WebOsClient(host, load().get("client_key"), connect_timeout=60)
    try:
        await client.connect()  # waits for the on-screen prompt
    except Exception as e:
        raise ToolError(f"Couldn't pair with {host} ({type(e).__name__}: {e}). Is the TV on, "
                        "and was the prompt accepted?") from e
    save(host=host, client_key=client.client_key, macs=list(client.mac_addresses.values()))
    _client = client
    info = client.tv_info.system or {}
    return f"Paired with {info.get('modelName', 'LG TV')} at {host}. MACs saved for power-on."


@tool
async def tv_status() -> dict:
    """Power state, current app, volume and mute."""
    c = await tv()
    app = await c.get_current_app()
    audio = await c.get_audio_status()
    return {
        "power": (await c.get_power_state()).get("state"),
        "current_app": app,
        "volume": audio.get("volume", (audio.get("volumeStatus") or {}).get("volume")),
        "muted": audio.get("mute", (audio.get("volumeStatus") or {}).get("muteStatus")),
    }


@tool
async def tv_power_on() -> str:
    """Turn the TV on with Wake-on-LAN. Needs one earlier tv_setup, and
    'Turn on via Wi-Fi' / 'Mobile TV On' enabled in the TV's settings."""
    if not load().get("macs"):
        return "No MAC address saved. Turn the TV on by hand once and run tv_setup."
    if await power_on():
        return "The TV is on."
    return ("The TV didn't wake after several tries. Check that 'Turn on via Wi-Fi' is on in its "
            "settings and that it is on the same Wi-Fi as this Mac.")


@tool
async def tv_power_off() -> str:
    """Turn the TV off."""
    await power_off()
    return "TV turning off."


@tool
async def tv_screen(on: bool) -> str:
    """Turn only the screen off or on (audio keeps playing)."""
    c = await tv()
    await c.request(ep.TURN_ON_SCREEN if on else ep.TURN_OFF_SCREEN, {"standbyMode": "active"})
    return f"Screen {'on' if on else 'off'}."


@tool
async def tv_list_apps() -> list[dict]:
    """List installed apps (title and id)."""
    apps = by_id(await (await tv()).get_apps())
    return sorted(({"title": a.get("title"), "id": i} for i, a in apps.items()),
                  key=lambda a: (a["title"] or "").lower())


async def _find_app(c: WebOsClient, name: str) -> tuple[str, str]:
    apps = by_id(await c.get_apps())
    if name in apps:
        return name, apps[name].get("title", name)
    titles = {(a.get("title") or "").lower(): i for i, a in apps.items()}
    q = name.lower().strip()
    hit = titles.get(q) or next((i for t, i in titles.items() if q in t), None)
    if not hit:
        close = difflib.get_close_matches(q, titles, n=1, cutoff=0.6)
        hit = titles[close[0]] if close else None
    if not hit:
        raise ToolError(f"No app matching '{name}'. Installed: {sorted(t for t in titles if t)}")
    return hit, apps[hit].get("title", hit)


@tool
async def tv_launch_app(name: str, content_id: str | None = None,
                        params: dict | None = None) -> str:
    """Open an app by name or id, e.g. 'YouTube', 'Netflix', 'Spotify'.
    Optional deep link: content_id (app-specific string) and/or params
    (app-specific launch parameters)."""
    c = await tv()
    app_id, title = await _find_app(c, name)
    if content_id or params:
        payload: dict = {"id": app_id}
        if content_id:
            payload["contentId"] = content_id
        if params:
            payload["params"] = params
        await c.request(ep.LAUNCH, payload)
    else:
        await c.launch_app(app_id)
    return f"Opened {title}."


@tool
async def tv_youtube_search(query: str) -> str:
    """Open YouTube on the TV showing search results for a query."""
    from urllib.parse import quote
    # Same route the TV's voice search uses; confirmed working on the 50UN7000PUC.
    await youtube_open(await tv(), f"launch=voice&vq={quote(query)}")
    return f"Opened YouTube search for '{query}'."


@tool
async def tv_close_app(name: str) -> str:
    """Close a running app by name or id."""
    c = await tv()
    app_id, title = await _find_app(c, name)
    await c.close_app(app_id)
    return f"Closed {title}."


FIREPLACE_VIDEO = "_tbwzyXwIR8"  # "Quiet Christmas Night by the Fireplace": soft crackling fire, picked by Derek


async def youtube_open(c: WebOsClient, content_id: str) -> None:
    """Send YouTube to a video or search and get past whatever it puts in the way.

    YouTube may stop on its "who's watching" screen (sometimes on every launch), and from a
    cold start it may open its home page and drop the request. Nothing reports which
    happened, so this uses a key sequence that is safe in each case: OK picks the highlighted
    account if that screen is up, and Play undoes the pause OK causes when a video was
    already playing. After a cold start the request is sent a second time."""
    app_id, _ = await _find_app(c, "youtube")
    launch = {"id": app_id, "contentId": content_id}
    if not str(await c.get_current_app() or "").startswith("youtube"):
        await c.request(ep.LAUNCH, launch)
        await asyncio.sleep(7)
        await c.button("ENTER")
        await asyncio.sleep(2.5)
    await c.request(ep.LAUNCH, launch)
    await asyncio.sleep(5)
    await c.button("ENTER")
    await asyncio.sleep(1.2)
    await c.button("PLAY")


@tool
async def tv_youtube_play(video: str) -> str:
    """Play a specific YouTube video on the TV, given its URL or video id."""
    vid = video.split("v=")[-1].split("&")[0].split("/")[-1].split("?")[0]
    await youtube_open(await tv(), f"v={vid}")
    return f"Playing YouTube video {vid}."


@tool
async def tv_fireplace() -> str:
    """Put a crackling fireplace on the TV (a long YouTube fireplace video)."""
    await youtube_open(await tv(), f"v={load().get('fireplace_video', FIREPLACE_VIDEO)}")
    return "Fireplace is on."


@tool
async def tv_open_url(url: str) -> str:
    """Open a web page in the TV's browser."""
    await (await tv()).request(ep.OPEN, {"target": url})
    return f"Opened {url}."


@tool
async def tv_volume(level: int | None = None,
                    change: Literal["up", "down"] | None = None,
                    steps: int = 1,
                    mute: bool | None = None) -> str:
    """Set volume to a level (0-100), nudge it up/down by steps, and/or mute/unmute."""
    c = await tv()
    if mute is not None:
        await c.set_mute(mute)
    if level is not None:
        await c.set_volume(max(0, min(100, level)))
    if change:
        for _ in range(max(1, min(steps, 20))):
            await (c.volume_up() if change == "up" else c.volume_down())
    return f"Volume now {await c.get_volume()}" + (", muted" if mute else "")


@tool
async def tv_media(action: Literal["play", "pause", "stop", "rewind", "fast_forward"]) -> str:
    """Control playback of whatever is on screen."""
    await getattr(await tv(), action)()
    return f"Sent {action}."


@tool
async def tv_button(buttons: list[str], delay: float = 0.3) -> str:
    """Press remote buttons in order. Names: UP DOWN LEFT RIGHT ENTER BACK HOME
    MENU EXIT INFO GUIDE DASH 0-9 RED GREEN YELLOW BLUE PLAY PAUSE STOP
    REWIND FASTFORWARD CHANNELUP CHANNELDOWN VOLUMEUP VOLUMEDOWN MUTE."""
    c = await tv()
    for b in buttons[:50]:
        await c.button(b.upper())
        await asyncio.sleep(delay)
    return f"Pressed {' '.join(b.upper() for b in buttons[:50])}."


@tool
async def tv_type_text(text: str, press_enter: bool = False) -> str:
    """Type into the focused text field (the on-screen keyboard must be showing)."""
    c = await tv()
    await c.request(ep.INSERT_TEXT, {"text": text, "replace": 0})
    if press_enter:
        await c.request(ep.SEND_ENTER)
    return "Typed."


@tool
async def tv_inputs() -> list[dict]:
    """List inputs (HDMI ports etc.) with their ids and labels."""
    inputs = by_id(await (await tv()).get_inputs())
    return [{"id": i, "label": v.get("label"), "connected": v.get("connected")}
            for i, v in inputs.items()]


@tool
async def tv_set_input(name: str) -> str:
    """Switch input by id or label, e.g. 'HDMI_1' or 'PlayStation'."""
    c = await tv()
    inputs = by_id(await c.get_inputs())
    q = name.lower().replace(" ", "")
    for i, v in inputs.items():
        if q in (i.lower().replace("_", ""), i.lower(), (v.get("label") or "").lower().replace(" ", "")):
            await c.set_input(i)
            return f"Switched to {v.get('label') or i}."
    raise ToolError(f"No input '{name}'. Available: {[(i, v.get('label')) for i, v in inputs.items()]}")


@tool
async def tv_screenshot() -> Image:
    """Capture what is on the TV screen right now and return it as an image.
    Use this to see where you are before/after navigating with buttons.
    Copy-protected video (and some streaming apps) may come back black.
    The latest capture is also saved as screenshot.jpg next to this file."""
    c = await tv()
    res = await c.request("tv/executeOneShot", {})
    uri = res.get("imageUri")
    if not uri:
        raise ToolError(f"The TV didn't return a screenshot: {res}")
    async with aiohttp.ClientSession() as session:
        async with session.get(uri, ssl=False, timeout=aiohttp.ClientTimeout(total=10)) as r:
            r.raise_for_status()
            data = await r.read()
    fmt = "png" if data[:4] == b"\x89PNG" else "jpeg"
    try:
        (Path(__file__).parent / "screenshot.jpg").write_bytes(data)
    except OSError:
        pass
    return Image(data=data, format=fmt)


@tool
async def tv_notify(message: str) -> str:
    """Show a toast message on the TV screen."""
    await (await tv()).send_message(message)
    return "Shown."


@tool
async def tv_hub(action: Literal["links", "show_home", "show_phone_qr", "restart"] = "links") -> dict:
    """The hub serves the phone app and the custom TV home screen from this Mac.
    links: the phone and TV addresses. show_home: open the custom home screen on
    the TV. show_phone_qr: show a QR code on the TV to open the phone app.
    restart: restart the hub after its files change."""
    state = await asyncio.to_thread(start_hub, action == "restart")
    if state in ("started",):
        for _ in range(20):  # give it a moment to come up
            await asyncio.sleep(0.3)
            if hub_running():
                break
    urls = hub_urls()
    shown = None
    if action == "show_home":
        shown = await open_home(await tv())
    elif action == "show_phone_qr":
        await (await tv()).request(ep.OPEN, {"target": urls["pair"]})
    current = await asyncio.to_thread(hub_is_current)
    return {"hub": state, "running": hub_running(), "running_latest_code": current,
            **({"home_opened_in": shown} if shown else {}), **urls}


if __name__ == "__main__":
    if not os.environ.get("LGTV_NO_HUB"):
        try:
            start_hub()
        except Exception:
            pass  # the TV tools still work without the hub
    mcp.run()
