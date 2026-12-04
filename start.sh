#!/bin/bash
# One-command launcher for macOS: caption service + public HTTPS link + one private link per person.
#   bash start.sh                          auto: picks the model that fits this Mac's memory
#   bash start.sh --profile mac_turbo      cpu | mac_small | mac_turbo | mac_large   (see: python3 profiles.py)
#   bash start.sh --viewers "Vidya,Rahul"  one private link each (more can be added on the Admin page)
#   bash start.sh --capture loopback       call audio only (default 'both' = call audio + your microphone)
#   bash start.sh --device "BlackHole"     capture the device whose name contains this
#   bash start.sh --cart-url "<link>"      also post captions into the Teams meeting
#   bash start.sh --commercial             company use: Opus-MT translator (Apache-2.0) instead of NLLB (non-commercial)
#   bash start.sh --local-only | --lan     no public link: this Mac only | same Wi-Fi
# Every start creates NEW links; old ones stop working. Needs macOS 12+ (Apple Silicon recommended).
cd "$(dirname "$0")" || exit 1
HERE="$(pwd)"
export PYTHONIOENCODING=utf-8 HF_HUB_DISABLE_SYMLINKS_WARNING=1 PYTORCH_ENABLE_MPS_FALLBACK=1

VIEWERS=""; PROFILE="auto"; CART=""; CAPTURE="both"; ASR=""; DEVICE=""; BEAM=""; PORT=8780
COMM=0; LOCAL=0; LAN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --viewers) VIEWERS="$2"; shift 2;;
    --profile) PROFILE="$2"; shift 2;;
    --cart-url) CART="$2"; shift 2;;
    --capture) CAPTURE="$2"; shift 2;;
    --asr-model) ASR="$2"; shift 2;;
    --device) DEVICE="$2"; shift 2;;
    --beam) BEAM="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    --commercial) COMM=1; shift;;
    --local-only) LOCAL=1; shift;;
    --lan) LAN=1; shift;;
    -h|--help) sed -n 2,11p "$0"; exit 0;;
    *) echo "Unknown option: $1 (try --help)"; exit 1;;
  esac
done

say() { printf '\033[36m%s\033[0m\n' "$1"; }
warn() { printf '\033[33m%s\033[0m\n' "$1"; }
fail() { printf '\n\033[31mERROR: %s\033[0m\n' "$1"; exit 1; }
getj() { curl -s -m 3 "$1" 2>/dev/null; }

[ "$(uname)" = "Darwin" ] || fail "start.sh is for macOS. On Windows use start.bat."

# ---- python + virtual environment -----------------------------------------------------------------
PY=""
for c in python3.12 python3.11 python3.13 python3; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
[ -n "$PY" ] || fail "Python 3 not found. Install it with:  brew install python@3.12   (or from python.org)"
if [ ! -x .venv/bin/python ]; then
  say "Creating Python environment (one time)..."
  "$PY" -m venv .venv || fail "Could not create the Python environment."
fi
PYV="$HERE/.venv/bin/python"
if ! "$PYV" -c "import faster_whisper, ctranslate2, sounddevice, scipy, transformers, torch" >/dev/null 2>&1; then
  say "Installing packages (first run, a few minutes)..."
  "$PYV" -m pip install --quiet --upgrade pip
  "$PYV" -m pip install -r requirements.txt || fail "Package install failed. Read the message above."
fi
ARCH="$(uname -m)"
if [ "$ARCH" = "arm64" ] && ! "$PYV" -c "import mlx_whisper" >/dev/null 2>&1; then
  say "Installing the Apple GPU speech engine..."
  "$PYV" -m pip install --quiet mlx-whisper || warn "mlx-whisper did not install; this Mac will use the CPU (slower)."
fi

