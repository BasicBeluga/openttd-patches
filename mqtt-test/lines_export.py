#!/usr/bin/env python3
"""Export one cargodist network from an MQTT bridge recording as line-guide documents.

The documents follow the line guide's format (Markdown with YAML frontmatter, one per line,
plus an area for the network), so a line-guide tool such as Lumenburg's tools/lines/build.py
can draw them as route strips and a schematic network overview:

  mqtt-test/lines_export.py mqtt-test/out/mqtt.log --out /tmp/lines
  python3 <lumenburg>/tools/lines/build.py --docs /tmp/lines            # the SVGs, in diagrams/
  python3 <lumenburg>/tools/lines/build.py --docs /tmp/lines --out site # and a static site

Input: a log written by run.sh (`topic payload` per line) or a dashboard preview's data.json
(`[[topic, payload], ...]`). It uses the last fleet/monthly and cargo/monthly snapshots.

Which network: --network takes a cargodist link graph id or a station name in it; by default
the one with the most stations among the routes. A route (shared order list) is in it when all
its stops are. Each route becomes a line: its stops in order with the link to the next stop
labelled with monthly use and capacity. A rail line ends at a buffer, a road line in a loop.
Station positions go on the overview's grid, turned 45 degrees like the game's view; a
station several lines call at gets a point per line, close together, since two places can't
share a point on the overview.

It also writes a track.json, the line guide's description of the level: a segment per link,
from one stop to the next, as long as the straight distance between the two stations
(--tile-metres a tile; OpenTTD has no real scale, so by default the network is scaled to about
the size of a Lumenburg level, 280 m across, which keeps the site's to-scale view readable), on ballast
for rail and street for road, traced as a straight line in the game's view. So the strips show
running distances, the checks against the level run, and the site's "As built" view shows the
stations where they are. Exits 0 when written, 1 on bad input.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path


def read_messages(path: Path) -> list[tuple[str, str]]:
	text = path.read_text(encoding="utf-8")
	if text.lstrip().startswith("["):
		return [(t, p) for t, p in json.loads(text)]
	out = []
	for line in text.splitlines():
		topic, _, payload = line.partition(" ")
		out.append((topic, payload))
	return out


def last(messages: list[tuple[str, str]], suffix: str) -> dict | None:
	for topic, payload in reversed(messages):
		if topic.endswith(suffix):
			return json.loads(payload)
	return None


def slug(text: str) -> str:
	return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


def yaml_str(s: str) -> str:
	return json.dumps(s, ensure_ascii=False)


def main(argv: list[str]) -> int:
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("log", type=Path, help="mqtt.log from run.sh, or a preview's data.json")
	ap.add_argument("--out", type=Path, required=True, help="folder for the documents (created; its .md files are replaced)")
	ap.add_argument("--network", help="link graph id, or the name of a station in it (default: the largest)")
	ap.add_argument("--cargo", default="PASS", help="cargo label (default PASS)")
	ap.add_argument("--tile-metres", type=float, help="metres a tile (default: the network scaled to 280 m across)")
	ap.add_argument("--size", type=float, default=9.0, help="the overview's width or height in grid units (default 9)")
	args = ap.parse_args(argv)

	messages = read_messages(args.log)
	fleet, cargo = last(messages, "/fleet/monthly"), last(messages, "/cargo/monthly")
	if not fleet or not cargo:
		print("The log needs a fleet/monthly and a cargo/monthly snapshot.", file=sys.stderr)
		return 1
	names = {}
	for topic, payload in messages:
		if topic.endswith("/economy/monthly"):
			for c in json.loads(payload).get("companies", []):
				names[c["company"]] = c.get("name") or f"Company {c['company'] + 1}"
	cg = next((c for c in cargo["cargos"] if c["label"] == args.cargo), None)
	if cg is None:
		print(f"No link graph for cargo {args.cargo}.", file=sys.stderr)
		return 1
	stations = {s["station"]: s for s in cg["stations"]}
	links = {(l["from"], l["to"]): l for l in cg["links"]}
	vehicles_by_route: dict[int, list[dict]] = {}
	for v in fleet["vehicles"]:
		vehicles_by_route.setdefault(v["route"], []).append(v)

	# Routes whose stops are all in one link graph.
	routes = []
	for r in fleet["routes"]:
		ids = [s["station"] for s in r["stops"]]
		if len(ids) < 2 or any(i not in stations for i in ids):
			continue
		graphs = {stations[i]["link_graph"] for i in ids}
		if len(graphs) == 1:
			routes.append((graphs.pop(), r))
	if not routes:
		print("No routes with all their stops in the cargo's link graph.", file=sys.stderr)
		return 1
	if args.network is None:
		size = {}
		for g, r in routes:
			size.setdefault(g, set()).update(s["station"] for s in r["stops"])
		graph = max(size, key=lambda g: (len(size[g]), -g))
	elif args.network.isdigit():
		graph = int(args.network)
	else:
		match = [s for s in cg["stations"] if s["name"].lower() == args.network.lower()]
		if not match:
			print(f"No station named {args.network!r}.", file=sys.stderr)
			return 1
		graph = match[0]["link_graph"]
	routes = [r for g, r in routes if g == graph]
	if not routes:
		print(f"No routes in network {graph}.", file=sys.stderr)
		return 1

	# The map turned 45 degrees, north at the top as in the game's view (without its 2:1 squash,
	# so distances stay true), in tiles; the grid scales it to --size.
	used = sorted({s["station"] for r in routes for s in r["stops"]})
	iso = {i: ((stations[i]["y"] - stations[i]["x"]) / math.sqrt(2), (stations[i]["x"] + stations[i]["y"]) / math.sqrt(2)) for i in used}
	xs, ys = [p[0] for p in iso.values()], [p[1] for p in iso.values()]
	span = max(max(xs) - min(xs), max(ys) - min(ys), 1)
	k = args.size / span
	if args.tile_metres is None:
		args.tile_metres = round(280 / span, 2)
	base = {i: (1 + (p[0] - min(xs)) * k, 1 + (p[1] - min(ys)) * k) for i, p in iso.items()}
	callers = {}
	for r in routes:
		for s in r["stops"]:
			callers.setdefault(s["station"], [])
			if r["route"] not in callers[s["station"]]:
				callers[s["station"]].append(r["route"])

	def grid(station: int, route: int) -> list[float]:
		x, y = base[station]
		n = len(callers[station])
		if n > 1:  # a point per line round the station, like platforms side by side
			a = 2 * math.pi * callers[station].index(route) / n
			x, y = x + 0.3 * math.cos(a), y + 0.3 * math.sin(a)
		return [round(x, 2), round(y, 2)]

	area_title = " · ".join(sorted({stations[i]["name"] for i in used})[:3]) + (" …" if len(used) > 3 else "")
	area_id = "network-" + str(graph)
	args.out.mkdir(parents=True, exist_ok=True)
	for old in args.out.glob("*.md"):
		old.unlink()
	(args.out / "diagrams").mkdir(exist_ok=True)

	track = {"format": 1, "level": f"openttd:{fleet['date']}", "segments": [], "joints": [], "junctions": [],
		"dead_ends": [], "stops": [], "diamonds": [], "signal_blocks": []}

	def world(station: int) -> tuple[float, float]:
		"""A station in metres, turned as in the game's view (x east, z south on the page)."""
		x, y = iso[station]
		return (x * args.tile_metres, y * args.tile_metres)

	def track_len(name: str) -> int:
		return next(sg["length"] for sg in track["segments"] if sg["name"] == name)

	line_docs = []
	for r in sorted(routes, key=lambda r: (r["company"], r["route"])):
		vs = vehicles_by_route.get(r["route"], [])
		kind = "rail" if vs and vs[0]["type"] == "train" else "road"
		stops = r["stops"]
		owner = names.get(r["company"], f"Company {r['company'] + 1}")
		title = f"{owner}: " + (r.get("name") or f"{stops[0]['name']} – {stops[-1]['name'] if len(stops) == 2 else stops[1]['name'] + ' loop'}")
		doc_id = slug(f"{owner}-{r['route']}")
		stop_ids, rows, sections, segs = [], [], [], []
		n_links = len(stops) if kind == "road" else len(stops) - 1
		for i in range(n_links):
			a, b = stops[i]["station"], stops[(i + 1) % len(stops)]["station"]
			pa, pb = world(a), world(b)
			name = f"R{r['route']}_{i}"
			ta, tb = stations[a], stations[b]
			length = max(1, round(math.dist((ta["x"], ta["y"]), (tb["x"], tb["y"])) * args.tile_metres))
			segs.append(name)
			track["segments"].append({"name": name, "length": length, "bed": "ballast" if kind == "rail" else "street",
				"trace": [[round(pa[0]), round(pa[1])], [round(pb[0]), round(pb[1])]]})
			if i > 0:
				track["joints"].append([f"R{r['route']}_{i - 1}.end", f"{name}.start"])
		if kind == "road":
			track["joints"].append([f"{segs[-1]}.end", f"{segs[0]}.start"])
		else:
			track["dead_ends"] += [f"{segs[0]}.start", f"{segs[-1]}.end"]
		for i, s in enumerate(stops):
			sid = f"s{s['station']}_r{r['route']}"
			stop_ids.append(sid)
			on_last = i == len(stops) - 1 and kind == "rail"
			seg = segs[-1] if on_last else segs[i]
			track["stops"].append({"stop_id": sid, "node": slug(s["name"]), "segment": seg,
				"distance": track_len(seg) if on_last else 0, "style": "platform" if kind == "rail" else "curbside", "look": "station"})
			nxt = stops[(i + 1) % len(stops)]
			lk = links.get((s["station"], nxt["station"]))
			rows.append(f"  - stop: {sid}\n    name: {yaml_str(s['name'])}\n    grid: {grid(s['station'], r['route'])}")
			st = stations[s["station"]]
			text = [f"## {s['name']}", ""]
			bits = [f"{st['waiting']} passengers waiting", f"rating {st['rating']}%" if st["rating"] >= 0 else None,
					f"{st['supply']} a month arrive at the station", f"{st['planned']} a month planned through it"]
			text.append(", ".join(b for b in bits if b) + ".")
			if lk and (i < len(stops) - 1 or kind != "rail"):
				pct = round(100 * lk["usage"] / lk["capacity"]) if lk["capacity"] else 0
				text += ["", f"On to {nxt['name']}: {lk['usage']} of {lk['capacity']} a month ({pct}%), "
						f"{lk['planned']} planned, {lk['waiting']} waiting to go this way."]
			others = [stops2 for stops2 in callers[s["station"]] if stops2 != r["route"]]
			if others:
				text += ["", f"Interchange with {len(others)} other line(s) calling here."]
			sections.append("\n".join(text))
			if i < len(stops) - 1:
				label = f"{lk['usage']}/{lk['capacity']} a month" if lk else "no link"
				rows.append(f"  - track: single\n    label: {yaml_str(label)}\n    segments: [{segs[i]}]")
		rows.append("  - end: buffer" if kind == "rail" else f"  - end: loop\n    segments: [{segs[-1]}]")
		profit = sum(v["profit_last_year"] for v in vs)
		front = (f"---\nid: {doc_id}\ntitle: {yaml_str(title)}\nkind: line\nparent: {area_id}\nstatus: open\n"
				f"segments: [{', '.join(segs)}]\nstops: [{', '.join(stop_ids)}]\nroute:\n" + "\n".join(rows) + "\n---\n")
		body = (f"\n# {title}\n\n![{title}](diagrams/{doc_id}.svg)\n\n"
				f"A {'rail' if kind == 'rail' else 'bus'} route of {owner}, {len(vs)} vehicle(s), "
				f"{profit:,} profit last year. Exported from the OpenTTD MQTT bridge's recording of "
				f"{fleet['date']} (route {r['route']}).\n\n" + "\n\n".join(sections) + "\n")
		(args.out / f"{doc_id}.md").write_text(front + body, encoding="utf-8")
		line_docs.append((doc_id, title))

	area = (f"---\nid: {area_id}\ntitle: {yaml_str(area_title)}\nkind: area\nstatus: open\n---\n\n"
			f"# {area_title}\n\n![{area_title}](diagrams/{area_id}.svg)\n\n"
			f"One cargodist network ({cg['name'].lower()}, link graph {graph}) from the OpenTTD MQTT bridge's "
			f"recording, {fleet['date']}: {len(used)} stations, {len(routes)} routes. A station several lines "
			f"call at is drawn as a point per line, close together. Lengths are straight lines between stations "
			f"at {args.tile_metres:g} m a tile (OpenTTD has no real scale).\n\n## The lines\n\n" +
			"\n".join(f"- [{t}]({i}.md)" for i, t in line_docs) + "\n")
	(args.out / f"{area_id}.md").write_text(area, encoding="utf-8")
	(args.out / "track.json").write_text(json.dumps(track, indent=1) + "\n", encoding="utf-8")
	print(f"Wrote {len(line_docs) + 1} documents for network {graph} ({len(used)} stations) to {args.out}")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
