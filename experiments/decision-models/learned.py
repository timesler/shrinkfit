"""A no-API-key scorer: a small model over hand-written path features, trained on the labels.

usage: python learned.py [linear|gbm] [--target labels|<score tag to distil>]

Evaluated with leave-one-SERVER-out cross-validation (19 folds): every response is scored by a model that never saw
a response from its server, so the numbers describe unseen tools, as for the API models. Writes
results/scores/learned_<kind>[_<target>].json in the same format as score.py, so evaluate.py compares it directly.
The linear model is a few hundred weights: small enough to embed in the Rust core as a constant table.
"""
import json
import math
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import leaf_values, load, paths, server  # noqa: E402

CAP = 150
feats, labels, pool = load()

GROUPS = {
    "id": r"^(id|_id|uuid|guid|key|slug|number|num|code|sku|isbn|doi|ari)$|_id$|id$",
    "name": r"name|title|label|heading|subject|summary",
    "text": r"desc|text|content|body|snippet|abstract|comment|message|note|bio|overview|excerpt",
    "url": r"url|link|href|uri|permalink|web",
    "media": r"avatar|icon|image|img|thumb|photo|logo|picture|banner|emoji|color|colour|style|css|font|width|height",
    "self": r"^self$|^_links|^links$|expand|schema|^api|_url$",
    "time": r"date|time|created|updated|modified|_at$|timestamp|since|until|year",
    "status": r"status|state|phase|stage|priority|resolution|severity",
    "kind": r"type|kind|category|class|format|mime",
    "count": r"count|total|size|length|num_|^n_",
    "person": r"author|user|owner|assignee|reporter|creator|email|login|member|person",
    "money": r"price|amount|cost|currency|balance|value|rate|score|rating|rank|stars|votes",
    "geo": r"lat|lon|lng|coord|geo|address|city|country|zip|postal|location",
    "tag": r"tag|label|topic|keyword|genre",
    "meta": r"meta|version|etag|hash|checksum|cursor|token|page|offset|limit|next|prev|request|trace|debug",
    "flag": r"^is_|^has_|enabled|visible|deleted|archived|locked|private|public|active",
}
GROUP_RE = {k: re.compile(v) for k, v in GROUPS.items()}
URL_RE = re.compile(r"^https?://")
OPAQUE_RE = re.compile(r"^[0-9a-f]{16,}$|^[0-9a-f-]{32,36}$|^[A-Za-z0-9_-]{20,}$")


def words(s):
    return {w for w in re.split(r"[^a-z0-9]+", s.lower()) if len(w) > 2}


def path_features(doc, args, hmap):
    """Feature rows for every leaf path of a response (in paths() order), plus the path list."""
    P = list(paths(doc))[:CAP]
    vals = leaf_values(doc)
    argw = words(args or "")
    n = len(P)
    rows = []
    for idx, p in enumerate(P):
        segs = [s for s in p.split("/") if s]
        leaf = next((s for s in reversed(segs) if s != "*"), "")
        parent = next((s for s in reversed(segs[:-1]) if s != "*"), "") if len(segs) > 1 else ""
        v = vals.get(p, [])
        sv = [x if isinstance(x, str) else json.dumps(x) for x in v]
        cnt = len(v)
        lens = [len(x) for x in sv] or [0]
        distinct = len(set(sv))
        f = {
            "bias": 1.0,
            "depth": len(segs) / 6,
            "stars": p.count("*") / 3,
            "in_array": float("*" in p),
            "pos": idx / max(1, n - 1),
            "n_paths": math.log1p(n) / 6,
            "log_count": math.log1p(cnt) / 6,
            "distinct": distinct / cnt if cnt else 0.0,
            "constant": float(cnt > 1 and distinct == 1),
            "empty": float(cnt == 0) + (sum(1 for x in sv if x in ("", "[]", "{}")) / cnt if cnt else 0.0),
            "log_len": math.log1p(sum(lens) / len(lens)) / 8,
            "long": float(sum(lens) / len(lens) > 200),
            "short": float(sum(lens) / len(lens) <= 12),
            "is_str": sum(isinstance(x, str) for x in v) / cnt if cnt else 0.0,
            "is_num": sum(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v) / cnt if cnt else 0.0,
            "is_bool": sum(isinstance(x, bool) for x in v) / cnt if cnt else 0.0,
            "is_url": sum(bool(URL_RE.match(x)) for x in sv) / cnt if cnt else 0.0,
            "opaque": sum(bool(OPAQUE_RE.match(x)) for x in sv) / cnt if cnt else 0.0,
            "spaces": sum(x.count(" ") for x in sv) / max(1, sum(lens)),
            "arg_name": float(bool(words(leaf) & argw)),
            "arg_value": float(any(argw & words(x) for x in sv[:20])) if argw else 0.0,
            "h": hmap.get(p, (None, None))[0] if hmap.get(p, (None, None))[0] is not None else 0.0,
            "h_args": hmap.get(p, (None, None))[1] if hmap.get(p, (None, None))[1] is not None else 0.0,
            "h_none": float(hmap.get(p, (None, None))[1] is None),
        }
        for g, rx in GROUP_RE.items():
            f["leaf_" + g] = float(bool(rx.search(leaf.lower())))
            f["parent_" + g] = float(bool(rx.search(parent.lower())))
        rows.append(f)
    return P, rows


