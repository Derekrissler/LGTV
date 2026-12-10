# LGTV

This is an MCP server that lets Claude control my LG TV. I got tired of looking for the remote, so now I just tell Claude what I want and it does it. It can turn the TV on and off, open apps, play YouTube videos, change the volume or input, and even screenshot the TV so Claude can see what's on.

It also comes with a phone remote and a custom home screen for the TV.

## Setup

Your Mac has to be on the same Wi-Fi as the TV.

1. Install uv with `brew install uv`
2. Add this to `mcpServers` in `claude_desktop_config.json` and restart Claude:
   ```json
   "lgtv": {
     "command": "/opt/homebrew/bin/uv",
     "args": ["run", "/path/to/LGTV/server.py"]
   }
   ```
   For Claude Code: `claude mcp add lgtv -- uv run /path/to/LGTV/server.py`
3. Turn the TV on, tell Claude "set up my TV", and accept the prompt on the TV.
4. If you want Claude to be able to turn the TV on, go to Settings > All Settings > Connection > Mobile Connection Management > TV On With Mobile and turn on "Turn on via Wi-Fi".

Everything gets saved in `~/.lgtv-mcp/config.json`. The weather on the home screen defaults to Columbus, so change `lat`, `lon` and `place` in there if you live somewhere else.

## Phone remote

Ask Claude for the hub link and open it on your phone (add it to your home screen). It has a remote pad that talks straight to the TV and a chat box that runs Claude Code with only the TV tools, so it uses your Claude subscription and no API key.

The hub starts on its own when Claude loads the server. Run `./hub.sh autostart-on` if you want it running every time you log in.

## TV home screen

The hub also serves a home screen for the TV with the time, weather and app tiles. To install it as an actual app on the TV:

1. Make a free account at https://webostv.developer.lge.com
2. On the TV, open the Developer Mode app, sign in, and turn on Dev Mode Status and Key Server
3. Run `./tvapp/install.sh` and type in the passphrase the TV shows

Developer Mode expires, so hit Extend in the app every so often or the TV deletes the app.
