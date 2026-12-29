"""End-to-end comparison of field scorers against the built-in heuristic, on the 238 labelled responses.

usage: python evaluate.py [--pruner condense|greedy|both] [--fracs 0.05,0.1,0.25,0.5] <score tag> [<score tag> ...]

For each scorer and budget (a fraction of the response size, at least 400 characters) the response is shrunk and the
labelled paths still present are counted:
  value     share of the labelled value kept (labels 0 drop / 1 useful / 2 essential, mean of labellers)
  essential share of essential paths (mean label >= 1.5) kept
Pruners:
  condense  the real CLI, `--array-strategy condense --arguments ...`, the scorer's scores as their within-response
            rank in `--field-scores` with `--field-score-weight 1` (exactly what `--jev` does with the reply)
  greedy    the simplest possible pruner (common.greedy_fill): whole paths in score order while the document fits
Also printed: ranking AUC (essential vs the rest, labelled paths), which does not depend on the pruner.
Intervals are paired bootstraps over responses, and over servers (clusters) in brackets marked "srv".
Results are cached in results/eval/.
"""
import json
import os
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (FRACS, all_fields, budget_for, cluster_ci, greedy_fill, load, outcome, paired_ci, paths, rank,  # noqa: E402
                    run_cli, server)

feats, labels, pool = load()
N = len(feats)


def scores_for(tag, cid):
    """{path: score} for a scorer, or None for the heuristic."""
    if tag == "heuristic":
        return None
    if tag.startswith("heuristic_rank"):            # the built-in score itself, through the same channel
        c = feats[str(cid)]
        return {p["path"]: (p["h_args"] if p["h_args"] is not None else 0.0) for p in c["paths"]}
    d = SC[tag]["scores"].get(str(cid))
    if d is None:
        return None
    F = all_fields(json.loads(pool[cid]["text"]))[:len(d)]
    r = rank(d)
    return {f["path"]: round(x, 4) for f, x in zip(F, r)}


def run(job):
    tag, pruner, cid, frac = job
    key = f"{tag}|{pruner}|{cid}|{frac}"
    if CACHE.get(key) is not None:      # a cached None may only mean the scores were not there yet
        return key, CACHE[key]
    src = pool[cid]
    b = budget_for(src["text"], frac)
    fs = scores_for(tag, cid)
    if tag != "heuristic" and fs is None:
        return key, None
    if pruner == "condense":
        out, _ = run_cli(src["text"], b, src["args"], fs, 1.0)
        if out is None:
            return key, None
        present = set(paths(out))
    else:
        if fs is None:      # greedy with the heuristic's own scores
            c = feats[str(cid)]
            fs = {p["path"]: (p["h_args"] if p["h_args"] is not None else 0.0) for p in c["paths"]}
        present, _ = greedy_fill(json.loads(src["text"]), fs, b)
    return key, outcome(feats[str(cid)], labels[str(cid)], present)


def auc(tag, arrays_only=False):
    """Mean per-response AUC of the scores for essential paths vs the rest (labelled paths only).
    arrays_only: only the record-array fields the heuristic can score (like-for-like with it)."""
    vals = []
    for cid in range(N):
        c, lab = feats[str(cid)], labels[str(cid)]
        if tag in ("heuristic", "heuristic_rank"):
            s = [p["h_args"] for p in c["paths"]]
        else:
            d = SC[tag]["scores"].get(str(cid))
            if d is None:
                continue
            s = d[:len(c["paths"])]
            if len(s) < len(c["paths"]):
                continue
        use = [i for i in range(len(s)) if (c["paths"][i]["h_args"] is not None if arrays_only or tag.startswith("heuristic") else True)]
        if tag.startswith("heuristic") and not arrays_only:
            continue
        pos = [s[i] for i in use if lab[str(i)] >= 1.5]
        neg = [s[i] for i in use if lab[str(i)] < 1.5]
        if not pos or not neg:
            continue
        vals.append(sum((p > q) + 0.5 * (p == q) for p in pos for q in neg) / (len(pos) * len(neg)))
    return statistics.mean(vals) if vals else float("nan"), len(vals)


def main():
    global SC, CACHE
    a = sys.argv[1:]
    pr = a[a.index("--pruner") + 1] if "--pruner" in a else "condense"
    fracs = tuple(float(x) for x in a[a.index("--fracs") + 1].split(",")) if "--fracs" in a else FRACS
    tags = [x for i, x in enumerate(a) if not x.startswith("--")
            and (i == 0 or a[i - 1] not in ("--pruner", "--fracs", "--cache"))]
    pruners = ("condense", "greedy") if pr == "both" else (pr,)
    SC = {t: json.load(open(f"results/scores/{t}.json")) for t in tags if not t.startswith("heuristic")}
    os.makedirs("results/eval", exist_ok=True)
    # separate caches let evaluations run in parallel; every cache file is read, only --cache is written
    cpath = f"results/eval/{a[a.index('--cache') + 1]}.json" if "--cache" in a else "results/eval/cache.json"
    CACHE = {}
    for fn in sorted(os.listdir("results/eval")):
        if fn.endswith(".json"):
            try:
                for k, v in json.load(open(os.path.join("results/eval", fn))).items():
                    if v is not None or k not in CACHE:
                        CACHE[k] = v
            except ValueError:
                pass
    allt = ["heuristic"] + [t for t in tags if t != "heuristic"]
    jobs = [(t, p, cid, f) for t in allt for p in pruners for cid in range(N) for f in fracs]
    with ThreadPoolExecutor(8) as ex:
        for k, v in ex.map(run, jobs):
            CACHE[k] = v
    json.dump(CACHE, open(cpath, "w"))
    for p in pruners:
        print(f"\n=== pruner: {p}  (value kept / essential kept; diff vs heuristic+condense on value, 95% CI cases | servers)")
        for f in fracs:
            print(f"-- budget {int(f * 100)}%")
            ok = [cid for cid in range(N) if all(CACHE.get(f"{t}|{p}|{cid}|{f}") for t in allt)
                  and CACHE.get(f"heuristic|condense|{cid}|{f}")]
            for t in allt:
                r = [CACHE[f"{t}|{p}|{c}|{f}"] for c in ok]
                base = [CACHE[f"heuristic|condense|{c}|{f}"] for c in ok]
                line = f"   {t:58s} {statistics.mean(x[0] for x in r):.3f} / {statistics.mean(x[1] for x in r):.3f}"
                if not (t == "heuristic" and p == "condense"):
                    d = [x[0] - y[0] for x, y in zip(r, base)]
                    m, lo, hi = paired_ci(d)
                    by = {}
                    for c, x in zip(ok, d):
                        by.setdefault(server(pool[c]["tool"]), []).append(x)
                    _, slo, shi = cluster_ci(by)
                    w = sum(x > 1e-9 for x in d)
                    l_ = sum(x < -1e-9 for x in d)
                    line += f"   {m:+.3f} [{lo:+.3f},{hi:+.3f} | srv {slo:+.3f},{shi:+.3f}]  win/loss {w}/{l_}"
                print(line + f"  n={len(ok)}")
    print("\nranking AUC, essential vs rest: all labelled paths | record-array paths only (like-for-like with the heuristic)")
    for t in allt:
        m, n = auc(t)
        ma, na = auc(t, True)
        print(f"   {t:58s} {m:.3f} (n={n}) | {ma:.3f} (n={na})")


if __name__ == "__main__":
    main()