def build():
    data = []
    for cid in range(len(pool)):
        src = pool[cid]
        doc = json.loads(src["text"])
        hmap = {q["path"]: (q["h"], q["h_args"]) for q in feats[str(cid)]["paths"]}
        P, rows = path_features(doc, src["args"], hmap)
        lab = labels[str(cid)]
        lp = {q["path"]: lab[str(q["i"])] for q in feats[str(cid)]["paths"]}
        data.append((cid, server(src["tool"]), P, rows, [lp.get(p) for p in P]))
    return data


def main():
    a = sys.argv[1:]
    kind = a[0] if a and not a[0].startswith("--") else "linear"
    target = a[a.index("--target") + 1] if "--target" in a else "labels"
    data = build()
    names = list(data[0][3][0].keys())
    X = {cid: np.array([[r[k] for k in names] for r in rows]) for cid, _, _, rows, _ in data}
    if target == "labels":
        Y = {cid: y for cid, _, _, _, y in data}
    else:                                         # distil a model's scores over every path (no labels needed)
        sc = json.load(open(f"results/scores/{target}.json"))["scores"]
        Y = {cid: (sc[str(cid)] + [None] * CAP)[:len(P)] for cid, _, P, _, _ in data}
    out = {}
    servers = sorted({s for _, s, _, _, _ in data})
    for s in servers:
        tr = [(cid) for cid, sv, _, _, _ in data if sv != s]
        te = [(cid) for cid, sv, _, _, _ in data if sv == s]
        xs, ys, ws = [], [], []
        for cid in tr:
            for x, y in zip(X[cid], Y[cid]):
                if y is not None:
                    xs.append(x)
                    ys.append(float(y) / (2.0 if target == "labels" else 1.0))
                    ws.append(1.0 / len(X[cid]))            # every response counts the same
        xs, ys, ws = np.array(xs), np.array(ys), np.array(ws)
        if kind == "linear":
            from sklearn.linear_model import Ridge
            m = Ridge(alpha=1.0).fit(xs, ys, sample_weight=ws)
        else:
            from sklearn.ensemble import HistGradientBoostingRegressor
            m = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=20,
                                              random_state=0).fit(xs, ys, sample_weight=ws)
        for cid in te:
            out[str(cid)] = [float(v) for v in m.predict(X[cid])]
    tag = f"learned_{kind}" + ("" if target == "labels" else f"_from_{target}")
    os.makedirs("results/scores", exist_ok=True)
    json.dump({"scores": out, "meta": {}}, open(f"results/scores/{tag}.json", "w"))
    print(f"wrote results/scores/{tag}.json ({len(out)} responses, {len(names)} features)")
    if kind == "linear":                            # the deployable version: fit on everything, print the size
        from sklearn.linear_model import Ridge
        xs = np.vstack([X[c] for c in X]); ys = [y for c in X for y in Y[c]]
        keep = [i for i, y in enumerate(ys) if y is not None]
        m = Ridge(alpha=1.0).fit(xs[keep], np.array([ys[i] for i in keep], dtype=float))
        top = sorted(zip(names, m.coef_), key=lambda t: -abs(t[1]))[:12]
        print("largest weights:", ", ".join(f"{k} {v:+.2f}" for k, v in top))


if __name__ == "__main__":
    main()
