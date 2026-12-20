#!/bin/bash
# Run a headless server on a sample map with test AIs, recording all MQTT traffic.
# Usage: mqtt-test/run.sh [duration seconds, default 360] [number of AIs, default 3] [seed, default 12345]
# Set SPEED=<percent> to fast-forward (0 = as fast as possible, default 100).
# Set VEHICLE_EVENTS=1 to publish vehicle arrive/depart events (high volume).
# Set HEATMAP=<off|daily|ticks> for how often vehicles are counted for vehicles/heatmap (default daily).
# Set TIMETABLE=1 to give the AI companies JGRPP automatic timetables and auto-separation;
#   company 3 (if present) uses scheduled dispatch instead (DISPATCH_DAYS=<period>, default 30).
# Set CARGODIST=<manual|asymmetric|symmetric> for the passenger and mail distribution (default symmetric).
# Set RAIL_AI=<n> to add n RailTestAI companies after the bus AIs: multi-track passenger main lines through several
#   towns, signalled, with express and local trains, an interchange between lines and feeder buses.
#   RAIL_TRACKS="<n> ..." sets the tracks per line of each company in turn: 2, 3, 4, or 0 for by town size
#   (default 0; e.g. RAIL_AI=3 RAIL_TRACKS="2 3 4"). Rail companies get a bigger script time slice
#   (SCRIPT_OPCODES, default 100000 opcodes a tick) and a station spread of 20, for joined interchange stations.
#   Planning a line takes game months: use SPEED=0 to see lines run.
#   RAIL_SHARING=1 turns on rail infrastructure sharing (fees paid even in debt): each rail company then also runs
#   open access trains on other companies' lines, paying them the rail sharing fee (RAIL_SHARING_FEE=<money per
#   day per 1000 tonnes of train>, default 25; at the game's default of 100 most open access trains lose money).
# Set SHARING_AI=1 to turn on road infrastructure sharing (with fees paid even in debt) and add a SharingTestAI
#   company, whose buses link other companies' bus stops in two towns, so it pays them sharing fees.
#   SHARING_FEE=<money per day> sets the road sharing fee a bus pays per day in another company's station
#   (default 25; the game's default of 100 costs more than any bus line earns, so the company goes bankrupt).
# Set FREIGHT_AI=<n> to add n FreightTestAI companies (trucks between industries, following production chains).
# Set CARGODIST_FREIGHT=<manual|asymmetric|symmetric> for the distribution of all other cargos (default: the config's, manual).
# Set CFG=<file> to use another config next to test.cfg, e.g. CFG=steeltown.cfg (FIRS 5, Steeltown economy).
# Set MAP_BITS=<n> to generate a 2^n x 2^n map (JGRPP allows up to 2^20 a side, 2^28 tiles); GEN_WAIT=<seconds>
#   to give generation time before connecting (default 8; about 240 for 4096x4096).
# Set LOAD=<savegame> to resume a saved map (its AIs restart from the save) instead of generating one.
#   A save paused when it was written is unpaused. Set ALLOW_MISSING_NEWGRF=1 to load one whose NewGRFs aren't all present
#   (they are disabled, as in single player: vehicles and industries from them may stop working).
# Set NEWGRFS=<list> to first download a save's NewGRFs from BaNaNaS, at its exact versions, with fetch_newgrf.py:
#   <list> is a file in newgrf/ without .tsv, e.g. NEWGRFS=green_co_1969 LOAD=<the Green & Co. save>.
#   Files already downloaded are checked, not fetched again.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
OPENTTD="${OPENTTD:-$HERE/../build/openttd}"
DURATION="${1:-360}"; NUM_AI="${2:-3}"; SEED="${3:-12345}"
OUT="${OUT:-$HERE/out}"

mkdir -p "$OUT"
CFG_FILE="${CFG:-test.cfg}"
if [ -n "$MAP_BITS" ]; then
  # The config must stay next to ai/ and game/, so the variant is written there (and ignored by git).
  VARIANT=".map$MAP_BITS-$CFG_FILE"
  if grep -q '^map_x' "$HERE/$CFG_FILE"; then
    sed -e "s/^map_x = .*/map_x = $MAP_BITS/" -e "s/^map_y = .*/map_y = $MAP_BITS/" "$HERE/$CFG_FILE" > "$HERE/$VARIANT"
  elif grep -q '^\[game_creation\]' "$HERE/$CFG_FILE"; then
    sed -e "/^\[game_creation\]/a map_x = $MAP_BITS\nmap_y = $MAP_BITS" "$HERE/$CFG_FILE" > "$HERE/$VARIANT"
  else
    { cat "$HERE/$CFG_FILE"; printf '[game_creation]\nmap_x = %s\nmap_y = %s\n' "$MAP_BITS" "$MAP_BITS"; } > "$HERE/$VARIANT"
  fi
  CFG_FILE="$VARIANT"
