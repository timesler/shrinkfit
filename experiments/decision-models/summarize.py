"""One table of every evaluated scorer vs the heuristic, from the evaluate.py caches (no CLI runs, no API calls).

usage: python summarize.py [--pruner condense|greedy] [--min-n N]
Per scorer: value kept at 5/10/25/50% (on the responses it scored), the paired difference from the heuristic at 25%
with 95% bootstrap intervals over responses and over servers, wins/losses at 25%, n, median latency and total cost
from its score file. Markdown on stdout.
"""
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import FRACS, cluster_ci, load, paired_ci, server  # noqa: E402

a = sys.argv[1:]
PR = a[a.index("--pruner") + 1] if "--pruner" in a else "condense"
MIN_N = int(a[a.index("--min-n") + 1]) if "--min-n" in a else 1
_, _, pool = load()
C = {}
for fn in sorted(os.listdir("results/eval")):
    if fn.endswith(".json"):
        for k, v in json.load(open(os.path.join("results/eval", fn))).items():
            if v is not None or k not in C:
                C[k] = v
tags = sorted({k.split("|")[0] for k in C if k.split("|")[1] == PR})
rows = []
for t in tags:
    base_ok = lambda c, f: C.get(f"heuristic|condense|{c}|{f}") and C.get(f"{t}|{PR}|{c}|{f}")  # noqa: E731
    ids = [c for c in range(len(pool)) if all(base_ok(c, f) for f in FRACS if f"{t}|{PR}|{c}|{f}" in C)
           and base_ok(c, 0.25)]
    if len(ids) < MIN_N:
        continue
    vals = []
    for f in FRACS:
        have = [c for c in ids if C.get(f"{t}|{PR}|{c}|{f}")]
        vals.append(statistics.mean(C[f"{t}|{PR}|{c}|{f}"][0] for c in have) if have else float("nan"))
    hv = statistics.mean(C[f"heuristic|condense|{c}|0.25"][0] for c in ids)
    d = [C[f"{t}|{PR}|{c}|0.25"][0] - C[f"heuristic|condense|{c}|0.25"][0] for c in ids]
    m, lo, hi = paired_ci(d)
    by = {}
    for c, x in zip(ids, d):
        by.setdefault(server(pool[c]["tool"]), []).append(x)
    _, slo, shi = cluster_ci(by)
    meta = {}
    p = f"results/scores/{t}.json"
    if os.path.exists(p):
        meta = json.load(open(p)).get("meta", {})
    lat = [meta[str(c)]["ms"] for c in ids if str(c) in meta]
    cost = sum(meta[str(c)].get("cost", 0) for c in ids if str(c) in meta)
    rows.append((m, t, vals, hv, m, lo, hi, slo, shi, sum(x > 1e-9 for x in d), sum(x < -1e-9 for x in d), len(ids),
                 statistics.median(lat) if lat else None, cost / len(ids) * 1000 if meta else None))
print(f"pruner: {PR}; value kept (share of labelled value); diff = scorer - heuristic(condense) at 25%, same responses\n")
print("| scorer | 5% | 10% | 25% | 50% | heur. 25% (same n) | diff 25% | 95% CI cases | 95% CI servers | W/L | n | "
      "median ms | $ per 1k calls |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for r in sorted(rows, key=lambda r: -r[0]):
    _, t, v, hv, m, lo, hi, slo, shi, w, l_, n, ms, cpk = r
    print(f"| {t} | " + " | ".join(f"{x:.3f}" for x in v) + f" | {hv:.3f} | {m:+.3f} | [{lo:+.3f}, {hi:+.3f}] | "
          f"[{slo:+.3f}, {shi:+.3f}] | {w}/{l_} | {n} | {'' if ms is None else round(ms)} | "
          f"{'' if cpk is None else f'{cpk:.3f}'} |")
