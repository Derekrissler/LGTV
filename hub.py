# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp>=2,<3", "aiowebostv>=2.0", "aiohttp>=3.9"]
# ///
"""LGTV hub: the phone app, the TV home screen, and the bridge to Claude Code.

Runs on the Mac. Normally started automatically by server.py (the MCP server);
to run it by hand:  uv run hub.py

  http://<mac-ip>:8765/?k=<key>      phone app (add it to the iPhone home screen)
  http://<mac-ip>:8765/tv?k=<key>    TV home screen
  http://<mac-ip>:8765/pair?k=<key>  QR code for the phone, to show on the TV

Each phone message is handed to Claude Code (`claude -p`) with only the TV
tools from server.py available, so it runs on the Claude subscription.
"""

import asyncio
import glob
import json
import os
import secrets
import shutil
import signal
import sys
import time
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web
from aiowebostv import endpoints as ep

import server  # the MCP server module: reuse its TV connection and config

HERE = Path(__file__).parent
WEB = HERE / "web"
PORT = server.HUB_PORT
WORKDIR = server.CONFIG.parent / "chat"  # empty folder Claude Code runs in

SYSTEM_PROMPT = """You are the voice remote for an LG TV. The person talks to you from \
their phone, often by voice, and your reply may be read aloud.

Do what they ask with the lgtv tools, then answer in one short plain sentence: no \
markdown, no lists, no emoji. If a request is not about the TV, answer briefly anyway.

Ways of working:
- For YouTube searches use tv_youtube_search; for a specific video use tv_youtube_play.
- For a fireplace, a fire or "set the vibe", use tv_fireplace.
- If you are not sure what is on screen, call tv_screenshot and look before pressing buttons.
- If YouTube or Prime Video stops on a "who's watching" profile screen, pick the \
highlighted profile on YouTube, and "Heather" on Prime Video, by pressing ENTER.
- Never rent, buy or subscribe to anything. Stop at the title's page and say the price.
- Never open piracy sites.
- If the TV can't be reached, say so and suggest turning it on."""

DOCK_FIRST = ["youtube.leanback.v4", "netflix", "amazon", "hulu", "com.wbd.stream",
              "com.disney.disneyplus-prod", "com.apple.appletv", "com.peacock.tv",
              "spotify-beehive"]
DOCK_HIDE = ["com.webos.app.homeconnect", "com.webos.app.sportsteamsettings",
             "com.webos.app.discovery", "com.webos.app.photovideo", "com.webos.app.music",
             "com.lgshop.app", "com.volley.lgshell", "epoxyaisports",
             "com.twin.app.gamingportal", "com.webos.app.livetv",
             "com.derek.tvhome", "com.palmdts.devmode"]

_chat_lock = asyncio.Lock()
_session = {"id": None, "last": 0.0}
_weather = {"at": 0.0, "data": None}
_icons: dict[str, tuple[bytes, str]] = {}


# ---------- config ----------
def cfg() -> dict:
    server.hub_key()  # make sure the key exists
    return server.load()


urls = server.hub_urls


def find_claude() -> str | None:
    c = cfg().get("claude_path") or shutil.which("claude")
    if c:
        return c
    home = str(Path.home())
    for pat in [f"{home}/.local/bin/claude", f"{home}/.claude/local/claude",
                "/opt/homebrew/bin/claude", "/usr/local/bin/claude",
                f"{home}/.nvm/versions/node/*/bin/claude", f"{home}/.npm-global/bin/claude",
                f"{home}/.bun/bin/claude", f"{home}/.volta/bin/claude"]:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


# ---------- auth ----------
@web.middleware
async def auth(request: web.Request, handler):
    """Everything except the icon files needs the key, so other people on the
    Wi-Fi can't drive Claude or the TV. The key comes in the link, then a cookie."""
    if request.path.startswith("/static/"):
        return await handler(request)
    key = cfg()["hub_key"]
    given = request.query.get("k") or request.cookies.get("k") or request.headers.get("X-Key")
    if not given or not secrets.compare_digest(given, key):
        return web.Response(status=403, text="Open this from the link or QR code Claude gave you.")
    resp = await handler(request)
    if request.query.get("k") and not isinstance(resp, web.WebSocketResponse):
        resp.set_cookie("k", key, max_age=10 * 365 * 86400, httponly=True, samesite="Lax")
    return resp


