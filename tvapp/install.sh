#!/bin/bash
# Installs "My Home" on the LG TV as a real app, so the home screen opens full screen
# with no browser bar. Run it once, and again if the Mac's address on the Wi-Fi changes.
#
# Before running, on the TV: open the Developer Mode app, sign in, turn on
# "Dev Mode Status" (the TV restarts), then turn on "Key Server".
set -e
cd "$(dirname "$0")"
CFG="$HOME/.lgtv-mcp/config.json"
TOOLS="$PWD/.tools/node_modules/.bin"

command -v node >/dev/null || { echo "Node.js isn't installed. Install it from nodejs.org, then run this again."; exit 1; }
[ -f "$CFG" ] || { echo "The TV hasn't been paired yet. Ask Claude to set up the TV first."; exit 1; }

# The TV's address and the hub's link come from the settings the hub already saved.
read -r TV_IP HUB_URL <<< "$(node -e '
  const os = require("os"), c = require(process.argv[1]);
  const net = c.host.split(".").slice(0, 3).join(".") + ".";
  let ip = "";
  for (const list of Object.values(os.networkInterfaces()))
    for (const a of list) if (a.family === "IPv4" && a.address.startsWith(net)) ip = a.address;
  if (!ip) { console.error("This Mac is not on the same Wi-Fi as the TV."); process.exit(1); }
  console.log(c.host, `http://${ip}:${process.env.LGTV_HUB_PORT || 8765}/tv?k=${c.hub_key}`);
' "$CFG")"
echo "TV: $TV_IP"
echo "Home screen: ${HUB_URL%%\?*}"

if [ ! -x "$TOOLS/ares-package" ]; then
  echo "Getting LG's install tools (one time, about a minute)..."
  npm install --silent --prefix "$PWD/.tools" @webos-tools/cli
fi

# Build the app with this Mac's address written into it.
rm -rf build && mkdir -p build && cp -R app build/app
sed -i '' "s#__HUB_TV_URL__#$HUB_URL#" build/app/index.html
"$TOOLS/ares-package" build/app -o build >/dev/null
IPK=$(ls build/*.ipk)

# Fetch the TV's developer key from its Key Server.
[ -d "$HOME/.ssh" ] || { mkdir -p "$HOME/.ssh"; chmod 700 "$HOME/.ssh"; }
KEYFILE="$HOME/.ssh/tv_webos"
if ! curl -sf -m 8 "http://$TV_IP:9991/webos_rsa" -o "$KEYFILE.new"; then
  rm -f "$KEYFILE.new"
  echo
  echo "Couldn't reach the TV's Key Server."
  echo "In the Developer Mode app on the TV, check that Dev Mode Status and Key Server both say ON, then run this again."
  echo "If both are on, macOS may be blocking Terminal: System Settings > Privacy & Security > Local Network, and switch Terminal on."
  exit 1
fi
mv "$KEYFILE.new" "$KEYFILE"; chmod 600 "$KEYFILE"

# The key is locked with the Passphrase the Developer Mode app shows (capital letters and digits).
PASS="${1:-}"
[ -n "$PASS" ] || read -r -p "Passphrase shown in the Developer Mode app on the TV: " PASS

# Tell LG's tools where the TV is and which key opens it.
"$TOOLS/ares-setup-device" -a tv -i "host=$TV_IP" -i "port=9922" -i "username=prisoner" -i "default=true" >/dev/null 2>&1 || true
"$TOOLS/ares-setup-device" -m tv -i "host=$TV_IP" -i "port=9922" -i "username=prisoner" -i "privatekey=tv_webos" -i "passphrase=$PASS" >/dev/null

"$TOOLS/ares-install" -d tv "$IPK"
"$TOOLS/ares-launch" -d tv com.derek.tvhome
echo
echo "Done. 'My Home' is installed and open on the TV."
echo "Developer Mode sessions expire; open the Developer Mode app on the TV now and then and press Extend, or the app is removed."
