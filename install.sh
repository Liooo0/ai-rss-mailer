#!/bin/bash
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="${AI_RSS_MAILER_HOME:-$HOME/.local/share/ai-rss-mailer}"
mkdir -p "$APP_DIR"
cp "$SRC_DIR/rss_mailer.py" "$SRC_DIR/bridge_feeds.py" "$SRC_DIR/feeds.opml" "$APP_DIR/"
chmod +x "$APP_DIR/rss_mailer.py" "$APP_DIR/bridge_feeds.py"

echo "== SMTP Configuration =="
read -r -p "SMTP host [smtp.gmail.com]: " SMTP_HOST
SMTP_HOST="${SMTP_HOST:-smtp.gmail.com}"
read -r -p "SMTP port [465]: " SMTP_PORT
SMTP_PORT="${SMTP_PORT:-465}"
read -r -p "SMTP account (email): " SMTP_USER
read -r -p "Recipient email [$SMTP_USER]: " MAIL_TO
MAIL_TO="${MAIL_TO:-$SMTP_USER}"

if security find-generic-password -s ai-rss-mailer -w >/dev/null 2>&1; then
  echo "Keychain entry ai-rss-mailer already exists, skipping."
else
  read -r -s -p "SMTP app password (hidden): " APP_PASS; echo
  security add-generic-password -U -a "$USER" -s ai-rss-mailer -w "$APP_PASS"
  unset APP_PASS
fi

PLIST="$HOME/Library/LaunchAgents/com.ai-rss-mailer.agent.plist"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ai-rss-mailer.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$APP_DIR/rss_mailer.py</string>
    <string>--with-bridge</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>AI_RSS_MAILER_HOME</key><string>$APP_DIR</string>
    <key>SMTP_HOST</key><string>$SMTP_HOST</string>
    <key>SMTP_PORT</key><string>$SMTP_PORT</string>
    <key>SMTP_USER</key><string>$SMTP_USER</string>
    <key>MAIL_TO</key><string>$MAIL_TO</string>
  </dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$APP_DIR/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$APP_DIR/launchd.err.log</string>
</dict>
</plist>
PLIST_EOF

launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo "Installed. Test with: python3 $APP_DIR/rss_mailer.py --test"
