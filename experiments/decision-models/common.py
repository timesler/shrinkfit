"""Shared pieces for the decision-model re-evaluation (see README.md).

Data: the 238 labelled MCP-Atlas responses of experiments/path-selection. The full responses are not committed; rebuild
them with experiments/path-selection/scripts/ml_pool.py (it is deterministic: the rebuilt pool matches the committed
previews of all 238 cases). Run every script from a work directory that holds `data/` (a copy of
experiments/path-selection/data) and `work/pool_all.json`.
"""
import json
import os
import random
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "path-selection", "scripts"))
from ml_paths import paths  # noqa: E402

BIN = os.environ.get("SHRINKFIT_BIN", "shrinkfit")
FOLD0 = {"oxylabs", "national-parks", "open-library", "wikipedia", "memory", "twelvedata", "arxiv", "google-workspace", "alchemy"}
FRACS = (0.05, 0.10, 0.25, 0.50)


def load():
    feats = json.load(open("data/lab_feats.json", encoding="utf-8"))
    labels = json.load(open("data/lab_labels.json", encoding="utf-8"))
    pool = json.load(open("work/pool_all.json", encoding="utf-8"))
    return feats, labels, pool


def server(tool):
    return tool.split("_")[0]


def fold(tool):
    return 0 if server(tool) in FOLD0 else 1


def api_key():
    """OPENROUTER_API_KEY from the environment, else from ~/.zshrc. Never printed or written anywhere."""
    k = os.environ.get("OPENROUTER_API_KEY")
    if k:
        return k
    for line in open(os.path.expanduser("~/.zshrc"), encoding="utf-8"):
        m = re.match(r"\s*(?:export\s+)?OPENROUTER_API_KEY=['\"]?([^'\"\s]+)", line)
        if m:
            k = m.group(1)
    if not k:
        raise SystemExit("no OPENROUTER_API_KEY")
    return k


