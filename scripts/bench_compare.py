#!/usr/bin/env python3
"""Markdown comparison table from bench result JSONs (bench3 + bench4v, any mix).

Usage: bench_compare.py out1.json out2.json [...]
Rows sort by score; harness errors are shown in their own column so a failed request can never be
mistaken for a model miss (see bench_common.fail_summary).
"""
import json, sys


def row(path):
    d = json.load(open(path))
    t = d.get("total", [0, 0])
    th = d.get("thinking")
    if th is True or th == "on":
        th = "on"
    elif th is False or th == "off":
        th = "off"
    return {
        "label": d.get("label") or path,
        "score": "%s/%s" % (t[0], t[1]),
        "pct": round(100.0 * t[0] / t[1], 1) if t[1] else 0,
        "effort": d.get("effort", "-"),
        "think": th if th is not None else "-",
        "decode_tps": d.get("decode_mean", "-"),
        "prefill_tps": d.get("prefill_mean", "-"),
        "wall_s": d.get("wall", d.get("wall_total", "-")),
        "out_tok": d.get("npred", d.get("tokens_out", "-")),
        "err": ",".join(str(x) for x in d.get("harness_errors", [])) or "-",
    }


cols = ["label", "score", "pct", "effort", "think", "decode_tps", "prefill_tps", "wall_s",
        "out_tok", "err"]
rows = sorted((row(p) for p in sys.argv[1:]), key=lambda r: -r["pct"])
print("| " + " | ".join(cols) + " |")
print("|" + "|".join(["---"] * len(cols)) + "|")
for r in rows:
    print("| " + " | ".join(str(r[c]) for c in cols) + " |")
if any(r["err"] != "-" for r in rows):
    print("\n! one or more rows carry harness errors — re-run those cases before comparing.")
