#!/bin/bash
# NetEase Cloud Music - new UI (home / list / player / lyrics)
# The python app renders frames into ffplay and drives mpv over its IPC socket.

SHDIR="$(cd "$(dirname "$0")" && pwd)"
APP="$SHDIR/ncm"
LOG="$APP/ncm.log"
CONF="$APP/ncm.conf"

mkdir -p "$APP" 2>/dev/null
: > "$LOG"
exec >> "$LOG" 2>&1

say() { echo "[$(date '+%H:%M:%S')] $*"; echo "$*" > /dev/tty0 2>/dev/null; }
export HOME="${HOME:-/root}"

# ---- single instance ----
LOCK="$APP/ncm.pid"
if [ -f "$LOCK" ]; then
  OLD=$(cat "$LOCK" 2>/dev/null)
  case "$OLD" in
    ''|*[!0-9]*) ;;
    *) [ "$OLD" != "$$" ] && kill -0 "$OLD" 2>/dev/null && kill -9 "$OLD" 2>/dev/null ;;
  esac
fi
echo $$ > "$LOCK" 2>/dev/null

# ---- one-shot forced re-login ----
# a package can ship relogin.once; it wipes the saved cookie once
FORCE_RELOGIN=0
if [ -f "$APP/relogin.once" ]; then
  echo "[login] relogin.once found: clearing saved session"
  rm -f "$APP/cookie.txt" "$APP/uid.txt" 2>/dev/null
  rm -f "$APP/relogin.once" 2>/dev/null
  FORCE_RELOGIN=1
fi

# ---- config / volume ----
START_VOL=60
QRLOGIN=1
[ -f "$CONF" ] && . "$CONF"
# a forced re-login also ignores a cookie pasted into ncm.conf
if [ "${FORCE_RELOGIN:-0}" = "1" ]; then
  COOKIE=""
fi
echo "[login] conf cookie: $([ -n "$COOKIE" ] && echo set || echo empty), qr=$QRLOGIN, cookie_file=$([ -s "$APP/cookie.txt" ] && echo set || echo empty)"

VOLCTL=""
for c in "lineout volume" "digital volume" Master Playback PCM; do
  if amixer scontrols 2>/dev/null | grep -q "'$c'"; then VOLCTL="$c"; break; fi
done
if [ -n "$VOLCTL" ] && [ "${START_VOL:-0}" -gt 0 ] 2>/dev/null; then
  amixer -q sset "$VOLCTL" "${START_VOL}%" >/dev/null 2>&1
fi
echo "volume: [$VOLCTL] start=${START_VOL}%"

cleanup() {
  pkill -9 -f "ncm_app.py" 2>/dev/null
  pkill -9 -f "ncm_login.py" 2>/dev/null
  pkill -9 -x ffplay 2>/dev/null
  pkill -9 -x mpv 2>/dev/null
  rm -f "$APP/ncm.pid" /tmp/ncm_mpv.sock 2>/dev/null
}
trap 'cleanup; exit 0' TERM INT HUP

if ! command -v python3 >/dev/null 2>&1; then
  say "ERROR: python3 missing"; sleep 6; exit 1
fi
if ! command -v ffplay >/dev/null 2>&1; then
  say "ERROR: ffplay missing"; sleep 6; exit 1
fi

# ---- viewer helpers ----
# ffplay on this firmware does not always exit on EOF, so the viewer is started
# separately and killed by us; a fifo feeds it instead of a shell pipeline.
VIEW_FIFO=/tmp/ncm_view.pipe

viewer_start() {
  pkill -9 -x ffplay 2>/dev/null
  sleep 0.4
  rm -f "$VIEW_FIFO"
  mkfifo "$VIEW_FIFO" 2>/dev/null || return 1
  ffplay -f rawvideo -pixel_format bgr24 -video_size 640x480 -i "$VIEW_FIFO" \
    -noborder -loglevel quiet >/dev/null 2>&1 &
  VIEW_PID=$!
  sleep 1
  if ! kill -0 "$VIEW_PID" 2>/dev/null; then
    say "ERROR: ffplay died (EGL/fbdev)"
    return 2
  fi
  # keep a write end open for the whole session: ffplay must never see EOF
  # between the login screen and the app, otherwise it exits and the next
  # start fails with "mali-fbdev: Can't create EGL window surface"
  exec 3> "$VIEW_FIFO"
  return 0
}

viewer_stop() {
  exec 3>&- 2>/dev/null
  [ -n "$VIEW_PID" ] && kill -9 "$VIEW_PID" 2>/dev/null
  pkill -9 -x ffplay 2>/dev/null
  for _i in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -x ffplay >/dev/null 2>&1 || break
    sleep 0.2
  done
  rm -f "$VIEW_FIFO" 2>/dev/null
  VIEW_PID=""
}

# ---- one viewer for login + app ----
say "starting viewer"
if ! viewer_start; then
  say "ERROR: cannot create $VIEW_FIFO"
  cleanup
  exit 1
fi

COOKIE_FILE="$APP/cookie.txt"
if [ ! -s "$COOKIE_FILE" ] && [ -s "$APP/cookie.bak" ]; then
  cp "$APP/cookie.bak" "$COOKIE_FILE" 2>/dev/null
  say "restored cookie from cookie.bak"
fi

while : ; do
  if [ -z "$COOKIE" ] && [ ! -s "$COOKIE_FILE" ] && [ "$QRLOGIN" = "1" ]; then
    say "starting QR login"
    timeout 170 python3 "$APP/ncm_login.py" "$APP" > "$VIEW_FIFO" 2>>"$LOG"
    LOGIN_RC=$?
    case "$LOGIN_RC" in
      3) say "login skipped by user" ;;
      2) say "login closed by user" ;;
      *) say "login process rc=$LOGIN_RC" ;;
    esac
    if [ -s "$COOKIE_FILE" ]; then
      say "login ok"
      cp "$COOKIE_FILE" "$APP/cookie.bak" 2>/dev/null
    else
      say "login skipped/failed, continuing without account"
    fi
  fi

  say "starting app"
  ( sleep 1800; pkill -9 -f ncm_app.py 2>/dev/null ) &
  WD_APP=$!
  python3 "$APP/ncm_app.py" "$APP" > "$VIEW_FIFO" 2>>"$LOG"
  APP_RC=$?
  kill $WD_APP 2>/dev/null
  say "app rc=$APP_RC"

  # 4 = the user asked to switch account: drop the session and show the QR again
  if [ "$APP_RC" = "4" ]; then
    say "switching account: clearing session"
    rm -f "$COOKIE_FILE" "$APP/uid.txt" "$APP/liked.json" 2>/dev/null
    COOKIE=""
    pkill -9 -x mpv 2>/dev/null
    # the viewer must stay alive, otherwise the QR screen has nowhere to draw
    if ! kill -0 "$VIEW_PID" 2>/dev/null; then
      say "viewer died, restarting it"
      viewer_stop
      viewer_start || { say "ERROR: viewer restart failed"; break; }
    fi
    sleep 0.5
    continue
  fi
  break
done

viewer_stop
say "app exited"
cleanup
