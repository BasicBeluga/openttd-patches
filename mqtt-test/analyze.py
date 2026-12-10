"""Summarise an mqtt.log written by 'mosquitto_sub -v' during run.sh."""
import base64, collections, json, struct, sys, zlib

topics = collections.Counter()
cmds = collections.Counter()
cmds_by_company = collections.Counter()
monthly = []
industry = []
heatmaps = []
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    topic, _, payload = line.rstrip("\n").partition(" ")
    topics[topic] += 1
    if topic.endswith("/out/cmd"):
        e = json.loads(payload)
        cmds[e["cmd"]] += 1
        cmds_by_company[e["company"]] += 1
    elif topic.endswith("/out/economy/monthly"):
        monthly.append(json.loads(payload))
    elif topic.endswith("/out/industry/monthly"):
        industry.append(payload)
    elif topic.endswith("/out/vehicles/heatmap"):
        heatmaps.append(payload)

print("Messages per topic:")
for t, n in topics.most_common():
    print(f"  {n:6d}  {t}")
print("\nCommands (top 15):")
for c, n in cmds.most_common(15):
    print(f"  {n:6d}  {c}")
print("\nCommands per company id:", dict(sorted(cmds_by_company.items())))
print(f"\nMonthly economy snapshots: {len(monthly)} (showing each January and the last)")
for i, m in enumerate(monthly):
    if m["month"] != 1 and i != len(monthly) - 1:
        continue
    print(f"  {m['year']}-{m['month']:02d}")
    for c in m["companies"]:
        v = c["vehicles"]
        print(f"    #{c['company']} {c['name']:<12} money {c['money']:>9}  profit_ytd {c['profit_ytd']:>8}  "
              f"income_q {c['income_quarter']:>7}  last_q {c['last_quarter']['income']:>7}  buses {v['bus']:>2}  trucks {v['truck']:>3}  stops {c['stations']['bus']:>2}/{c['stations']['truck']:>2}")

if industry:
    last = json.loads(industry[-1])
    names = {t["type"]: t["name"] for t in last["types"]}
    print(f"\nIndustries, {last['year']}-{last['month']:02d} (last complete month):")
    print(f"  {len(last['industries'])} industries of {len(last['types'])} types")
    print("  cargo  produced transported delivered  producers served  acceptors supplied")
    for c in sorted(last["cargos"], key=lambda c: -c["produced"] - c["delivered"]):
        print(f"  {c['label']:<5} {c['produced']:>9} {c['transported']:>11} {c['delivered']:>9}  "
              f"{c['producers']:>9} {c['producers_served']:>6}  {c['acceptors']:>9} {c['acceptors_supplied']:>8}")
    # A chain step is in use when an industry that is supplied also has some of its output transported.
    steps = collections.Counter()
    for ind in last["industries"]:
        supplied = [a["label"] for a in ind["accepted"] if a["delivered"] > 0]
        moved = [p["label"] for p in ind["produced"] if p["transported"] > 0]
        if supplied and moved:
            steps[f"{'+'.join(sorted(set(supplied)))} -> {names.get(ind['type'], ind['type'])} -> {'+'.join(sorted(set(moved)))}"] += 1
    print("\nChain steps in use (supplied industries whose output is carried on):")
    for s_, n in steps.most_common():
        print(f"  {n:3d}x  {s_}")
    if not steps:
        print("  none")


def decode_heatmap(h):
    """Entries of a vehicles/heatmap message: (tile, company, type, state, count)."""
    raw = base64.b64decode(h["data"])
    if h["encoding"] == "deflate+base64" and raw:
        raw = zlib.decompress(raw)
    n = h["entries"]
    tiles = struct.unpack_from(f"<{n}I", raw, 0)
    companies = raw[n * 4:n * 5]
    kinds = raw[n * 5:n * 6]
    counts = struct.unpack_from(f"<{n}I", raw, n * 6)
    return [(tiles[i], companies[i], kinds[i] & 3, (kinds[i] >> 2) & 3, counts[i]) for i in range(n)]


if heatmaps:
    print(f"\nVehicle heatmaps: {len(heatmaps)} months")
    print("  period                     counts  ms counting  tiles  vehicles: moving waiting loading")
    for payload in heatmaps:
        h = json.loads(payload)
        st = [sum(t[k] for t in h["totals"]) / h["samples"] for k in ("moving", "waiting", "loading")]
        print(f"  {h['from_date']} - {h['date']}  {h['samples']:>6}  {h['sample_us'] / 1000:>11.1f}  {h['entries']:>5}"
              f"            {st[0]:>6.1f} {st[1]:>7.1f} {st[2]:>7.1f}")
    h = json.loads(heatmaps[-1])
    per_tile = collections.Counter()
    waiting = collections.Counter()
    for tile, _company, _type, state, count in decode_heatmap(h):
        per_tile[tile] += count
        if state == 1:
            waiting[tile] += count
    print(f"  busiest tiles, {h['from_date']} - {h['date']} (vehicles on average, share waiting):")
    for tile, count in per_tile.most_common(5):
        print(f"    {tile % h['size_x']:>4},{tile // h['size_x']:<4}  {count / h['samples']:5.2f}  {100 * waiting[tile] / count:3.0f}% waiting")
