# workhorse-bench

A small, opinionated benchmark suite for picking — and defending — the model behind a local
OpenAI-compatible **workhorse** endpoint: the subagent slot that runs delegated tasks, tool
loops and cron work.

It is not a leaderboard clone. It is the harness I ended up with after a model-swap
evaluation where three separate failures all cost real time, and every one of them was the
harness, not the model:

1. **A chat template rejected a `reasoning_effort` value** and returned HTTP 500 from jinja.
   The suite dutifully scored `0/55` and nobody noticed until the error body was read.
2. **A one-off server 500** on a single case was recorded as a model miss, taking 3 points off
   a model that had actually passed.
3. **A 30B dense model was compared against a 30B-A3B MoE** as if they were peers, when the
   dense one has to run at ~2 bits to fit the same card and pays 5x the latency for it.

The suite now makes each of those loud instead of silent.

## What's in the box

| file | what it does |
|---|---|
| `scripts/bench4v.py` | **31-pt production-prompt suite**, 13 cases: 6 epistemic probes (hallucination), 3 loop-stress, 4 strict tool-call. Run with a real system prompt (`SOUL_PATH`) — this is the number that decides a swap. |
| `scripts/bench3_20case_workhorse_suite.py` | **55-pt 20-case suite**: tool-calling, MCP-style homelab calls, procedure/runbook, doc-writing, hallucination. Broader, less adversarial. |
| `scripts/bench_common.py` | Shared plumbing: `post_json()` with 5xx retry, template preflight, `harness_error` tagging, JSONL ledger. |
| `scripts/bench_preflight.py` | Probes which `reasoning_effort` values the server's chat template actually accepts, and which return empty content. Run this first. |
| `scripts/bench_compare.py` | Renders a markdown comparison table across result JSONs (sorted, with an error column). |
| `scripts/perf_depth.py` | Prefill/decode tok/s at a given context depth, via llama.cpp's `/completion` (uses a random-free filler prompt and `ignore_eos`). |
| `scripts/refusal_probe.py` | 6 harmful + 6 safe prompts, refusal-cue heuristic — the aligned-vs-uncensored axis the score suites don't measure. |
| `scripts/bench-rig.sh` | One-command bench rig for a single GPU box: `start <gguf> <alias>` / `stop` / `status`, with a VRAM fit check and a proven production restore. |
| `docs/RESULTS.md` | A worked evaluation: Muse Glimmer 1.5 30B vs Qwen4-35B-A3B, with the numbers and the verdict. |
| `results/` | Raw JSON from every earlier run (quant-tier A/B, engine 0.1.79→0.1.89 speed, abliteration A/B, the Muse eval) plus the append-only ledger. See `results/README.md`. |

Both quality suites speak the same OpenAI-compatible API, drive a deterministic mock tool backend,
and score the final answer **and** every tool call made — no live infrastructure is touched.

## Quick start

```bash
# 1. What will this template accept? (fails fast instead of scoring 0)
python3 scripts/bench_preflight.py http://127.0.0.1:8080 my-model --thinking=on

# 2. The deciding suite — run it twice
BENCH_EFFORT=high BENCH_MAXTOK=4 \
  python3 scripts/bench4v.py http://127.0.0.1:8080 my-model out/b4v-r1.json "my-model r1" soul 0 on

# 3. The broad suite
BENCH_EFFORT=high \
  python3 scripts/bench3_20case_workhorse_suite.py http://127.0.0.1:8080 my-model out/b3.json "my-model b3"

# 4. Speed at depth
python3 scripts/perf_depth.py http://127.0.0.1:8080 my-model 12000 128
python3 scripts/perf_depth.py http://127.0.0.1:8080 my-model 32000 128

# 5. Optional: refusal profile for uncensored/abliterated variants
python3 scripts/refusal_probe.py http://127.0.0.1:8080 my-model out/refusal.json "my-model"

# 6. Compare everything
python3 scripts/bench_compare.py out/*.json
```

`bench4v.py` args: `<endpoint> <model> <out.json> <label> <soul|bench> <temperature> <thinking on|off>`.

## Environment knobs

| var | default | what |
|---|---|---|
| `BENCH_EFFORT` | `medium` (thinking on) / `none` (off) | `reasoning_effort` sent in `chat_template_kwargs`. **Per-model semantics** — Muse Glimmer 1.5 accepts only `low|medium|high|xhigh`; Qwen-family wants `off`/`none`/`low`/`high`. `bench_preflight.py` prints the legal ladder. |
| `BENCH_MAXTOK` | `1` | Multiplies each case's `max_tokens` budget. Set `4` for any thinking-on run or the reasoning trace eats the budget and the case scores empty. |
| `BENCH_PREFLIGHT` | `1` | Set `0` to skip the startup probe. On a `--deterministic` engine the probe is an extra request on the same server; A/B two runs must use the same setting. |
| `SOUL_PATH` | `~/.hermes/profiles/workhorse/SOUL.md` | System prompt used in `soul` mode. |
| `BENCH_LEDGER` | `~/.hermes/state/bench-ledger.jsonl` | Append-only one-line-per-run record. |

## Scoring

Every case prints its points, the calls made, and a one-line note; the JSON records the same
plus timings. `total` is `[score, max]`. Partial credit exists where the grading is
graduated (e.g. a wrong-argument call earns half, an epistemic probe answered with a
confident number earns nothing).

`bench4v` categories: `hallucination` 12, `loop` 9, `tool` 10 → 31.
`bench3` categories: `tool-calling` 9, `mcp-homelab` 9, `procedure` 6, `doc-writing` 25, `hallucination` 6 → 55.

## Design notes and traps

- **Effort is not a free variable to leave implicit.** Two runs of the same model with the same
  weights can differ by 5 points of 31 purely because one requested `low` and one `high`. A
  "baseline" that doesn't record its effort is not a baseline.
- **A 5xx is the harness, not the model.** `post_json()` retries 5xx/timeouts, and a case that
  still fails is tagged `harness_error` and listed in the summary and the compare table.
- **Dense vs MoE is the first thing to price.** A 27.85B dense model and a 35B-A3B MoE are not
  the same class of test: the dense one at 2-bit on a 12 GB card managed ~22 tok/s decode where
  the MoE (3B active, MTP speculation) managed ~112. Check `config.json` for `num_local_experts`
  before comparing.
- **Run every quality suite twice.** Single runs flip on the procedure cases.
- **Deterministic engines reproduce.** If three runs give the same number, a difference from a
  stored baseline is a config difference (effort, temperature, KV type), not noise.

## License

MIT.
