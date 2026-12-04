#!/bin/bash
# Removes everything this project put on the Mac: the folder (with its Python environment and tools),
# downloaded models, and optionally BlackHole / cloudflared.
# One paste:  curl -fsSL https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/uninstall.sh | bash
# Or inside the folder:  bash uninstall.sh   (add --yes to skip the questions)
YES=0; [ "$1" = "--yes" ] && YES=1
if [ -f "$(dirname "$0")/service.py" ] 2>/dev/null; then DIR="$(cd "$(dirname "$0")" && pwd)"; else DIR="$HOME/live-bahasa-translate"; fi
ask() { [ "$YES" = 1 ] && return 0; printf '%s [y/N] ' "$1"; read -r a </dev/tty; [ "$a" = "y" ] || [ "$a" = "Y" ]; }
echo "This will delete:"
echo "  - $DIR (its Python environment, models and tools)"
echo "  - downloaded Whisper / NLLB / Opus-MT / Silero models in the Hugging Face cache"
ask "Continue?" || { echo "Cancelled."; exit 0; }
pkill -f service.py 2>/dev/null; pkill cloudflared 2>/dev/null; sleep 1
cd "$HOME" || exit 1
rm -rf "$DIR"
for d in "$HOME/.cache/huggingface/hub" "$HOME/.cache/torch/hub"; do
  [ -d "$d" ] && find "$d" -maxdepth 1 \( -iname "*whisper*" -o -iname "*nllb*" -o -iname "*opus-mt-id-en*" -o -iname "*silero*" \) -exec rm -rf {} +
done
rm -rf /tmp/lbt_* "${TMPDIR}"lbt_* 2>/dev/null
if command -v brew >/dev/null 2>&1 && ask "Also remove BlackHole and cloudflared (Homebrew)?"; then
  brew uninstall --ignore-dependencies blackhole-2ch cloudflared 2>/dev/null
  echo "Now delete the Multi-Output Device in Audio MIDI Setup and set your speakers as output in System Settings > Sound."
fi
echo "Everything removed. Storage is free again."
