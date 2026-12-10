"""Summarise an mqtt.log written by 'mosquitto_sub -v' during run.sh."""
import collections, json, sys

topics = collections.Counter()
cmds = collections.Counter()
cmds_by_company = collections.Counter()
monthly = []
industry = []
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
