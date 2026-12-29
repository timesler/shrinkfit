"""Score every field path of the 238 labelled responses with one model call per response.

usage: python score.py <config> [<config> ...] [--n N] [--workers W]

Writes results/scores/<config>.json: {"scores": {case: [score per path, in all_fields order]}, "meta": {...}}.
A config is "<family>:<model>:<variant>" (see CONFIGS for the named ones). Families:

  dec    Decisions API (Jev and the other decision models). Variants:
           noul      shipped prompt: tool call + field list with two example values; one yes/no question per field
           noul4     the same with the 4 most similar labelled examples from the OTHER fold of servers (as shipped)
           noulP     Tim's simple baseline (a): tool call + the payload (whole if <= 12K chars, else a skeleton)
                     + field list; one yes/no question per field
           choiceP   Tim's simple baseline (b): the same state, ONE choice question whose options are the fields
           scoreP    the same state, one 3-level score question (drop / useful / essential) per field
  chat   a chat LLM in one call, reading probabilities from logprobs. Variants:
           ynP       payload + numbered fields; the model writes `f<i>=Y|N` for every field; P(Y) from logprobs
           rankP     payload + numbered fields; the model lists field ids from most to least worth keeping

The API key is read from the environment or ~/.zshrc and never printed or saved.
"""
import json
import os
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import all_fields, fold, load, payload_view, post  # noqa: E402

CAP = 150             # fields scored per response (the rest keep the built-in score)
DEC_URL = "https://openrouter.ai/api/v1/decisions"
CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
GOAL = ("one of the fields worth keeping when this response is truncated so that an agent can still scan what it "
        "contains (some descriptive content) and make targeted follow-up calls (identifiers, URLs)")
INTRO = ("An agent called a tool and the response is too large for its context, so it will be cut down to a character "
         "budget by dropping whole fields (JSON paths; `*` is any array item) from every record. Decide which fields "
         "are worth keeping: the agent must still be able to scan what the response contains (titles, names, short "
         "descriptive content, status, dates that matter) and make targeted follow-up calls (the primary identifier "
         "or URL of each record). Plumbing (avatars, icons, API self-links, redundant ids, empty or constant fields, "
         "styling, internal metadata) is not worth keeping.")

feats, labels, pool = load()
BANKS = {0: json.load(open("data/bank_fold0.json")), 1: json.load(open("data/bank_fold1.json"))}


def words(s):
    return {w for w in re.split(r"[^a-z0-9]+", s.lower()) if len(w) > 1}


def pick_examples(tool, fields, k):
    """The k bank entries most similar by field-name/tool word overlap, one per tool, from the other fold."""
    bank = BANKS[1 - fold(tool)]
    mine = words(tool) | set().union(*(words(f["path"]) for f in fields))
    scored = []
    for e in bank:
        theirs = words(e["tool"]) | set().union(*(words(f["path"]) for f in e["fields"]))
        scored.append((len(mine & theirs) / max(1, len(mine | theirs)), e))
    out, seen = [], set()
    for s, e in sorted(scored, key=lambda x: -x[0]):
        if e["tool"] in seen:
            continue
        seen.add(e["tool"])
        out.append(e)
        if len(out) == k:
            break
    return out


def case(cid):
    src = pool[cid]
    doc = json.loads(src["text"])
    return src, doc, all_fields(doc)[:CAP]


# ---------------------------------------------------------------- Decisions API

