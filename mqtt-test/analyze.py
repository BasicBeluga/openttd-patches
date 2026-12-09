"""Summarise an mqtt.log written by 'mosquitto_sub -v' during run.sh."""
import collections, json, sys

topics = collections.Counter()
cmds = collections.Counter()
cmds_by_company = collections.Counter()
monthly = []
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    topic, _, payload = line.rstrip("\n").partition(" ")
    topics[topic] += 1
    if topic.endswith("/out/cmd"):
        e = json.loads(payload)
        cmds[e["cmd"]] += 1
        cmds_by_company[e["company"]] += 1
    elif topic.endswith("/out/economy/monthly"):
        monthly.append(json.loads(payload))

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
              f"income_q {c['income_quarter']:>7}  last_q {c['last_quarter']['income']:>7}  buses {v['bus']:>2}  bus stops {c['stations']['bus']:>2}")
