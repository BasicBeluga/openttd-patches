# CLAUDE.md

This repo is a fork of JGR's Patch Pack (OpenTTD) with our own MQTT work on top.
Almost all of the ~2,200 tracked files are upstream; keep reads focused.

## Where our code lives

Everything we added since upstream commit `3fb0d2b` (see `git diff --stat 3fb0d2b HEAD`):

- `src/network/network_mqtt.{h,cpp}`, `src/network/network_mqtt_game.cpp`: MQTT bridge
- Smaller hooks in `src/console_cmds.cpp`, `src/network/network_admin.cpp`,
  `src/schdispatch_cmd.cpp`, `src/settings.cpp`, `src/economy.cpp`, `src/vehicle.cpp`, `src/network/network.cpp`
- Build: `cmake/FindMosquitto.cmake`, `find_package(Mosquitto)` in `CMakeLists.txt`
- `mqtt-test/`: test harness (`run.sh`), test AIs (`ai/*/main.nut`), `dashboard.html`, `world.html`, Python tools
- `docs/mqtt.md`: feature documentation; read its section headings before reading code

## Keep context small

- Do not read these whole; grep them or read a line range:
  - `src/lang/*.txt` (68 files, up to 700 KB each). New strings go in `src/lang/english.txt` only;
    never edit or read other languages.
  - `src/3rdparty/**` (vendored: json.hpp, glext.h, catch.hpp, etc.). Never edit.
  - `changelog.md` (670 KB), `jgrpp-changelog.md` (210 KB), `known-bugs.md`
  - `mqtt-test/dashboard.html` (~1,500 lines), `mqtt-test/world.html` (~900 lines), `src/network/network_mqtt_game.cpp` (~700 lines)
- Binary files (`*.sav`, `*.grf`, images): do not open.
- Search with `rg`/Grep scoped to a path (e.g. `src/network`), not the repo root.
- Use `git diff 3fb0d2b HEAD -- <file>` to see only our changes to an upstream file.

## Building

- Use a persistent build dir and Ninja; do not use `build.sh` (it deletes `CMakeCache.txt`, forcing a reconfigure):
  ```bash
  cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DOPTION_DEDICATED=ON
  cmake --build build --target openttd
  ```
- `OPTION_DEDICATED=ON` (headless) is enough for MQTT work and `mqtt-test/run.sh`; it builds faster than the GUI.
- After the first build, rebuild only; never wipe `build/`.
- Pipe long build output through `tail -n 40` (or grep for `error`) instead of reading it all.

## Testing

- `mqtt-test/run.sh [seconds] [num_ais] [seed]` runs a headless server; options are documented at the top of the script.
  Use short durations (e.g. 60) and `SPEED=0` when checking a change. Output goes to `mqtt-test/out/` (git-ignored);
  summarise it with `mqtt-test/analyze.py` rather than reading raw logs.
- Avoid large maps (`MAP_BITS` ≥ 12) unless the task needs them; generation alone takes minutes.

## Conventions

- Code style: `CODINGSTYLE.md` (tabs, upstream naming). Commit titles follow `Feature:` / `Fix:` / `Codechange:`.
