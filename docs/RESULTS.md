# Worked example — Muse Glimmer 1.5 30B vs Qwen4-35B-A3B (2026-12-27)

A real swap decision, recorded so the numbers can be re-read later. Rig: one RTX 3060 12 GB,
llama.cpp (build 13559, `server-cuda12`) for the candidate, a MoE-fitted engine for the
incumbent, 64K context, `q8_0` KV cache, temperature 0, same 31-pt SOUL prompt.

## The candidates

Muse Glimmer 1.5 30B (`muse-glimmer` arch) is a **dense 27.85B** — 52 layers (13 full attention
+ 39 sliding-window-2048), 2 KV heads, 1M context, multimodal projector, custom
`<atem:function_calls>` tool-call format, and **no reasoning-off mode** (the template accepts
`low|medium|high|xhigh`; `low` = 8 reasoning tokens).

On a 12 GB card only the 2-bit class fits: `GSQ-RCO IQ2_XXS_S` at 7.95 GB (standard and
uncensored builds), a merged Hermes-agent LoRA variant at 9.21 GB, an abliterated build at
10.74 GB. The first 4-bit quant is 16.94 GB — a different card.

## Results

| model | bench4v /31 | bench3 /55 | prefill @9k / @25k | decode | 31-pt wall |
|---|---|---|---|---|---|
| Qwen4-35B-A3B IQ3_XXS, effort=high | **31.00** | 48.36 | 2,179 / 2,096 | ~112 tok/s | 103 s |
| Qwen4-35B-A3B IQ3_XXS, effort=low | 26.00 (×3) | 48.36 | same | ~112 tok/s | 72 s |
| Muse Glimmer std IQ2_XXS_S, effort=low | 30.00, 30.00 | 47.73 | 634 / 606 | 22.1 tok/s | 335 s |
| Muse Glimmer uncensored IQ2_XXS_S, effort=low | 30.00, 28.00 | 46.73* | ~620 | 21.0 tok/s | 361–383 s |

\* a one-off HTTP 500 on one case; corrected score 47.73.

## What the numbers said

- **Quality is a tie** at matched effort (Muse 30.00 vs Qwen 26.00 at `low`; Qwen wins outright
  at `high`: 31.00). Muse trades one category for another: better on *procedure* (2.73 vs 1.36
  of 6), worse on *tool discipline* (7/9 vs 9/9 — banned-tool substitution, malformed arguments,
  an invented CLI).
- **Speed is a rout.** 22 tok/s decode vs ~112, 606 prefill vs ~2,100, 335 s vs 77 s for the
  same suite. On a prefill-bound box a 25k-token delegation pays ~41 s before the first token.
- **The reason is arithmetic, not capability.** 27.85B active at 2 bpw on a 360 GB/s card is
  bandwidth-bound; a 3B-active MoE at 3.25 bpw with speculative decoding is not.
- **The uncensored edit costs nothing measurable.** Same profile as the standard build.

## The harness lesson that outranked the verdict

The incumbent's stored baseline was `31.00`. Re-running it produced **26.00** three times in a
row, deterministically, on two different ports and with the startup probe disabled. The stored
number had been recorded at `reasoning_effort: high`; the profile actually sends `low`.

So the first conclusion — "Muse at 30 loses to the incumbent at 31" — was right by accident:
the incumbent only reaches 31 when asked, and the harness had never recorded which effort the
baseline was measured at. Fix: `bench_preflight.py`, an `effort` column in the result JSON and
`bench_compare.py` output, and the rule that a baseline without its effort is not a baseline.

## Verdict

Keep the MoE. A 30B dense at 2-bit buys nothing in the workhorse slot and costs 4–5× the
latency. It would be worth re-testing at `Q4_K_M` on a 17 GB+ card, where the comparison
stops being a bandwidth contest.
