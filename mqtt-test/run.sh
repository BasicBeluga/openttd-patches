#!/bin/bash
# Run a headless server on a sample map with test AIs, recording all MQTT traffic.
# Usage: mqtt-test/run.sh [duration seconds, default 360] [number of AIs, default 3] [seed, default 12345]
# Set SPEED=<percent> to fast-forward (0 = as fast as possible, default 100).
# Set VEHICLE_EVENTS=1 to publish vehicle arrive/depart events (high volume).
# Set TIMETABLE=1 to give the AI companies JGRPP automatic timetables and auto-separation;
#   company 3 (if present) uses scheduled dispatch instead (DISPATCH_DAYS=<period>, default 30).
# Set CARGODIST=<manual|asymmetric|symmetric> for the passenger and mail distribution (default symmetric).
# Set RAIL_AI=1 to add a RailTestAI company (passenger rail to a hub, with feeder buses) after the bus AIs.
# Set FREIGHT_AI=<n> to add n FreightTestAI companies (trucks between industries, following production chains).
# Set CARGODIST_FREIGHT=<manual|asymmetric|symmetric> for the distribution of all other cargos (default: the config's, manual).
# Set CFG=<file> to use another config next to test.cfg, e.g. CFG=steeltown.cfg (FIRS 5, Steeltown economy).
# Set LOAD=<savegame> to resume a saved map (its AIs restart from the save) instead of generating one.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
OPENTTD="${OPENTTD:-$HERE/../build/openttd}"
DURATION="${1:-360}"; NUM_AI="${2:-3}"; SEED="${3:-12345}"
OUT="${OUT:-$HERE/out}"

mkdir -p "$OUT"
if grep -q '^\[newgrf\]' "$HERE/${CFG:-test.cfg}" && [ -z "$(ls -A "$HERE/newgrf" 2>/dev/null)" ]; then
  echo "${CFG} needs NewGRFs in $HERE/newgrf/ (see the comment at the top of ${CFG})" >&2; exit 1
fi
# ai/ and game/ next to test.cfg are found automatically.

pgrep -x mosquitto >/dev/null || mosquitto -d -c "$HERE/mosquitto.conf"
sleep 1
mosquitto_sub -v -t 'openttd/#' > "$OUT/mqtt.log" 2>&1 &
SUB=$!

FIFO="$OUT/console.fifo"; rm -f "$FIFO"; mkfifo "$FIFO"
FREIGHT="${FREIGHT_AI:-0}"
if [ -n "$LOAD" ]; then MAP_ARGS=(-g "$LOAD"); NUM_AI=0; RAIL_AI=0; FREIGHT=0; else MAP_ARGS=(-G "$SEED"); fi
RAIL=$([ "${RAIL_AI:-0}" = "1" ] && echo 1 || echo 0)
TOTAL_AI=$((NUM_AI + RAIL + FREIGHT))
"$OPENTTD" -D -x -c "$HERE/${CFG:-test.cfg}" "${MAP_ARGS[@]}" ${OTTD_ARGS:-} < "$FIFO" > "$OUT/server.log" 2>&1 &
SERVER=$!
exec 3>"$FIFO"
# One console command at a time: the dedicated server polls stdin for readiness but reads it through a buffered
# stream, so a line that arrives together with the one before stays unread until more input comes.
cmd() { echo "$1" >&3; sleep 0.3; }
sleep 8
cmd "mqtt connect 127.0.0.1 1883 openttd"
sleep 2
[ "${VEHICLE_EVENTS:-0}" = "1" ] && cmd "mqtt vehicle_events on"
# Start the AIs while paused, so company settings are in place before they build anything.
[ "$TOTAL_AI" -gt 0 ] && cmd "pause" && sleep 1
case "${CARGODIST:-symmetric}" in manual) DIST=0;; asymmetric) DIST=1;; symmetric) DIST=2;; *) DIST="$CARGODIST";; esac
cmd "setting linkgraph.distribution_pax $DIST"
cmd "setting linkgraph.distribution_mail $DIST"
if [ -n "$CARGODIST_FREIGHT" ]; then
  case "$CARGODIST_FREIGHT" in manual) FDIST=0;; asymmetric) FDIST=1;; symmetric) FDIST=2;; *) FDIST="$CARGODIST_FREIGHT";; esac
  cmd "setting linkgraph.distribution_default $FDIST"
fi
for ((i = 0; i < NUM_AI; i++)); do cmd "start_ai BusTestAI"; sleep 1; done
[ "$RAIL" = "1" ] && cmd "start_ai RailTestAI" && sleep 1
for ((i = 0; i < FREIGHT; i++)); do cmd "start_ai FreightTestAI"; sleep 1; done
if [ "${TIMETABLE:-0}" = "1" ]; then
  for ((i = 1; i <= TOTAL_AI; i++)); do
    cmd "company_setting $i vehicle.auto_timetable_by_default 1"
    sep=1; [ "$i" = "3" ] && sep=0
    cmd "company_setting $i vehicle.auto_separation_by_default $sep"
  done
  sleep 1
fi
[ "$TOTAL_AI" -gt 0 ] && cmd "unpause"
cmd "game_speed ${SPEED:-100}"
echo "Running for ${DURATION}s..."
if [ "${TIMETABLE:-0}" = "1" ] && [ "$NUM_AI" -ge 3 ]; then
  # Company 3 keeps opening routes: give each new one a dispatch schedule, a few times during the run.
  STEP=$((DURATION / 4)); [ "$STEP" -lt 1 ] && STEP=1
  for ((t = 0; t < 3; t++)); do
    sleep "$STEP"; cmd "scheduled_dispatch 3 ${DISPATCH_DAYS:-30}"
  done
  sleep $((DURATION - 3 * STEP))
else
  sleep "$DURATION"
fi
cmd "save ${SAVE_NAME:-sample_map}"
sleep 3
cmd "quit"
exec 3>&-
wait "$SERVER" || true
sleep 1; kill "$SUB" 2>/dev/null || true
rm -f "$FIFO"
python3 "$HERE/analyze.py" "$OUT/mqtt.log"
