#!/bin/sh
# Installa (o reinstalla) il controllo serale sul Mac: ogni 15 minuti launchd lancia
# «picwalk_ig.py serata», che dalle 18 prepara il post del giorno e lo carica su GitHub.
# Per toglierlo: launchctl bootout gui/$(id -u)/net.picwalk.instagram
set -e
CARTELLA="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/net.picwalk.instagram.plist"
REGISTRO="$HOME/Library/Logs/picwalk-instagram.log"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<FINE
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>net.picwalk.instagram</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$CARTELLA/picwalk_ig.py</string>
    <string>serata</string>
  </array>
  <key>WorkingDirectory</key><string>$CARTELLA</string>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><true/>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StandardOutPath</key><string>$REGISTRO</string>
  <key>StandardErrorPath</key><string>$REGISTRO</string>
</dict>
</plist>
FINE
launchctl bootout "gui/$(id -u)/net.picwalk.instagram" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "✓ Controllo serale attivo. Registro: $REGISTRO"