# ---------- chat: phone -> Claude Code -> TV ----------
async def run_claude(text: str) -> str:
    claude = find_claude()
    if not claude:
        return ("Claude Code isn't installed where I can find it on the Mac. "
                'Add "claude_path" to ~/.lgtv-mcp/config.json.')
    WORKDIR.mkdir(parents=True, exist_ok=True)
    mcp_config = WORKDIR / "mcp.json"
    mcp_config.write_text(json.dumps({"mcpServers": {"lgtv": {
        "command": sys.executable, "args": [str(HERE / "server.py")],
        "env": {"LGTV_NO_HUB": "1", "LGTV_CONFIG": str(server.CONFIG)}}}}))
    if time.time() - _session["last"] > 30 * 60:  # start fresh after 30 quiet minutes
        _session["id"] = None
    cmd = [claude, "-p", text, "--output-format", "json",
           "--model", cfg().get("model", "haiku"),
           "--tools", "",  # no file, shell or web tools: TV tools only
           "--mcp-config", str(mcp_config), "--strict-mcp-config",
           "--allowedTools", "mcp__lgtv",
           "--append-system-prompt", SYSTEM_PROMPT]
    if _session["id"]:
        cmd += ["--resume", _session["id"]]
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(Path(claude).parent), "/opt/homebrew/bin",
                                   "/usr/local/bin", env.get("PATH", "/usr/bin:/bin")])
    async def run(argv):
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=WORKDIR, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            return await asyncio.wait_for(proc.communicate(), timeout=180)
        except asyncio.TimeoutError:
            proc.kill()
            return None

    got = await run(cmd)
    if got and not got[0].strip() and b"--tools" in got[1]:
        # Older Claude Code without --tools: block the built-in tools by name instead.
        i = cmd.index("--tools")
        got = await run(cmd[:i] + ["--disallowedTools", "Bash", "Read", "Edit", "Write", "Glob",
                                   "Grep", "WebFetch", "WebSearch", "Task", "NotebookEdit"] + cmd[i + 2:])
    if got is None:
        return "That took too long, so I stopped. Try again."
    out, err = got
    try:
        res = json.loads(out.decode() or "{}")
    except json.JSONDecodeError:
        res = {}
    if not res:
        _session["id"] = None
        tail = (err.decode() or out.decode()).strip()[-300:]
        return f"Claude Code didn't answer. {tail}"
    _session.update(id=res.get("session_id"), last=time.time())
    if res.get("is_error") and not res.get("result"):
        _session["id"] = None
        return f"Claude Code hit an error ({res.get('subtype') or res.get('terminal_reason')})."
    return (res.get("result") or "Done.").strip()


async def api_chat(request: web.Request) -> web.Response:
    if request.content_type == "application/json":
        text = ((await request.json()).get("text") or "").strip()
    else:  # plain text body, handy for an iOS Shortcut
        text = (await request.text()).strip()
    if not text:
        return web.json_response({"reply": "Say or type what you want the TV to do."})
    async with _chat_lock:
        reply = await run_claude(text[:2000])
    if "text/plain" in request.headers.get("Accept", ""):
        return web.Response(text=reply)
    return web.json_response({"reply": reply})


async def api_reset(request: web.Request) -> web.Response:
    _session["id"] = None
    return web.json_response({"ok": True})


# ---------- remote pad: phone -> TV directly, no AI in between ----------
PAD_BUTTONS = {"UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "MENU", "EXIT", "INFO",
               "PLAY", "PAUSE", "STOP", "REWIND", "FASTFORWARD", "VOLUMEUP", "VOLUMEDOWN",
               "MUTE", "CHANNELUP", "CHANNELDOWN"}


_power = {"last": None, "at": 0.0}


async def tv_state() -> str:
    return (await (await server.tv()).get_power_state()).get("state", "")


