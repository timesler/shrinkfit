"""Score fields with a local open-weight decision model (T-Decision-1, GGUF) served by llama.cpp. No API key.

usage: python local_tdecision.py <url> <tag> <variant> <tokenizer dir> [--n N] [--ids 0,5,9]

Start the server first, e.g. CPU only:
  llama-server -m T-Decision-1-2B-Q4_K_M.gguf --port 30000 -c 32768 -b 32768 -ub 32768 --parallel 1 \
      --no-cache-prompt --no-context-shift -ngl 0
The prompt and the label read-out follow the model's own adapter (src/tdecision_adapter.py on its model card): one
prompt per question, options labelled A, B, ..., AA, ... (one token each, ids from tokenizer/new256-profile.json),
probabilities from the logprobs of those label tokens at the first answer position, normalised over the options.

Variants (one forward pass per question, so the number of questions is the latency):
  choice   ONE question, its options the fields (path + two example values): the distribution is the ranking
  noulS    one yes/no question per field, each with a SHORT state (the tool call and that field's examples)
  noul     one yes/no question per field with the shipped state (every field with examples); slow, latency only
Writes results/scores/<tag>.json like score.py, with per-response latency.
"""
import json
import math
import os
import statistics
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import load  # noqa: E402
from score import GOAL, case  # noqa: E402

LABELS = ("A B C D E F G H I J K L M N O P Q R S T U V W X Y Z AA AB AC AD AE AF AG AH AI AJ AK AL AM AN AO AP AQ AR "
          "AS AT AU AV AW AX AY AZ BA BB BC BD BE BF BG BH BI BJ BK BL BM BN BO BP BR BS BT BU BV BW BX BY CA CB CC CD CE "
          "CF CG CH CI CK CL CM CN CO CP CR CS CT CU CV CW CX CY DA DB DC DD DE DF DG DH DI DJ DK DL DM DN DO DP DR DS DT "
          "DU DV DW DX DY EA EB EC ED EE EF EG EH EI EK EL EM EN EO EP EQ ER ES ET EU EV EW EX EZ FA FB FC FD FE FF FG FH "
          "FI FK FL FM FN FO FP FR FS FT FU FW FX FY GA GB GC GD GE GF GG GH GI GL GM GN GO GP GR GS GT GU GV GW GX GY HA "
          "HB HC HD HE HF HG HH HI HK HL HM HN HO HP HQ HR HS HT HU HV HW HX HY HZ IA IB IC ID IE IF IG IH II IJ IK IL IM "
          "IN IO IP IQ IR IS IT IU IV IW IX IZ JA JB JC JD JE JI JJ JK JM JO JP JR JS JT JU").split()


def js(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def prompt(state, instructions, choices):
    content = ("Decide using the state below. Return only the label of the best option.\n"
               f"State:\n{js(state)}\nQuestion:\n{instructions}\nOptions:\n"
               + "\n".join(f"{c}: {x}" for c, x in zip(LABELS, choices)))
    return f"<|im_start|>user\n{content}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


def label_probs(url, text, ids, vocab):
    # the adapter tries the top 256 first; low-probability labels are often outside it, which costs a second
    # forward pass, so ask for the whole vocabulary at once
    for n_probs in ((64, vocab) if len(ids) <= 2 else (vocab,)):
        body = {"prompt": text, "n_predict": 1, "temperature": 0.0, "cache_prompt": False, "stream": False,
                "ignore_eos": True, "n_probs": n_probs, "post_sampling_probs": False}
        req = urllib.request.Request(url + "/completion", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1800) as r:
            v = json.load(r)
        got = {row["id"]: row["logprob"] for row in v["completion_probabilities"][0]["top_logprobs"] if row["id"] in ids}
        if len(got) == len(ids):
            raw = [got[i] for i in ids]
            peak = max(raw)
            w = [math.exp(x - peak) for x in raw]
            t = math.fsum(w)
            return [x / t for x in w], v.get("tokens_evaluated", 0)
    raise RuntimeError("label tokens missing from logprobs")


def score_case(url, variant, cid, token_ids, vocab):
    src, doc, F = case(cid)
    call = {"name": src["tool"], "arguments": src["args"][:400]}
    toks = 0
    if variant == "choice":
        F = F[:len(LABELS)]
        state = {"tool_call": call, "task": "The response of this tool call will be cut down by dropping whole fields."}
        choices = [f"`{f['path']}` e.g. {js(f['samples'])}" for f in F]
        p, toks = label_probs(url, prompt(state, f"Which output field is most clearly {GOAL}?", choices),
                              token_ids[:len(F)], vocab)
        return p, toks
    out = []
    for f in F:
        if variant == "noulS":
            state = {"tool_call": call, "output_field": {"path": f["path"], "example_values": f["samples"]}}
        else:
            state = {"tool_call": call, "output_fields": [{"path": g["path"], "example_values": g["samples"]} for g in F]}
        p, t = label_probs(url, prompt(state, f"Is the output field `{f['path']}` {GOAL}?", ["False", "True"]),
                           token_ids[:2], vocab)
        out.append(p[1])
        toks += t
    return out, toks


def main():
    a = sys.argv[1:]
    url, tag, variant, tokdir = a[:4]
    n = int(a[a.index("--n") + 1]) if "--n" in a else None
    feats, _, _ = load()
    ids = [int(x) for x in a[a.index("--ids") + 1].split(",")] if "--ids" in a else list(range(len(feats)))[:n]
    token_ids = json.load(open(os.path.join(tokdir, "new256-profile.json")))["token_ids"]
    with urllib.request.urlopen(url + "/v1/models") as r:
        vocab = int(json.load(r)["data"][0]["meta"]["n_vocab"])
    path = f"results/scores/{tag}.json"
    old = json.load(open(path)) if os.path.exists(path) else {"scores": {}, "meta": {}}
    for cid in ids:
        if str(cid) in old["scores"]:
            continue
        t = time.time()
        s, toks = score_case(url, variant, cid, token_ids, vocab)
        dt = time.time() - t
        old["scores"][str(cid)] = s
        old["meta"][str(cid)] = {"ms": round(dt * 1000), "in_tokens": toks, "cost": 0.0, "fields": len(s)}
        json.dump(old, open(path, "w"))
        print(f"case {cid}: {len(s)} fields, {toks} tokens, {dt:.1f}s", flush=True)
    m = [old["meta"][str(c)] for c in ids if str(c) in old["meta"]]
    lat = [x["ms"] for x in m]
    print(f"{tag}: {len(m)} responses; latency median {statistics.median(lat) / 1000:.2f}s, "
          f"mean {statistics.mean(lat) / 1000:.2f}s, max {max(lat) / 1000:.2f}s; mean tokens "
          f"{statistics.mean(x['in_tokens'] for x in m):.0f}")


if __name__ == "__main__":
    main()
