"""Make new score files by combining existing ones (no API calls).

usage: python combine.py <out tag> <weight>*<tag> [<weight>*<tag> ...]
  A tag of `heuristic` is the built-in score with the call's arguments (record-array fields only; elsewhere the other
  scores carry the field alone). Every input is turned into its within-response rank first, then averaged with the
  weights. Example: python combine.py mix_jev116_h70 0.7*dec__typesafe_jev-1.16__noul 0.3*heuristic
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import all_fields, load, rank  # noqa: E402

feats, labels, pool = load()
out_tag, parts = sys.argv[1], [(float(x.split("*", 1)[0]), x.split("*", 1)[1]) for x in sys.argv[2:]]
SC = {t: json.load(open(f"results/scores/{t}.json"))["scores"] for _, t in parts if t != "heuristic"}
out = {}
for cid in range(len(pool)):
    F = all_fields(json.loads(pool[cid]["text"]))[:150]
    hmap = {q["path"]: q["h_args"] for q in feats[str(cid)]["paths"]}
    cols = []
    for w, t in parts:
        if t == "heuristic":
            raw = [hmap.get(f["path"]) for f in F]
            have = [i for i, x in enumerate(raw) if x is not None]
            r = rank([raw[i] for i in have])
            col = [None] * len(F)
            for i, x in zip(have, r):
                col[i] = x
        else:
            s = SC[t].get(str(cid))
            if s is None:
                break
            col = rank(s[:len(F)]) + [None] * (len(F) - len(s))
        cols.append((w, col))
    else:
        row = []
        for i in range(len(F)):
            num = sum(w * c[i] for w, c in cols if c[i] is not None)
            den = sum(w for w, c in cols if c[i] is not None)
            row.append(num / den if den else 0.0)
        out[str(cid)] = row
json.dump({"scores": out, "meta": {}}, open(f"results/scores/{out_tag}.json", "w"))
print(f"wrote results/scores/{out_tag}.json ({len(out)} responses)")
