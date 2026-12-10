#!/bin/bash
# Run a headless server on a sample map with test AIs, recording all MQTT traffic.
# Usage: mqtt-test/run.sh [duration seconds, default 360] [number of AIs, default 3] [seed, default 12345]
# Set SPEED=<percent> to fast-forward (0 = as fast as possible, default 100).
# Set VEHICLE_EVENTS=1 to publish vehicle arrive/depart events (high volume).
# Set TIMETABLE=1 to give the AI companies JGRPP automatic timetables and auto-separation;
#   company 3 (if present) uses scheduled dispatch instead (DISPATCH_DAYS=<period>, default 30).
# Set CARGODIST=<manual|asymmetric|symmetric> for the passenger and mail distribution (default symmetric).
# Set RAIL_AI=1 to add a RailTestAI company (passenger rail to a hub, with feeder buses) after the bus AIs.
# Set SHARING_AI=1 to turn on road infrastructure sharing (with fees paid even in debt) and add a SharingTestAI
#   company, whose buses use the other companies' bus stops, so it pays them sharing fees.
# Set LOAD=<savegame> to resume a saved map (its AIs restart from the save) instead of generating one.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
OPENTTD="${OPENTTD:-$HERE/../build/openttd}"
DURATION="${1:-360}"; NUM_AI="${2:-3}"; SEED="${3:-12345}"
OUT="${OUT:-$HERE/out}"

mkdir -p "$OUT"
# ai/ and game/ next to test.cfg are found automatically.

pgrep -x mosquitto >/dev/null || mosquitto -d -c "$HERE/mosquitto.conf"
sleep 1
mosquitto_sub -v -t 'openttd/#' > "$OUT/mqtt.log" 2>&1 &
SUB=$!

FIFO="$OUT/console.fifo"; rm -f "$FIFO"; mkfifo "$FIFO"
if [ -n "$LOAD" ]; then MAP_ARGS=(-g "$LOAD"); NUM_AI=0; RAIL_AI=0; SHARING_AI=0; else MAP_ARGS=(-G "$SEED"); fi
RAIL=$([ "${RAIL_AI:-0}" = "1" ] && echo 1 || echo 0)
SHARING=$([ "${SHARING_AI:-0}" = "1" ] && echo 1 || echo 0)
TOTAL_AI=$((NUM_AI + RAIL + SHARING))
"$OPENTTD" -D -x -c "$HERE/test.cfg" "${MAP_ARGS[@]}" ${OTTD_ARGS:-} < "$FIFO" > "$OUT/server.log" 2>&1 &
SERVER=$!
exec 3>"$FIFO"
sleep 8
echo "mqtt connect 127.0.0.1 1883 openttd" >&3
sleep 2
[ "${VEHICLE_EVENTS:-0}" = "1" ] && echo "mqtt vehicle_events on" >&3
# Start the AIs while paused, so company settings are in place before they build anything.
[ "$TOTAL_AI" -gt 0 ] && echo "pause" >&3 && sleep 1
case "${CARGODIST:-symmetric}" in manual) DIST=0;; asymmetric) DIST=1;; symmetric) DIST=2;; *) DIST="$CARGODIST";; esac
echo "setting linkgraph.distribution_pax $DIST" >&3
echo "setting linkgraph.distribution_mail $DIST" >&3
for ((i = 0; i < NUM_AI; i++)); do echo "start_ai BusTestAI" >&3; sleep 1; done
[ "$RAIL" = "1" ] && echo "start_ai RailTestAI" >&3 && sleep 1
if [ "$SHARING" = "1" ]; then
  echo "setting economy.infrastructure_sharing[1] 1" >&3
  echo "setting economy.sharing_payment_in_debt 1" >&3
  echo "start_ai SharingTestAI" >&3; sleep 1
fi
if [ "${TIMETABLE:-0}" = "1" ]; then
  for ((i = 1; i <= TOTAL_AI; i++)); do
    echo "company_setting $i vehicle.auto_timetable_by_default 1" >&3
    sep=1; [ "$i" = "3" ] && sep=0
    echo "company_setting $i vehicle.auto_separation_by_default $sep" >&3
  done
  sleep 1
fi
[ "$TOTAL_AI" -gt 0 ] && echo "unpause" >&3
echo "game_speed ${SPEED:-100}" >&3
echo "Running for ${DURATION}s..."
if [ "${TIMETABLE:-0}" = "1" ] && [ "$NUM_AI" -ge 3 ]; then
  # Company 3 keeps opening routes: give each new one a dispatch schedule, a few times during the run.
  STEP=$((DURATION / 4)); [ "$STEP" -lt 1 ] && STEP=1
  for ((t = 0; t < 3; t++)); do
    sleep "$STEP"; echo "scheduled_dispatch 3 ${DISPATCH_DAYS:-30}" >&3
  done
  sleep $((DURATION - 3 * STEP))
else
  sleep "$DURATION"
fi
echo "save ${SAVE_NAME:-sample_map}" >&3
sleep 3
echo "quit" >&3
exec 3>&-
wait "$SERVER" || true
sleep 1; kill "$SUB" 2>/dev/null || true
rm -f "$FIFO"
python3 "$HERE/analyze.py" "$OUT/mqtt.log"
