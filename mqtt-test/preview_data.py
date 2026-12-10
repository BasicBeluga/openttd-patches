#!/usr/bin/env python3
"""Cut an MQTT bridge recording down to a small sample for the dashboard or lines_export.py.

  mqtt-test/preview_data.py mqtt-test/out/mqtt.log --out sample.log
  mqtt-test/preview_data.py mqtt-test/out/mqtt.log --until 1969-09-01 --out sample.json

It keeps what the dashboard draws: status, economy/monthly, fleet/monthly, cargo/monthly and
vehicle arrive/depart events. industry/monthly (large, and not drawn by the dashboard) is left out
unless --industry is given; commands and console lines are left out.

--until <YYYY-MM-DD> drops everything dated after that day: use it for a save whose run went
wrong after loading (for example one with missing NewGRFs, loaded with ALLOW_MISSING_NEWGRF=1,
whose vehicles stop), keeping the first monthly snapshot, which still shows the save as it was.
--months <n> keeps only the last n monthly snapshots of each kind (default: all).

Output: with a .json name, a list of [topic, payload] (the format lines_export.py reads as a
preview's data.json); otherwise a log in run.sh's `topic payload` format, which the dashboard's
"Load mqtt.log" button replays. The monthly snapshots come first, then the vehicle events in
tick order. Exits 0 when written, 1 on bad input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MONTHLY = ("economy/monthly", "fleet/monthly", "cargo/monthly", "industry/monthly")
EVENTS = ("vehicle/arrive", "vehicle/depart")


def read_messages(path: Path) -> list[tuple[str, str]]:
	text = path.read_text(encoding="utf-8")
	if text.lstrip().startswith("["):
		return [(t, p) for t, p in json.loads(text)]
	out = []
	for line in text.splitlines():
		topic, _, payload = line.partition(" ")
		if topic: out.append((topic, payload))
	return out


def message_date(j: dict) -> str | None:
	"""The game date a message is for, as YYYY-MM-DD."""
	if "date" in j: return str(j["date"])[:10]
	if "year" in j and "month" in j: return f"{j['year']:04d}-{j['month']:02d}-01"
	return None


def main() -> int:
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("log", type=Path, help="mqtt.log from run.sh, or a data.json")
	ap.add_argument("--out", type=Path, required=True, help="output: .json for [topic, payload] pairs, else a log")
	ap.add_argument("--until", help="drop messages dated after this day (YYYY-MM-DD)")
	ap.add_argument("--months", type=int, default=0, help="keep only the last n snapshots of each monthly topic")
	ap.add_argument("--industry", action="store_true", help="keep industry/monthly")
	args = ap.parse_args()

	try:
		messages = read_messages(args.log)
	except (OSError, ValueError) as e:
		print(f"{args.log}: {e}", file=sys.stderr)
		return 1

	prefix = None
	monthly: dict[str, list[tuple[str, str]]] = {k: [] for k in MONTHLY}
	events: list[tuple[int, str, str]] = []
	for topic, payload in messages:
		if "/out/" not in topic: continue
		base, sub = topic.split("/out/", 1)
		if sub not in MONTHLY and sub not in EVENTS: continue
		if sub == "industry/monthly" and not args.industry: continue
		try:
			j = json.loads(payload)
		except ValueError:
			continue
		if args.until:
			d = message_date(j)
			if d is not None and d > args.until: continue
		prefix = prefix or base
		if sub in EVENTS:
			events.append((int(j.get("tick", 0)), topic, payload))
		else:
			monthly[sub].append((topic, payload))

	if prefix is None:
		print(f"{args.log}: no monthly snapshots or vehicle events to keep", file=sys.stderr)
		return 1
	out: list[tuple[str, str]] = [(f"{prefix}/out/status", "online")]
	if args.months > 0:
		monthly = {k: v[-args.months:] for k, v in monthly.items()}
	# Snapshots month by month, so a replay sees each month's figures together.
	for i in range(max(len(v) for v in monthly.values())):
		for k in MONTHLY:
			if i < len(monthly[k]): out.append(monthly[k][i])
	events.sort(key=lambda e: e[0])
	out += [(t, p) for _, t, p in events]

	if args.out.suffix == ".json":
		args.out.write_text("[\n" + ",\n".join(json.dumps([t, p]) for t, p in out) + "\n]\n", encoding="utf-8")
	else:
		args.out.write_text("".join(f"{t} {p}\n" for t, p in out), encoding="utf-8")
	print(f"{args.out}: {len(out)} messages ({sum(len(v) for v in monthly.values())} monthly snapshots, {len(events)} vehicle events)")
	return 0


if __name__ == "__main__":
	sys.exit(main())
