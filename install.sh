#!/bin/bash
# One-paste installer for macOS:
#   curl -fsSL https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/install.sh | bash
set -e
DEST="$HOME/live-bahasa-translate"
echo "Installing to $DEST"
mkdir -p "$DEST"
TMP="$(mktemp -d)"
curl -fsSL https://github.com/JAYNILiiits/live-bahasa-translate/archive/refs/heads/main.zip -o "$TMP/r.zip"
unzip -q -o "$TMP/r.zip" -d "$TMP"
cp -R "$TMP"/live-bahasa-translate-main/. "$DEST"/
rm -rf "$TMP"
cd "$DEST"
chmod +x start.sh
exec bash start.sh "$@" </dev/tty