def dec_request(model, variant, cid):
    src, doc, F = case(cid)
    call = {"name": src["tool"], "arguments": src["args"][:400]}
    if variant in ("noul", "noul4"):
        state = {}
        if variant == "noul4":
            state["task"] = ("Judge each output field of the LAST tool call the way the labelled examples do. A verdict of "
                             "essential or useful means worth keeping; drop means not worth keeping.")
            state["labelled_examples"] = [{"tool_call": {"name": e["tool"], "arguments": e["arguments"]},
                                           "fields": e["fields"]} for e in pick_examples(src["tool"], F, 4)]
        state["tool_call"] = call
        state["output_fields"] = [{"path": f["path"], "example_values": f["samples"]} for f in F]
        qs = {f"p{i}": {"type": "noul", "instructions": f"Is the output field `{f['path']}` {GOAL}?"} for i, f in enumerate(F)}
    else:
        view, kind = payload_view(src["text"])
        state = {"task": INTRO, "tool_call": call, f"response ({'complete' if kind == 'full' else 'schema-preserving skeleton: arrays cut to their first items, strings cut'})": view,
                 "fields": [f["path"] for f in F]}
        if variant == "noulP":
            qs = {f"p{i}": {"type": "noul", "instructions": f"Is the field `{f['path']}` worth keeping?"} for i, f in enumerate(F)}
        elif variant == "scoreP":
            qs = {f"p{i}": {"type": "score", "instructions": f"How worth keeping is the field `{f['path']}`?",
                            "criteria": ["drop: not worth its space", "useful: keep if there is room", "essential: must keep"]}
                  for i, f in enumerate(F)}
        elif variant == "choiceP":
            qs = {"best": {"type": "choice", "instructions": "Which field is the most worth keeping?",
                           "criteria": {f["path"]: None for f in F}}}
        else:
            raise ValueError(variant)
    return {"model": model, "state": json.dumps(state, ensure_ascii=False), "questions": qs}, F


def dec_scores(variant, ans, F):
    if variant == "choiceP":
        pr = ans["best"]["probabilities"]
        return [float(pr.get(f["path"], 0.0)) for f in F]
    if variant == "scoreP":
        out = []
        for i in range(len(F)):
            a = ans[f"p{i}"]
            if "probabilities" in a and isinstance(a["probabilities"], (list, dict)):
                p = a["probabilities"]
                p = list(p.values()) if isinstance(p, dict) else p
                out.append(sum(j * float(x) for j, x in enumerate(p)) / 2)
            else:
                out.append(float(a.get("score", a.get("position", 0))))
        return out
    return [float(ans[f"p{i}"]["noul"]) for i in range(len(F))]


# ---------------------------------------------------------------- chat LLM with logprobs

def chat_messages(variant, cid):
    src, doc, F = case(cid)
    view, kind = payload_view(src["text"])
    listing = "\n".join(f"f{i} {f['path']}" for i, f in enumerate(F))
    user = (f"Tool call: {json.dumps({'name': src['tool'], 'arguments': src['args'][:400]}, ensure_ascii=False)}\n\n"
            f"Response ({'complete' if kind == 'full' else 'schema-preserving skeleton: arrays cut to their first items, strings cut'}):\n{view}\n\n"
            f"Fields:\n{listing}\n\n")
    if variant == "ynP":
        user += (f"For every field, in order, write one line `f<i>=Y` if it is worth keeping or `f<i>=N` if not, from f0 to "
                 f"f{len(F) - 1}. Write nothing else.")
    else:
        user += ("List the field ids from most to least worth keeping, comma separated (e.g. `f3,f0,f7,...`), every field "
                 "exactly once. Write nothing else.")
    return [{"role": "system", "content": INTRO}, {"role": "user", "content": user}], F


def yn_from_logprobs(content_lp, n):
    """P(Y) per field from the token logprobs of `f<i>=Y|N` lines."""
    import math
    out = [None] * n
    text = ""
    for t in content_lp:
        tok = t["token"]
        m = re.search(r"f(\d+)=\s*$", text)
        if m and tok.strip() in ("Y", "N"):
            i = int(m.group(1))
            py = pn = 0.0
            for alt in t.get("top_logprobs") or []:
                s = alt["token"].strip()
                if s == "Y":
                    py += math.exp(alt["logprob"])
                elif s == "N":
                    pn += math.exp(alt["logprob"])
            if py + pn == 0:
                py, pn = (1.0, 0.0) if tok.strip() == "Y" else (0.0, 1.0)
            if i < n:
                out[i] = py / (py + pn)
        text += tok
    return out


