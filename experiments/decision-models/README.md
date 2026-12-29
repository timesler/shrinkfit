# Re-evaluating decision models for field scoring (December 2026)

Which model, prompt and pruner should `jev` (model scoring) use, and is there a usable option with no API key?

Everything here is measured on the 238 labelled MCP-Atlas responses of
[`experiments/path-selection`](../path-selection/README.md) (19 servers; one response has no essential field, so
n = 237 at most). The metric is the **share of labelled value kept** after shrinking to 5, 10, 25 and 50% of the
response size with the real CLI (`condense`, with the call's arguments). Differences are paired against the built-in
heuristic on the same responses, with 95% bootstrap intervals over responses and, separately, over servers.

## Findings

1. **`typesafe/jev-1.16` with no labelled examples is the best default.** +0.072 over the heuristic at a 25%
   budget (cases [+0.048, +0.099], servers [+0.029, +0.105], 86 wins / 25 losses, n = 237). It is level with the
   previous default, `jev-1.13` with 4 examples (difference -0.001 [-0.019, +0.017]), at about 28% of the cost
   ($0.10 against $0.36 per 1,000 requests) and a median of about 135 ms.
2. **Labelled examples hurt `jev-1.16`** (-0.061 at 25% [-0.086, -0.036] against no examples). They helped `jev-1.13`.
3. **No other decision model beats it.** 28 others were tried: 14 on every response and 14 only on a 60-response
   screen. The best (`liquid/d1.3-ultra`, `perplexity/guardian-1-decider`, `liquid/d1.3`, `jev-1.14`,
   `baseten/groundhog-1`, `google/gemini-decision-2`) are within noise of `jev-1.16` and cost the same or more;
   several reject responses with more than 64 to 128 fields.
4. **Putting the payload in the request does not help.** With the response (whole, or a skeleton) in the state:
   yes/no per field -0.024, one `choice` question +0.022, a 3-level `score` per field +0.039 at 25%. Their rankings
   are good (AUC 0.90 to 0.96) but the plain field list with two example values does better end to end.
5. **Chat models are not competitive.** One call with the payload, answers read from logprobs (yes/no per field) or
   as a ranking: +0.009 to +0.030 at best, 5 times slower.
6. **Mixing in the heuristic makes it worse** (+0.034 at 50/50, +0.047 at 70/30, against +0.072 alone). An ensemble
   of three models reaches +0.082 for three times the cost: not worth it.
7. **The simplest pruner is much worse.** Adding whole fields in score order until the budget is full loses 0.08 to
   0.33 against `condense` at 5 to 25%, whatever the scorer. `condense` stays.
8. **No-key options.** A local open-weight decision model (T-Decision-1 2B, Apache-2.0, 2.17 GB) gives about half of
   Jev's gain at 3 s per response on CPU. A learned linear model over path features gives nothing (+0.001). See below.
9. **Part of every model's gain is mechanical.** The heuristic's own scores sent through the same rank-based path
   (`heuristic_rank`) give +0.050 at 25% and +0.051 at 50%, but -0.025 at 5% and -0.010 at 10%.

The first 60 responses flattered several models (`jev-1.14` showed +0.140 there and +0.065 on all 237): screen
results are only a filter, and the screen-only rows in the table should be read that way.

## Results

Full tables: [`results/summary_condense.md`](results/summary_condense.md) (every scorer) and
[`results/summary_greedy.md`](results/summary_greedy.md) (the greedy pruner). The main rows, `condense`:

| scorer | 5% | 10% | 25% | 50% | diff at 25% | 95% CI (cases) | 95% CI (servers) | W/L | n | median ms | $ / 1k calls |
|---|---|---|---|---|---|---|---|---|---|---|---|
| heuristic (built in) | 0.534 | 0.661 | 0.720 | 0.827 | | | | | 237 | | |
| **jev-1.16, no examples** | 0.565 | 0.709 | 0.792 | 0.847 | **+0.072** | [+0.048, +0.099] | [+0.029, +0.105] | 86/25 | 237 | 134 | 0.10 |
| jev-1.13, 4 examples (shipped in 0.4.0) | 0.561 | 0.706 | 0.793 | 0.847 | +0.073 | [+0.048, +0.101] | [+0.032, +0.103] | 93/31 | 237 | 140 | 0.36 |
| jev-1.13, no examples | 0.554 | 0.678 | 0.780 | 0.834 | +0.060 | [+0.034, +0.088] | [+0.009, +0.105] | 78/42 | 237 | 115 | 0.20 |
| jev-1.16, 4 examples | 0.550 | 0.683 | 0.731 | 0.839 | +0.011 | [-0.016, +0.039] | [-0.067, +0.060] | 79/39 | 237 | 168 | 0.18 |
| jev-1.14, no examples | 0.549 | 0.685 | 0.785 | 0.841 | +0.065 | [+0.039, +0.093] | [+0.018, +0.105] | 79/37 | 237 | 125 | 0.20 |
| liquid/d1.3-ultra | 0.576 | 0.724 | 0.791 | 0.843 | +0.072 | [+0.050, +0.093] | [+0.026, +0.104] | 76/20 | 215 | 304 | 0.16 |
| perplexity/guardian-1-decider | 0.564 | 0.703 | 0.790 | 0.840 | +0.069 | [+0.048, +0.093] | [+0.028, +0.102] | 81/30 | 236 | 194 | 0.10 |
| liquid/d1.3 | 0.569 | 0.707 | 0.789 | 0.843 | +0.068 | [+0.044, +0.093] | [+0.012, +0.112] | 79/22 | 215 | 349 | 0.07 |
| baseten/groundhog-1 (open weights) | 0.554 | 0.697 | 0.784 | 0.833 | +0.064 | [+0.041, +0.090] | [+0.016, +0.102] | 80/31 | 237 | 323 | 0.23 |
| google/gemini-decision-2 | 0.563 | 0.704 | 0.782 | 0.854 | +0.064 | [+0.044, +0.084] | [+0.004, +0.109] | 89/21 | 235 | 356 | 0.56 |
| upstage/solar-decide-flash | 0.600 | 0.733 | 0.802 | 0.846 | +0.058 | [+0.025, +0.091] | [+0.001, +0.096] | 63/38 | 198 | 1754 | 3.19 |
| baseten/bison-1 (open weights) | 0.571 | 0.698 | 0.777 | 0.842 | +0.058 | [+0.037, +0.080] | [+0.016, +0.088] | 80/28 | 236 | 432 | 0.64 |
| nvidia/nemotron-3.5-decision-8b (open weights) | 0.608 | 0.756 | 0.801 | 0.846 | +0.053 | [+0.027, +0.081] | [+0.013, +0.118] | 38/26 | 180 | 602 | 1.47 |
| subquadratic/subq-snap-1.3 | 0.566 | 0.702 | 0.777 | 0.846 | +0.052 | [+0.025, +0.080] | [-0.018, +0.107] | 86/27 | 234 | 371 | 0.10 |
| jaredpalmer/kev-4b (open weights) | 0.549 | 0.662 | 0.767 | 0.839 | +0.047 | [+0.027, +0.069] | [+0.003, +0.082] | 71/39 | 237 | 3386 | 0.18 |
| openai/gpt-6-luna-decisions | 0.546 | 0.675 | 0.758 | 0.836 | +0.038 | [+0.012, +0.065] | [+0.007, +0.073] | 69/39 | 237 | 299 | 1.06 |
| microsoft/microsoft-decision-1.1 | 0.530 | 0.672 | 0.745 | 0.823 | +0.025 | [-0.005, +0.055] | [-0.093, +0.103] | 79/43 | 237 | 278 | 0.19 |
| jev-1.16 + payload, 3-level score per field | 0.561 | 0.684 | 0.757 | 0.846 | +0.039 | [+0.013, +0.065] | [-0.047, +0.097] | 86/26 | 232 | 146 | 0.12 |
| jev-1.16 + payload, one choice question | 0.541 | 0.682 | 0.743 | 0.818 | +0.022 | [+0.002, +0.046] | [-0.018, +0.062] | 62/36 | 236 | 129 | 0.07 |
| jev-1.16 + payload, yes/no per field | 0.543 | 0.654 | 0.696 | 0.849 | -0.024 | [-0.054, +0.005] | [-0.158, +0.060] | 77/39 | 237 | 140 | 0.08 |
| chat deepseek-v4.1-flash + payload, ranking | 0.549 | 0.690 | 0.750 | 0.855 | +0.030 | [+0.008, +0.053] | [-0.028, +0.078] | 81/22 | 237 | 733 | 0.21 |
| chat deepseek-v4.1-flash + payload, yes/no logprobs | 0.557 | 0.685 | 0.738 | 0.842 | +0.009 | [-0.013, +0.031] | [-0.058, +0.054] | 67/36 | 231 | 856 | 0.23 |
| chat qwen4-35b-a3b + payload, ranking | 0.549 | 0.680 | 0.735 | 0.841 | +0.015 | [-0.015, +0.043] | [-0.093, +0.085] | 91/38 | 237 | 680 | 0.15 |
| chat qwen4-35b-a3b + payload, yes/no logprobs | 0.504 | 0.590 | 0.683 | 0.829 | -0.035 | [-0.070, -0.003] | [-0.158, +0.046] | 64/64 | 232 | 1130 | 0.17 |
| jev-1.16 70% + heuristic 30% | 0.557 | 0.687 | 0.766 | 0.854 | +0.047 | [+0.028, +0.069] | [+0.018, +0.085] | 70/21 | 237 | | |
| jev-1.16 50% + heuristic 50% | 0.552 | 0.679 | 0.754 | 0.850 | +0.034 | [+0.018, +0.053] | [+0.010, +0.063] | 60/19 | 237 | | |
| ensemble: jev-1.16 + guardian + gemini-2 | 0.573 | 0.718 | 0.801 | 0.850 | +0.082 | [+0.061, +0.105] | [+0.034, +0.115] | 87/19 | 234 | | |
| heuristic through the rank path | 0.509 | 0.651 | 0.770 | 0.878 | +0.050 | [+0.021, +0.081] | [+0.009, +0.118] | 44/34 | 237 | | |
| **local T-Decision-1 2B Q4, one choice question, CPU** | 0.575 | 0.702 | 0.753 | 0.818 | +0.033 | [+0.009, +0.059] | [+0.006, +0.075] | 65/46 | 237 | 3151 | 0 |
| learned linear model (leave-one-server-out) | 0.547 | 0.683 | 0.721 | 0.841 | +0.001 | [-0.018, +0.021] | [-0.024, +0.023] | 47/43 | 237 | | |

Rows with n below 237 are compared with the heuristic on the responses they answered (see the full table for the
heuristic's value on the same responses): the 180 that `nemotron` answered are easier ones, for example. Latency was
measured from one laptop and includes the network.

Screen only (first 60 responses, 10 and 25% budgets; not significant either way unless stated): `perplexity/pplx-decider-v1.3:free`
+0.044, `levanto/sage2` +0.032, `respan/span-02` +0.022, `heygen/heygen-decision-1-turbo` +0.015, `cloudflare/clef-omni`
+0.006, `baseten/joey-1` +0.004, `celeris/celeris-1.1-decision` +0.004, `cloudflare/clef-flash` -0.004,
`scaledown/classify-1` -0.010 (18 s per call), `perplexity/pplx-decider-v1.2` -0.019, `morph/reflex` -0.029,
`cloudflare/clef-2` -0.046, `antdigital/lingdt-decision-fast-1.0:free` -0.055, `nace-ai/drex-max-v2` -0.073 (at most
16 questions per request). `cloudflare/clairic` does not answer yes/no questions.

## The greedy pruner

`common.greedy_fill` adds whole leaf paths in score order while the pruned document still fits: no previews, no
sampling of records, no partial strings. Against the heuristic with `condense`, at 25%: heuristic scores -0.188,
`jev-1.16` -0.119, `jev-1.16` with the payload -0.075 (at 5 and 10% the losses are 0.19 to 0.33). It only catches up at a
50% budget with the payload-based scores (+0.023 [-0.002, +0.052]). Ranking fields is the smaller part of the job;
what `condense` does with the budget inside each field matters more.

## A local model, no API key

**T-Decision-1 2B** ([t-tech/T-Decision-1-2B-GGUF](https://huggingface.co/t-tech/T-Decision-1-2B-GGUF), Apache-2.0,
Qwen3.5-2B base), `Q4_K_M`, 2.17 GB, served by llama.cpp. Notes:

* It needs llama.cpp at or near commit `4c92c5b` (the model card pins it): Homebrew's build 11669 fails to load the
  file (`ssm_beta` tensor missing).
* The model answers one question per forward pass and the prompt cannot be reused between questions (bidirectional
  attention). So the shipped form, one yes/no per field, costs one pass per field: **10 to 40 s per response** on CPU
  (12 responses with 6 to 26 fields). Not usable.
* **One `choice` question whose options are the fields** (path and two example values) needs one pass, and the
  probabilities over the option labels are the ranking. That is what the table row measures.
* Quality (n = 237): +0.041 at 5%, +0.042 at 10%, +0.033 at 25%, -0.009 at 50% against the heuristic. About half of
  Jev's gain at 25%, none at 50%. Against `jev-1.16` on the same responses it is behind at 25% and 50%.
* Latency per response, Apple M4 Pro: **CPU (10 threads) median 3.2 s, mean 4.3 s, 90th percentile 9.1 s, max
  19 s** (mean 1,458 prompt tokens, about 340 tokens/s); Metal GPU median 1.4 s on 20 responses. The cache of scores
  per tool and field set would hide this after the first response of each shape.
* Size: the model is 2.17 GB against a 2.6 MB `shrinkfit` binary (about 820 times), plus about 20 MB of llama.cpp
  libraries. It can only be an opt-in download, never part of the package.

Other open weights seen through the API: `jaredpalmer/kev-4b` (Apache-2.0, a 0.13 GB LoRA on Qwen3.5-4B, +0.047),
`baseten/groundhog-1` (+0.064, size not checked), `nvidia/nemotron-3.5-decision-8b` (17 GB, +0.053 on 180
responses), `baseten/joey-1` (5.4 GB, +0.004 on the screen). T-Decision-1 0.8B (0.98 GB) was not tested.

The learned linear model (`learned.py`, a few hundred weights, could be a constant table in the core) does not beat
the heuristic on servers it has not seen: +0.001 [-0.018, +0.021].

## Recommendation

* Default to `typesafe/jev-1.16` with no examples (done on this branch). Keep yes/no per field, the rank transform,
  weight 1 and `condense`.
* Simplify next: with examples off by default, the bundled bank (96 KB of JSON compiled into every build), the
  similarity picker and the `examples` / `bank` options are only needed by people who bring their own bank. Removing
  them takes out a few hundred lines of `jev.rs`, two options in each binding and a section of the docs. That is a
  breaking change, so it is left for a decision.
* No-key: do not ship a local model. If one is wanted later, make it a separate optional package that downloads
  T-Decision on first use and asks one `choice` question; expect about half the gain and seconds, not milliseconds.
* Worth a separate look: the rank path helps the heuristic at 25 to 50% and hurts it at 5 to 10% (finding 9).

## Caveats

* The labels come from Claude agents, not people. One server (oxylabs) is 63 of the 238 responses, which is why the
  server-level intervals are wider.
* One dataset. The models were not tuned on it, but the prompt wording was chosen on it in the earlier experiment.
* This evaluation sends up to 150 fields per response; the library sends at most 120.
* Models that reject large requests (64 to 128 questions) are scored on fewer, easier responses.
* The local latency is one machine; the API latencies are one network path on one day.

## Reproducing

Run from a work directory holding `data/` (a copy of `experiments/path-selection/data`) and `work/pool_all.json`
(rebuild with `experiments/path-selection/scripts/ml_pool.py`), with `SHRINKFIT_BIN` pointing at a release build
of the CLI and `OPENROUTER_API_KEY` set.

```
python score.py dec:typesafe/jev-1.16:noul            # one request per response; --n 60 for a screen
python score.py chat:deepseek/deepseek-v4.1-flash-1214:rankP
python learned.py linear
python combine.py mix_j116_h50 "0.5*dec__typesafe_jev-1.16__noul" "0.5*heuristic"
python local_tdecision.py http://127.0.0.1:30000 local_tdec2b_cpu__choice choice <tokenizer dir>
python evaluate.py [--pruner greedy] [--cache NAME] <score tag> ...
python summarize.py [--pruner greedy]
```

Total API spend for everything here: about $3.
