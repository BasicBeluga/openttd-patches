#!/bin/bash
# Run a headless server on a sample map with test AIs, recording all MQTT traffic.
# Usage: mqtt-test/run.sh [duration seconds, default 360] [number of AIs, default 3] [seed, default 12345]
# Set SPEED=<percent> to fast-forward (0 = as fast as possible, default 100).
# Set VEHICLE_EVENTS=1 to publish vehicle arrive/depart events (high volume).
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
if [ -n "$LOAD" ]; then MAP_ARGS=(-g "$LOAD"); NUM_AI=0; else MAP_ARGS=(-G "$SEED"); fi
"$OPENTTD" -D -x -c "$HERE/test.cfg" "${MAP_ARGS[@]}" ${OTTD_ARGS:-} < "$FIFO" > "$OUT/server.log" 2>&1 &
SERVER=$!
exec 3>"$FIFO"
sleep 8
echo "mqtt connect 127.0.0.1 1883 openttd" >&3
sleep 2
echo "game_speed ${SPEED:-100}" >&3
[ "${VEHICLE_EVENTS:-0}" = "1" ] && echo "mqtt vehicle_events on" >&3
for ((i = 0; i < NUM_AI; i++)); do echo "start_ai BusTestAI" >&3; sleep 1; done
echo "Running for ${DURATION}s..."
sleep "$DURATION"
echo "save ${SAVE_NAME:-sample_map}" >&3
sleep 3
echo "quit" >&3
exec 3>&-
wait "$SERVER" || true
sleep 1; kill "$SUB" 2>/dev/null || true
rm -f "$FIFO"
python3 "$HERE/analyze.py" "$OUT/mqtt.log"
