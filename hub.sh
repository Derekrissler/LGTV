#!/bin/bash
# Controls the LGTV hub: the program on this Mac that serves the phone remote and the TV home screen.
#
#   hub.sh status          is it running? is autostart on?
#   hub.sh start | stop | restart
#   hub.sh log             the last lines of its log
#   hub.sh autostart-on    start it at every login and bring it back if it ever stops
#   hub.sh autostart-off   undo that
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL=com.derek.lgtv-hub
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/.lgtv-mcp/hub.log"
PORT="${LGTV_HUB_PORT:-8765}"
UV="$(command -v uv || echo /opt/homebrew/bin/uv)"
DOMAIN="gui/$(id -u)"

running() { curl -sf -o /dev/null -m 3 "http://127.0.0.1:$PORT/static/remote-180.png"; }
managed() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }
wait_up() { for _ in $(seq 1 40); do running && return 0; sleep 0.5; done; return 1; }

status() {
  if running; then echo "Hub is RUNNING (port $PORT)"; else echo "Hub is NOT running"; fi
  if managed; then echo "Autostart is ON: it starts at login and comes back by itself if it stops"
  else echo "Autostart is off"; fi
}

case "${1:-status}" in
  status) status ;;
  start)
    if running; then echo "Already running."; exit 0; fi
    mkdir -p "$HOME/.lgtv-mcp"
    if managed; then launchctl kickstart "$DOMAIN/$LABEL"
    else nohup "$UV" run "$DIR/hub.py" >> "$LOG" 2>&1 & fi
    wait_up; status ;;
  stop)
    if managed; then echo "Autostart is on, so the hub would come straight back. Run: $0 autostart-off"; exit 1; fi
    pkill -f "$DIR/hub.py"; sleep 1; status ;;
  restart)
    if managed; then launchctl kickstart -k "$DOMAIN/$LABEL"
    else pkill -f "$DIR/hub.py"; sleep 1; mkdir -p "$HOME/.lgtv-mcp"; nohup "$UV" run "$DIR/hub.py" >> "$LOG" 2>&1 & fi
    sleep 1; wait_up; status ;;
  log) tail -n 40 "$LOG" ;;
  autostart-on)
    [ -x "$UV" ] || { echo "Can't find uv. Install it with: brew install uv"; exit 1; }
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.lgtv-mcp"
    cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$UV</string><string>run</string><string>$DIR/hub.py</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$(dirname "$UV"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
</dict>
</plist>
PLIST
    launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1
    pkill -f "$DIR/hub.py"; sleep 1          # hand over from any copy started by hand
    launchctl bootstrap "$DOMAIN" "$PLIST" || { echo "macOS refused to load it. Paste this output to Claude."; exit 1; }
    wait_up; status ;;
  autostart-off)
    launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1
    rm -f "$PLIST"
    echo "Autostart removed. The hub is stopped; '$0 start' runs it until the next restart of the Mac."
    status ;;
  *) echo "Usage: $0 status|start|stop|restart|log|autostart-on|autostart-off"; exit 1 ;;
esac