def post(url, body, timeout=120, tries=4):
    data = json.dumps(body).encode()
    last = None
    for a in range(tries):
        req = urllib.request.Request(url, data, {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"})
        t = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r), time.time() - t
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
            if e.code in (408, 429, 500, 502, 503, 504) and a < tries - 1:
                time.sleep(2 * (a + 1))
                continue
            raise RuntimeError(last)
        except (urllib.error.URLError, TimeoutError) as e:
            last = str(e)
            if a < tries - 1:
                time.sleep(2 * (a + 1))
                continue
            raise RuntimeError(last)
    raise RuntimeError(last)


# ---------------------------------------------------------------- the payload as the model sees it

def leaf_values(o, p="", out=None):
    out = {} if out is None else out
    if isinstance(o, dict):
        for k, v in o.items():
            leaf_values(v, p + "/" + k, out)
    elif isinstance(o, list):
        for v in o:
            leaf_values(v, p + "/*", out)
    elif o is not None:
        out.setdefault(p or "/", []).append(o)
    return out


def all_fields(doc, samples=2, chars=60):
    """Every unique leaf path (shrinkfit notation) with up to `samples` distinct example values."""
    vals = leaf_values(doc)
    out = []
    for p in paths(doc):
        ss = []
        for x in vals.get(p, []):
            x = x if isinstance(x, str) else json.dumps(x)
            x = x[:chars]
            if x not in ss:
                ss.append(x)
            if len(ss) >= samples:
                break
        out.append({"path": p, "samples": ss, "count": len(vals.get(p, []))})
    return out


def skeleton(o, items=2, chars=80):
    """A schema-preserving miniature: every key kept, arrays cut to their first `items` distinct-shape items,
    strings cut to `chars`."""
    if isinstance(o, dict):
        return {k: skeleton(v, items, chars) for k, v in o.items()}
    if isinstance(o, list):
        kept, shapes = [], set()
        for v in o:
            sh = json.dumps(sorted(paths(v))) if isinstance(v, (dict, list)) else type(v).__name__
            if sh in shapes and len(kept) >= 1:
                continue
            shapes.add(sh)
            kept.append(skeleton(v, items, chars))
            if len(kept) >= items:
                break
        if len(o) > len(kept):
            kept.append(f"...[{len(o) - len(kept)} more items]")
        return kept
    if isinstance(o, str) and len(o) > chars:
        return o[:chars] + f"...[+{len(o) - chars} chars]"
    return o


def payload_view(text, full_cap=12000, items=2, chars=80):
    """The full response when it fits in `full_cap` characters, else the skeleton (shrunk further if needed)."""
    if len(text) <= full_cap:
        return text, "full"
    doc = json.loads(text)
    for it, ch in ((items, chars), (1, 60), (1, 30), (1, 15)):
        s = json.dumps(skeleton(doc, it, ch), ensure_ascii=False, separators=(",", ":"))
        if len(s) <= full_cap:
            return s, "skeleton"
    return s[:full_cap] + "...[cut]", "skeleton-cut"


# ---------------------------------------------------------------- scores -> what survives -> metrics

def rank(scores):
    """Scores to their rank within the response, 0 (lowest) to 1 (highest); ties share."""
    n = len(scores)
    if n < 2:
        return [1.0] * n
    order = sorted(range(n), key=lambda i: scores[i])
    out = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        r = (i + j) / 2 / (n - 1)
        for k in range(i, j + 1):
            out[order[k]] = r
        i = j + 1
    return out


def run_cli(text, budget, args, field_scores=None, weight=1.0, extra=()):
    cmd = [BIN, "-n", str(budget), "-i", "0", "--array-strategy", "condense", "--no-notice", "--no-save-full"]
    if args:
        cmd += ["--arguments", args]
    if field_scores:
        cmd += ["--field-scores", json.dumps(field_scores), "--field-score-weight", str(weight)]
    cmd += list(extra)
    p = subprocess.run(cmd, input=text.encode(), capture_output=True)
    try:
        return json.loads(p.stdout.decode("utf-8")), len(p.stdout)
    except Exception:
        return None, len(p.stdout)


def greedy_fill(doc, scores_by_path, budget):
    """The simplest pruner: add whole leaf paths in score order while the pruned document still fits.

    A path is kept in every record that has it. Strings are kept whole, arrays of scalars whole. This ignores
    everything condense knows (previews, water-filling, sampling); it is here to see how far ranking alone goes."""
    order = sorted(scores_by_path, key=lambda p: -scores_by_path[p])

    def project(o, keep, p=""):
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                q = p + "/" + k
                if any(x == q or x.startswith(q + "/") for x in keep):
                    out[k] = project(v, keep, q)
            return out
        if isinstance(o, list):
            q = p + "/*"
            return [project(v, keep, q) for v in o] if any(x == q or x.startswith(q + "/") for x in keep) or (p in keep) else []
        return o

    keep = set()
    size = 2
    for pth in order:
        trial = keep | {pth}
        s = len(json.dumps(project(doc, trial), ensure_ascii=False, separators=(",", ":")))
        if s <= budget:
            keep = trial
            size = s
    return keep, size


def outcome(c, lab, present):
    P = c["paths"]
    tot = sum(lab[str(i)] for i in range(len(P)))
    ess = [i for i in range(len(P)) if lab[str(i)] >= 1.5]
    if tot <= 0 or not ess:
        return None
    kept = [P[i]["path"] in present for i in range(len(P))]
    return (sum(lab[str(i)] for i in range(len(P)) if kept[i]) / tot, sum(1 for i in ess if kept[i]) / len(ess))


def budget_for(text, frac):
    return max(400, int(len(text) * frac))


def paired_ci(d, B=2000, seed=0):
    rng = random.Random(seed)
    bs = sorted(statistics.mean(rng.choices(d, k=len(d))) for _ in range(B))
    return statistics.mean(d), bs[int(0.025 * B)], bs[int(0.975 * B) - 1]


def cluster_ci(d_by_server, B=2000, seed=0):
    """Bootstrap over servers (clusters), the honest interval when one server dominates."""
    rng = random.Random(seed)
    groups = list(d_by_server.values())
    bs = []
    for _ in range(B):
        pick = rng.choices(groups, k=len(groups))
        flat = [x for g in pick for x in g]
        bs.append(statistics.mean(flat))
    bs.sort()
    flat = [x for g in groups for x in g]
    return statistics.mean(flat), bs[int(0.025 * B)], bs[int(0.975 * B) - 1]