async def ws_remote(request: web.Request) -> web.WebSocketResponse:
    """One open line per phone, so swipes reach the TV without a new request each time.
    Messages: {t:"b",n:"UP"} button, {t:"m",dx,dy} pointer move, {t:"c"} click, {t:"s",dx,dy} scroll,
    {t:"k",text} set the TV's focused text field to this text, {t:"e",text} press Enter in it,
    {t:"p",on} power, {t:"h"} open the custom home screen."""
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)

    async def note(text: str) -> None:
        if not ws.closed:
            await ws.send_json({"note": text})

    async for msg in ws:
        if msg.type != aiohttp.WSMsgType.TEXT:
            continue
        try:
            m = json.loads(msg.data)
            kind = m.get("t")
            if kind == "p":
                want_on = m.get("on")
                if want_on is None:
                    # One power key, like a handset. A press soon after switching off means "on":
                    # the TV can still answer for a while as it goes to sleep, so asking it is unreliable.
                    if _power["last"] == "off" and time.time() - _power["at"] < 120:
                        want_on = True
                    else:
                        try:
                            want_on = await asyncio.wait_for(tv_state(), 2.5) != "Active"
                        except Exception:
                            want_on = True  # no answer: it is off
                if want_on:
                    _power.update(last="on", at=time.time())
                    await note("Turning the TV on. This can take up to 20 seconds.")

                    async def bring_up() -> None:
                        ok = await server.power_on()
                        if ok:
                            try:  # start on the custom home screen, when it is installed as an app
                                c2 = await server.tv()
                                if server.HOME_APP in server.by_id(await c2.get_apps()):
                                    await c2.launch_app(server.HOME_APP)
                            except Exception:
                                pass
                        await note("The TV is on." if ok else
                                   "The TV didn't wake. Check that Turn on via Wi-Fi is on in its settings.")
                    asyncio.create_task(bring_up())
                else:
                    await server.power_off()
                    _power.update(last="off", at=time.time())
                    await note("TV turning off.")
                continue
            c = await server.tv()
            if kind == "h":
                await server.open_home(c)
                await note("Opening your home screen.")
            elif kind == "b" and str(m.get("n", "")).upper() in PAD_BUTTONS:
                await c.button(str(m["n"]).upper())
            elif kind == "m":
                await c.move(int(m.get("dx", 0)), int(m.get("dy", 0)))
            elif kind == "c":
                await c.click()
            elif kind == "s":
                await c.scroll(int(m.get("dx", 0)), int(m.get("dy", 0)))
            elif kind in ("k", "e"):
                text = str(m.get("text", ""))[:500]
                app_id = str(await c.get_current_app() or "")
                if app_id.startswith("youtube"):
                    # YouTube draws its own keyboard and ignores typed text, so Enter
                    # runs the search through YouTube's own search link instead.
                    if kind == "k":
                        await note("YouTube: type here, then press Enter to search.")
                    elif text.strip():
                        await server.youtube_open(c, f"launch=voice&vq={quote(text.strip())}")
                        await note(f"Searching YouTube for {text.strip()}.")
                elif kind == "k":
                    await c.request(ep.INSERT_TEXT, {"text": text, "replace": True})
                else:
                    await c.request(ep.SEND_ENTER)
        except Exception as e:
            if not ws.closed:
                await ws.send_json({"error": str(e)})
    return ws


# ---------- TV home screen data ----------
async def api_apps(request: web.Request) -> web.Response:
    try:
        apps = server.by_id(await (await server.tv()).get_apps())
    except Exception as e:
        return web.json_response({"apps": [], "error": str(e)})
    c = cfg()
    order = c.get("dock") or (DOCK_FIRST + sorted(
        (i for i in apps if i not in DOCK_FIRST and i not in DOCK_HIDE),
        key=lambda i: (apps[i].get("title") or "").lower()))
    # Not an app: a tile that puts a crackling fireplace on (see api_launch).
    out = [{"id": "fireplace", "title": "Fireplace", "icon": False}]
    for i in order:
        a = apps.get(i)
        if a:
            title = (a.get("title") or i).split(":")[0].split(" - ")[0].strip()
            out.append({"id": i, "title": title, "icon": bool(a.get("largeIcon") or a.get("icon"))})
    return web.json_response({"apps": out})


