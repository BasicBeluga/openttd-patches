#!/bin/bash
# Load grf-pipeline/out/pipeline.grf in the game and screenshot it.
#
#   grf-pipeline/verify/run.sh [blitter, default 32bpp-anim] [seed, default 4]
#
# Needs a graphical OpenTTD build (OPENTTD=..., default build-gfx/openttd: the build/ one is dedicated-only),
# Xvfb, xdotool and ImageMagick. Starts a small flat map; the PlaceObjects game script builds every view of
# every pipeline object next to the biggest town and scrolls there. Writes to grf-pipeline/verify/out/<blitter>/:
#   game.log         the game's output (NewGRF and script messages)
#   1x.png           the objects at normal zoom
#   1x_b.png         the same a moment later (glow on cycled palette entries)
#   4x.png           zoomed in to 4x (32bpp blitters draw the 4x sprites)
#   4x_b.png         the same a moment later (animation)
#   picker.png       the Landscaping > Place Object window, showing the class and object
#   placed.png       after clicking a tile with that tool, as a player places one (owned by the company)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HERE/../.."
OPENTTD="${OPENTTD:-$ROOT/build-gfx/openttd}"
BLITTER="${1:-32bpp-anim}"
SEED="${2:-4}"
OUT="$HERE/out/$BLITTER"
DISPLAY_NUM="${DISPLAY_NUM:-:99}"
mkdir -p "$OUT" "$HERE/newgrf"
cp "$HERE/../out/pipeline.grf" "$HERE/newgrf/"

Xvfb "$DISPLAY_NUM" -screen 0 1280x800x24 >/dev/null 2>&1 &
XVFB=$!
# Stop the game before the X server (with the X server gone first, the game aborts and writes a crash log).
# SIGKILL: in a running game SIGTERM only opens the "quit?" dialog, and there is nothing to save.
trap 'kill -KILL $GAME 2>/dev/null; wait $GAME 2>/dev/null; kill $XVFB 2>/dev/null || true' EXIT
export DISPLAY="$DISPLAY_NUM"
sleep 1

cd "$HERE"
"$OPENTTD" -c "$HERE/verify.cfg" -g -G "$SEED" -v sdl -b "$BLITTER" -s null -m null -r 1280x800 -d script=4,grf=1 > "$OUT/game.log" 2>&1 &
GAME=$!

for ((i = 0; i < 90; i++)); do
	grep -q "PLACE done" "$OUT/game.log" 2>/dev/null && break
	kill -0 $GAME 2>/dev/null || { echo "game exited:"; tail -20 "$OUT/game.log"; exit 1; }
	sleep 1
done
grep "PLACE" "$OUT/game.log" || { echo "the game script did not run; see $OUT/game.log"; exit 1; }
sleep 3
shot() { import -window root "$OUT/$1"; echo "wrote $OUT/$1"; }
key() { xdotool mousemove 640 420 key "$@"; sleep 1.5; }
shot 1x.png
sleep 0.2; shot 1x_b.png
key equal; key equal
shot 4x.png
sleep 0.15; shot 4x_b.png   # a few animation frames later: animated objects and glow show a difference
key minus; key minus
key l; key p
shot picker.png
# Place one by hand, as a player would: the object and view are already selected; click an empty tile.
xdotool mousemove 900 330 click 1; sleep 1.5
xdotool key Escape; sleep 1
shot placed.png