# ---- call-audio device (BlackHole) -----------------------------------------------------------------
if [ "$CAPTURE" != "mic" ]; then
  if ! "$PYV" -c "import live_translate as L,sys; sys.exit(0 if any(d['kind']=='loopback' for d in L.capture_devices()) else 1)" 2>/dev/null; then
    warn "No call-audio device (BlackHole) found. Without it only your microphone can be captured."
    if command -v brew >/dev/null 2>&1; then
      printf "Install BlackHole 2ch now with Homebrew? [y/N] "; read -r ans
      if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
        brew install blackhole-2ch && warn "Installed. Restart this Mac's audio if it is not listed: sudo killall coreaudiod"
      fi
    fi
    "$PYV" -c "import live_translate as L; print(L.MAC_SETUP)"
    echo
  fi
fi

# ---- cloudflared (public link) ---------------------------------------------------------------------
CF=""
if [ "$LOCAL" = 0 ] && [ "$LAN" = 0 ]; then
  if command -v cloudflared >/dev/null 2>&1; then CF="$(command -v cloudflared)"
  elif [ -x tools/cloudflared ]; then CF="$HERE/tools/cloudflared"
  else
    say "Downloading cloudflared (public link helper, one time)..."
    mkdir -p tools
    [ "$ARCH" = "arm64" ] && A=arm64 || A=amd64
    if curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-$A.tgz" -o tools/cf.tgz \
       && tar -xzf tools/cf.tgz -C tools && chmod +x tools/cloudflared; then
      rm -f tools/cf.tgz; CF="$HERE/tools/cloudflared"
    else
      warn "Could not download cloudflared. Try: brew install cloudflared   Continuing without a public link."
    fi
  fi
fi

# ---- access tokens ----------------------------------------------------------------------------------
PORT_TRY=0
while lsof -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1 && [ $PORT_TRY -lt 10 ]; do PORT=$((PORT+1)); PORT_TRY=$((PORT_TRY+1)); done
INGEST=$((PORT+1))
LINES="$("$PYV" service.py --new-session "$VIEWERS" 2>/dev/null)"
ADMIN_TOK="$(printf '%s\n' "$LINES" | awk -F'|' '$1=="admin"{print $3}' | head -1)"
[ -n "$ADMIN_TOK" ] || fail "Could not create access tokens."

# ---- service (background; nothing is written to disk except timings) ---------------------------------
ARGS=(service.py --capture "$CAPTURE" --profile "$PROFILE" --web-port "$PORT" --ingest-port "$INGEST" --quiet)
[ "$LAN" = 1 ] && ARGS+=(--host 0.0.0.0)
[ "$COMM" = 1 ] && ARGS+=(--mt opus)
[ -n "$ASR" ] && ARGS+=(--asr-model "$ASR")
[ -n "$DEVICE" ] && ARGS+=(--device "$DEVICE")
[ -n "$BEAM" ] && ARGS+=(--beam "$BEAM")
[ -n "$CART" ] && ARGS+=(--cart-url "$CART")
SVCLOG="$(mktemp -t lbt_service)"
TUNLOG="$(mktemp -t lbt_tunnel)"
SVC=""; TUN=""
cleanup() {
  [ -n "$TUN" ] && kill "$TUN" 2>/dev/null
  [ -n "$SVC" ] && kill "$SVC" 2>/dev/null
  rm -f "$HERE/links.txt" "$HERE/public_url.txt" "$SVCLOG" "$TUNLOG"
}
trap cleanup EXIT INT TERM
say "Starting caption service..."
"$PYV" "${ARGS[@]}" >"$SVCLOG" 2>&1 &
SVC=$!
UP=0
for _ in $(seq 1 60); do
  kill -0 "$SVC" 2>/dev/null || { tail -20 "$SVCLOG"; fail "The caption service stopped. See the messages above."; }
  [ -n "$(getj "http://127.0.0.1:$PORT/api/health")" ] && { UP=1; break; }
  sleep 1
done
[ "$UP" = 1 ] || { tail -20 "$SVCLOG"; fail "The web server did not start in 60 s."; }

# ---- public link ------------------------------------------------------------------------------------
BASE=""
if [ -n "$CF" ]; then
  say "Opening public link..."
  for proto in http2 quic; do
    [ -n "$BASE" ] && break
    : >"$TUNLOG"
    "$CF" tunnel --no-autoupdate --protocol "$proto" --url "http://127.0.0.1:$PORT" >"$TUNLOG" 2>&1 &
    TUN=$!
    for _ in $(seq 1 30); do
      sleep 1
      BASE="$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' "$TUNLOG" | grep -v '^https://api\.' | head -1)"
      [ -n "$BASE" ] && break
    done
    [ -z "$BASE" ] && { kill "$TUN" 2>/dev/null; TUN=""; }
  done
  if [ -n "$BASE" ]; then
    OK=0
    for _ in $(seq 1 15); do
      [ -n "$(getj "$BASE/api/health")" ] && { OK=1; break; }; sleep 2
    done
    [ "$OK" = 1 ] || warn "(This Mac cannot open the public link yet; other people usually can. Test it from your phone.)"
  else
    warn "Could not open a public link (network blocks it?). Use --lan for same-Wi-Fi sharing. Continuing on this Mac only."
  fi
fi
[ -n "$BASE" ] && echo "$BASE" > "$HERE/public_url.txt"

# ---- links ------------------------------------------------------------------------------------------
LANIP=""
[ "$LAN" = 1 ] && LANIP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)"
OUT="Admin (you, this Mac):  http://127.0.0.1:$PORT/?token=$ADMIN_TOK"
while IFS='|' read -r role name tok; do
  [ "$role" = "viewer" ] || continue
  if [ -n "$BASE" ]; then OUT="$OUT"$'\n'"$name:  $BASE/?token=$tok"
  elif [ -n "$LANIP" ]; then OUT="$OUT"$'\n'"$name (same network):  http://$LANIP:$PORT/?token=$tok"
  else OUT="$OUT"$'\n'"$name (this Mac only):  http://127.0.0.1:$PORT/?token=$tok"; fi