fi
if [ -n "$NEWGRFS" ]; then python3 "$HERE/fetch_newgrf.py" "$HERE/newgrf/$NEWGRFS.tsv"; fi
if grep -q '^\[newgrf\]' "$HERE/$CFG_FILE" && [ -z "$(ls -A "$HERE/newgrf" 2>/dev/null)" ]; then
  echo "${CFG} needs NewGRFs in $HERE/newgrf/ (see the comment at the top of ${CFG})" >&2; exit 1
fi
# ai/ and game/ next to test.cfg are found automatically.

pgrep -x mosquitto >/dev/null || mosquitto -d -c "$HERE/mosquitto.conf"
sleep 1
mosquitto_sub -v -t 'openttd/#' > "$OUT/mqtt.log" 2>&1 &
SUB=$!

FIFO="$OUT/console.fifo"; rm -f "$FIFO"; mkfifo "$FIFO"
FREIGHT="${FREIGHT_AI:-0}"
if [ -n "$LOAD" ]; then MAP_ARGS=(-g "$LOAD"); NUM_AI=0; RAIL_AI=0; FREIGHT=0; SHARING_AI=0; else MAP_ARGS=(-G "$SEED"); fi
RAIL="${RAIL_AI:-0}"
read -r -a RAIL_TRACK_LIST <<< "${RAIL_TRACKS:-0}"
SHARING=$([ "${SHARING_AI:-0}" = "1" ] && echo 1 || echo 0)
TOTAL_AI=$((NUM_AI + RAIL + FREIGHT + SHARING))
[ "${ALLOW_MISSING_NEWGRF:-0}" = "1" ] && export OPENTTD_ALLOW_MISSING_NEWGRF=1
"$OPENTTD" -D -x -c "$HERE/$CFG_FILE" "${MAP_ARGS[@]}" ${OTTD_ARGS:-} < "$FIFO" > "$OUT/server.log" 2>&1 &
SERVER=$!
exec 3>"$FIFO"
# One console command at a time: the dedicated server polls stdin for readiness but reads it through a buffered
# stream, so a line that arrives together with the one before stays unread until more input comes.
cmd() { echo "$1" >&3; sleep 0.3; }
for ((w = 0; w < ${GEN_WAIT:-8}; w++)); do sleep 1; done
cmd "mqtt connect 127.0.0.1 1883 openttd"
sleep 2
[ "${VEHICLE_EVENTS:-0}" = "1" ] && cmd "mqtt vehicle_events on"
[ -n "$HEATMAP" ] && cmd "mqtt heatmap $HEATMAP"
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
if [ "$RAIL" -gt 0 ]; then
  cmd "setting script.script_max_opcode_till_suspend ${SCRIPT_OPCODES:-100000}"
  cmd "setting station.station_spread 20"
  if [ "${RAIL_SHARING:-0}" = "1" ]; then
    cmd "setting economy.infrastructure_sharing[0] 1"
    cmd "setting economy.sharing_payment_in_debt 1"
    cmd "setting economy.sharing_fee[0] ${RAIL_SHARING_FEE:-25}"
  fi
  for ((i = 0; i < RAIL; i++)); do
    cmd "start_ai RailTestAI tracks=${RAIL_TRACK_LIST[i % ${#RAIL_TRACK_LIST[@]}]}"; sleep 1
  done
fi
for ((i = 0; i < FREIGHT; i++)); do cmd "start_ai FreightTestAI"; sleep 1; done
if [ "$SHARING" = "1" ]; then
  cmd "setting economy.infrastructure_sharing[1] 1"
  cmd "setting economy.sharing_payment_in_debt 1"
  cmd "setting economy.sharing_fee[1] ${SHARING_FEE:-25}"
  cmd "start_ai SharingTestAI"; sleep 1
fi
if [ "${TIMETABLE:-0}" = "1" ]; then
  for ((i = 1; i <= TOTAL_AI; i++)); do
    cmd "company_setting $i vehicle.auto_timetable_by_default 1"
    sep=1; [ "$i" = "3" ] && sep=0
    cmd "company_setting $i vehicle.auto_separation_by_default $sep"
  done
  sleep 1
fi
if [ "$TOTAL_AI" -gt 0 ] || [ -n "$LOAD" ]; then cmd "unpause"; fi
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
# A fresh map snapshot, so the recording ends with the map as it is now.
cmd "mqtt map"
sleep 2
cmd "save ${SAVE_NAME:-sample_map}"
sleep 3
cmd "quit"
exec 3>&-
wait "$SERVER" || true
sleep 1; kill "$SUB" 2>/dev/null || true
rm -f "$FIFO"
python3 "$HERE/analyze.py" "$OUT/mqtt.log"
