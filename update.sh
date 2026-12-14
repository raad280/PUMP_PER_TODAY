#!/usr/bin/env bash
# One-click update:  stop the bot, then:  ./update.sh pump-alert-bot.zip
set -e
ZIP="${1:-pump-alert-bot.zip}"
BOT="$(cd "$(dirname "$0")" && pwd)"
[ -f "$ZIP" ] || { echo "zip not found: $ZIP"; exit 1; }
TMP=$(mktemp -d); KEEP=$(mktemp -d)
unzip -q -o "$ZIP" -d "$TMP"
[ -d "$TMP/pump-alert-bot/src" ] || { echo "zip layout unexpected"; exit 1; }
cp config.json blacklist.json .env "$KEEP/" 2>/dev/null || true
[ -d data ] && cp -R data "$KEEP/"
cp -R "$TMP/pump-alert-bot/." "$BOT/"
cp "$KEEP"/config.json "$KEEP"/blacklist.json "$KEEP"/.env "$BOT/" 2>/dev/null || true
[ -d "$KEEP/data" ] && cp -R "$KEEP/data" "$BOT/"
rm -rf "$TMP" "$KEEP"
echo "Updated. Your config, token, blacklist and data were preserved. Run ./start.sh"