done <<EOF2
$LINES
EOF2
printf '%s\n' "$OUT" > "$HERE/links.txt"
open "http://127.0.0.1:$PORT/?token=$ADMIN_TOK" 2>/dev/null

# ---- wait for models --------------------------------------------------------------------------------
say $'\nLoading models (first run downloads them; later starts take seconds).'
echo "Progress is also shown on the Admin page that just opened."
LAST=""; T0=$(date +%s)
while true; do
  kill -0 "$SVC" 2>/dev/null || { tail -20 "$SVCLOG"; fail "The caption service stopped while loading."; }
  S="$(getj "http://127.0.0.1:$PORT/api/status")"
  if [ -n "$S" ]; then
    R="$(printf '%s' "$S" | "$PYV" -c "import sys,json
s=json.load(sys.stdin)
print('ERR|'+str(s['error']) if s.get('error') else ('READY|' if s.get('ready') else 'WAIT|%s  |  %s MB downloaded' % (s.get('stage',''), s.get('downloaded_mb',0))))" 2>/dev/null)"
    case "$R" in
      ERR\|*) fail "Models did not load: ${R#ERR|}";;
      READY\|*) break;;
      WAIT\|*) LINE="  ${R#WAIT|}  |  $(( $(date +%s) - T0 )) s"; [ "$LINE" != "$LAST" ] && { echo "$LINE"; LAST="$LINE"; };;
    esac
  fi
  [ $(( $(date +%s) - T0 )) -gt 2700 ] && fail "Models took over 45 minutes. Check your internet connection and try again."
  sleep 3
done

echo
printf '\033[32m%s\033[0m\n' "=============== READY ==============="
printf '%s\n' "$OUT"
echo "(also saved in links.txt, which holds live links; do not share the file)"
warn "Share only the viewer links. Keep the Admin link to yourself. Add people and pick the model on the Admin page."
echo "Play the call / a Bahasa video through the Multi-Output Device; captions appear on the pages."
echo "Leave this window open. Press Ctrl+C to stop; links stop working and the temporary files are removed."
echo "======================================"
wait "$SVC"
