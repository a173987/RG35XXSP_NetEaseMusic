#!/bin/bash
# Key setup: press HOME / A / B / X / Y once each.
# Writes keys.map next to the port scripts so every port shares the mapping.

SHDIR="$(cd "$(dirname "$0")" && pwd)"
APP="$SHDIR/ncm"
LOG="$APP/ncm.log"

mkdir -p "$APP" 2>/dev/null
: > "$LOG"
exec >> "$LOG" 2>&1

echo "[keysetup] start $(date '+%H:%M:%S')"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[keysetup] ERROR python3 missing"; sleep 5; exit 1
fi
if ! command -v ffplay >/dev/null 2>&1; then
  echo "[keysetup] ERROR ffplay missing"; sleep 5; exit 1
fi

pkill -9 -f "ncm_app.py" 2>/dev/null
pkill -9 -x ffplay 2>/dev/null

# 2 minute fallback: a stalled ffplay or a dead input device must not hang here
(
  sleep 130
  echo "[keysetup] watchdog: 130s reached"
  pkill -9 -f "ncm_keysetup.py" 2>/dev/null
  pkill -9 -x ffplay 2>/dev/null
) &
WD=$!

python3 "$APP/ncm_keysetup.py" "$APP" 2>>"$LOG" \
  | ffplay -f rawvideo -pixel_format bgr24 -video_size 640x480 -i - -noborder -loglevel quiet >/dev/null 2>&1

kill $WD 2>/dev/null

pkill -9 -x ffplay 2>/dev/null
echo "[keysetup] done $(date '+%H:%M:%S')"
exit 0