async def api_icon(request: web.Request) -> web.Response:
    """Pass the TV's own app icon through, since the TV serves it with a private certificate."""
    app_id = request.query.get("id", "")
    if app_id not in _icons:
        apps = server.by_id(await (await server.tv()).get_apps())
        a = apps.get(app_id) or {}
        url = a.get("largeIcon") or a.get("icon") or ""
        if not url.startswith("http"):
            raise web.HTTPNotFound()
        async with aiohttp.ClientSession() as s:
            async with s.get(url, ssl=False, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    raise web.HTTPNotFound()
                _icons[app_id] = (await r.read(), r.headers.get("Content-Type", "image/png"))
    data, ctype = _icons[app_id]
    return web.Response(body=data, content_type=ctype.split(";")[0],
                        headers={"Cache-Control": "max-age=86400"})


async def api_launch(request: web.Request) -> web.Response:
    app_id = (await request.json()).get("id", "")
    try:
        if app_id == "fireplace":
            video = cfg().get("fireplace_video", server.FIREPLACE_VIDEO)
            await server.youtube_open(await server.tv(), f"v={video}")
            return web.json_response({"ok": True})
        await (await server.tv()).launch_app(app_id)
        return web.json_response({"ok": True})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)})


async def api_weather(request: web.Request) -> web.Response:
    c = cfg()
    lat, lon = c.get("lat", 39.9612), c.get("lon", -82.9988)  # Columbus, Ohio
    if time.time() - _weather["at"] > 600 or not _weather["data"]:
        url = ("https://api.open-meteo.com/v1/forecast"
               f"?latitude={lat}&longitude={lon}&timezone=auto&forecast_days=2"
               "&current=temperature_2m,weather_code,cloud_cover,is_day"
               "&daily=sunrise,sunset,temperature_2m_max,temperature_2m_min"
               f"&temperature_unit={c.get('units', 'fahrenheit')}")
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    d = await r.json()
            _weather.update(at=time.time(), data={
                "place": c.get("place", "Columbus"),
                "temp": round(d["current"]["temperature_2m"]),
                "code": d["current"]["weather_code"],
                "cloud": d["current"]["cloud_cover"],
                "high": round(d["daily"]["temperature_2m_max"][0]),
                "low": round(d["daily"]["temperature_2m_min"][0]),
                "sunrise": d["daily"]["sunrise"][0], "sunset": d["daily"]["sunset"][0]})
        except Exception:
            pass  # keep the last reading; the page copes with none
    return web.json_response(_weather["data"] or {})


# ---------- pages ----------
def page(name: str):
    async def handler(request: web.Request) -> web.Response:
        return web.Response(text=(WEB / name).read_text(), content_type="text/html",
                            headers={"Cache-Control": "no-cache"})
    return handler


async def manifest(request: web.Request) -> web.Response:
    return web.json_response({
        "name": "Remote", "short_name": "Remote", "display": "standalone",
        "start_url": f"/?k={cfg()['hub_key']}", "background_color": "#1f2023",
        "theme_color": "#1f2023",
        "icons": [{"src": "/static/remote-512.png", "sizes": "512x512", "type": "image/png"}]})


STAMP = server.hub_code_stamp()  # the code this process was started from


async def api_version(request: web.Request) -> web.Response:
    return web.json_response({"stamp": STAMP})


async def quit_fast(app: web.Application) -> None:
    """When told to stop, stop at once. The default is to wait for open connections to
    finish, and the phone's remote keeps one open, which would leave an old hub lingering."""
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, lambda: os._exit(0))


async def api_links(request: web.Request) -> web.Response:
    return web.json_response(urls())


def make_app() -> web.Application:
    app = web.Application(middlewares=[auth])
    app.on_startup.append(quit_fast)
    app.add_routes([
        web.get("/", page("phone.html")), web.get("/tv", page("tv.html")),
        web.get("/pair", page("pair.html")), web.get("/manifest.json", manifest),
        web.post("/api/chat", api_chat), web.post("/api/reset", api_reset),
        web.get("/api/apps", api_apps), web.get("/api/icon", api_icon),
        web.post("/api/launch", api_launch), web.get("/api/weather", api_weather),
        web.get("/api/links", api_links), web.get("/ws", ws_remote),
        web.get("/api/version", api_version),
        web.static("/static", WEB),
    ])
    return app


if __name__ == "__main__":
    print("Phone app:", urls()["phone"])
    print("TV screen:", urls()["tv"])
    web.run_app(make_app(), host="0.0.0.0", port=PORT, print=None)
