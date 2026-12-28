#!/usr/bin/env python3
"""Decode-at-depth probe: long filler prompt + forced text continuation.

perf.py's summarise instruction can return EOS after one token on some chat
templates when hit through the raw /completion endpoint (no template applied).
This variant ends the prompt mid-sentence so the model must continue, which
gives a real predicted_per_second at depth. ignore_eos keeps the sample length
constant so decode numbers are comparable across depths.

Usage: perf_depth.py <endpoint_base> <model> <target_tokens> [n_predict]
"""
import json, sys, time, urllib.request

EP, MODEL = sys.argv[1], sys.argv[2]
TARGET = int(sys.argv[3])
NPRED = int(sys.argv[4]) if len(sys.argv) > 4 else 160

UNITS = [
    "The homelab node inventory is reconciled from the Proxmox cluster API every fifteen minutes and any drift between the recorded guest list and the live guest list is written to the reconciliation log.",
    "Zabbix templates are applied per host group and a template change is staged in a maintenance window before rollout so alert noise does not page the on-call engineer.",
    "The reverse proxy terminates TLS for every published service and routes by hostname to the backend container port declared in the stack definition for that environment.",
    "Backups run nightly and the verification job restores one randomly chosen guest into an isolated bridge to prove the archive is readable before the retention window closes.",
]

lines, i = [], 0
while len("\n".join(lines)) // 4 < TARGET:
    lines.append("[%05d] %s" % (i, UNITS[i % len(UNITS)]))
    i += 1
prompt = "\n".join(lines) + "\n\nOperational note continued: the next thing the night shift should check is"

body = {"model": MODEL, "prompt": prompt, "n_predict": NPRED,
        "temperature": 0, "cache_prompt": False, "seed": 42, "ignore_eos": True}
req = urllib.request.Request(EP.rstrip("/") + "/completion",
                             data=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json"})
t0 = time.monotonic()
with urllib.request.urlopen(req, timeout=3600) as r:
    d = json.loads(r.read())
wall = time.monotonic() - t0
t = d.get("timings", {})
out = {
    "target_tokens": TARGET,
    "prompt_n": t.get("prompt_n"),
    "prefill_tok_s": round(t.get("prompt_per_second") or 0, 1),
    "predicted_n": t.get("predicted_n"),
    "decode_tok_s": round(t.get("predicted_per_second") or 0, 1),
    "ttft_s": round((t.get("prompt_ms") or 0) / 1000, 2),
    "wall_s": round(wall, 2),
}
for k in ("draft_n", "draft_n_accepted"):
    if k in t:
        out[k] = t[k]
print(json.dumps(out))