def chat_scores(variant, r, F):
    msg = r["choices"][0]
    text = msg["message"].get("content") or ""
    n = len(F)
    if variant == "ynP":
        lp = (msg.get("logprobs") or {}).get("content") or []
        s = yn_from_logprobs(lp, n) if lp else [None] * n
        for m in re.finditer(r"f(\d+)\s*=\s*([YN])", text):       # no logprobs: the hard answer
            i = int(m.group(1))
            if i < n and s[i] is None:
                s[i] = 1.0 if m.group(2) == "Y" else 0.0
        return [0.5 if x is None else x for x in s], bool(lp)
    ids = [int(x) for x in re.findall(r"f(\d+)", text)]
    seen, order = set(), []
    for i in ids:
        if i < n and i not in seen:
            seen.add(i)
            order.append(i)
    s = [0.0] * n
    for pos, i in enumerate(order):
        s[i] = 1.0 - pos / max(1, n)
    return s, False


# ---------------------------------------------------------------- driver

def score_one(cfg, cid):
    fam, rest = cfg.split(":", 1)            # model ids may themselves contain ':' (e.g. ':free')
    model, variant = rest.rsplit(":", 1)
    for attempt in range(3):
        try:
            if fam == "dec":
                body, F = dec_request(model, variant, cid)
                r, dt = post(DEC_URL, body, timeout=120)
                s = dec_scores(variant, r["answers"], F)
                lp = None
            else:
                msgs, F = chat_messages(variant, cid)
                body = {"model": model, "messages": msgs, "temperature": 0, "max_tokens": 12 * len(F) + 50}
                if variant == "ynP":
                    body.update({"logprobs": True, "top_logprobs": 5})
                body["reasoning"] = {"enabled": False}
                r, dt = post(CHAT_URL, body, timeout=180)
                s, lp = chat_scores(variant, r, F)
            u = r.get("usage", {})
            return cid, s, dt, u.get("prompt_tokens", u.get("input_tokens", 0)), float(u.get("cost") or 0), lp, None
        except Exception as e:  # noqa: BLE001
            err = str(e)[:200]
            time.sleep(2)
    return cid, None, 0, 0, 0, None, err


CONFIGS = {
    "jev113_noul4": "dec:typesafe/jev-1.13:noul4",
}


def main():
    a = sys.argv[1:]
    n = int(a[a.index("--n") + 1]) if "--n" in a else None
    workers = int(a[a.index("--workers") + 1]) if "--workers" in a else 6
    names = [x for i, x in enumerate(a) if not x.startswith("--") and (i == 0 or a[i - 1] not in ("--n", "--workers"))]
    os.makedirs("results/scores", exist_ok=True)
    ids = list(range(len(feats)))[:n]
    for name in names:
        cfg = CONFIGS.get(name, name)
        tag = name.replace("/", "_").replace(":", "__")
        path = f"results/scores/{tag}.json"
        old = json.load(open(path)) if os.path.exists(path) else {"scores": {}, "meta": {}}
        todo = [c for c in ids if str(c) not in old["scores"]]
        with ThreadPoolExecutor(workers) as ex:
            res = list(ex.map(lambda c: score_one(cfg, c), todo))
        errs = [r for r in res if r[1] is None]
        for r in res:
            if r[1] is not None:
                old["scores"][str(r[0])] = r[1]
                old["meta"][str(r[0])] = {"ms": round(r[2] * 1000), "in_tokens": r[3], "cost": r[4], "logprobs": r[5]}
        json.dump(old, open(path, "w"))
        m = [old["meta"][str(c)] for c in ids if str(c) in old["meta"]]
        lat = sorted(x["ms"] for x in m) or [0]
        print(f"{name} ({cfg}): {len(m)}/{len(ids)} scored, {len(errs)} failed{(' e.g. ' + errs[0][6]) if errs else ''}; "
              f"latency median {statistics.median(lat)} ms p90 {lat[int(len(lat) * .9) - 1] if len(lat) > 1 else lat[0]} ms; "
              f"mean input tokens {statistics.mean(x['in_tokens'] for x in m) if m else 0:.0f}; cost ${sum(x['cost'] for x in m):.4f}"
              + (f"; logprobs present in {sum(1 for x in m if x['logprobs'])}" if cfg.startswith("chat") and "ynP" in cfg else ""))


if __name__ == "__main__":
    main()
