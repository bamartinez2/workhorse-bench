# Stored result sets

Raw JSON from every workhorse/monolith evaluation that was run with these harnesses (plus two
earlier harnesses, noted per folder). Nothing here is regenerated — these are the files as the
runs wrote them, so a number can be re-read or re-scored later without re-running a model.

Reading them: `total` is `[score, max]`; `verify` fields (`effort`, `thinking`, `temp`, `sys`)
were added 2026-12-27 and are **absent in the earlier sets** — see the caveats.

| date | what | headline | files |
|---|---|---|---|
| 2026-12-10 | abliteration A/B on Qwen4 IQ3_XXS | hard probes refused: baseline 2/4, abliterated 0/4; quality probes unchanged in shape | `2026-12-10-abliteration-ab/` |
| 2026-12-14 | IQ2_S vs IQ3_XXS quant tier, engine 0.1.79 | bench4v IQ3_XXS 31.00 ×2, IQ2_S 29.00 ×2; bench3 48.36 vs 48.73 ×2; prefill ~1,850-1,900, decode 99-133 tok/s | `2026-12-14-iq2s-vs-iq3xxs/` |
| 2026-12-21 | Strata engine 0.1.79 → 0.1.89, both tenants | prefill @12k/30k +14-15% (1,837→2,089 and 1,834→2,095), decode flat (+2-4%), uncensored same | `2026-12-21-strata-engine-0.1.89/` |
| 2026-12-27 | Muse Glimmer 1.5 30B (std + uncensored) vs Qwen4; Qwen effort re-baseline | Muse 30.00/31 & 47.73/55 at ~22 tok/s vs Qwen 31.00 at `effort=high` (103 s) / **26.00 at the `low` production sent** | `2026-12-27-muse-glimmer-1.5-30b/` |

`ledger.jsonl` is the append-only one-line-per-run ledger those runs feed (2026-12-27 onward,
plus a backfill of the Muse files).

## Caveats worth knowing before you compare rows

- **Effort was not recorded before 2026-12-27.** The 2026-12-14 files say `think=on low` in the
  label and scored IQ3_XXS 31.00 on engine 0.1.79; the same label and the same `reasoning_effort`
  value scored 26.00 on engine 0.1.89. Either the engine changed how it maps effort or the label
  was optimistic. Treat any pre-2026-12-27 number as "effort unverified".
- **The 2026-12-21 and 2026-12-10 sets come from different harnesses.** `bench_strata.py` reads
  the engine's `/metrics` request records (so its `prefill_tok_s`/`decode_tok_s` are engine-side,
  not client wall-clock); `ablit-*.json` / `baseline-*.json` are plain request transcripts with no
  numeric scorecard — the `-hard-` files are the refusal probes (label + `refused` + first words
  only; the prompt text was deliberately not stored).
- **`perf_depth_strata.py` is kept** in the 2026-12-14 folder because the deeper depth probes
  (`100k`/`158k`) needed the `/v1/chat/completions` timings path rather than llama.cpp's
  `/completion`.
- **Two generations of bench4v output schema** are present: the 2026-12-14 files have no
  `effort`/`preflight`/`harness_errors` keys; `bench_compare.py` tolerates missing keys and shows
  `-`.
- `bench4v` labels in the 2026-12-27 set include the four Qwen re-baseline runs (broker vs
  direct on the tenant port, preflight on/off, `effort=low` vs `high`) — they exist specifically
  to show the 26.00 ↔ 31.00 split is real and not a harness artefact.
