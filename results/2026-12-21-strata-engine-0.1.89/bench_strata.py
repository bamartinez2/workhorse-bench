#!/usr/bin/env python3
"""Bench a Strata OpenAI server: prefill + decode at several prompt sizes.
Usage: bench_strata.py BASE_URL OUT_JSON [tag]
"""
import json, sys, time, urllib.request

BASE = sys.argv[1].rstrip('/')
OUT = sys.argv[2]
TAG = sys.argv[3] if len(sys.argv) > 3 else 'run'

WORDS = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike "
         "november oscar papa quebec romeo sierra tango uniform victor whiskey xray yankee zulu").split()

def filler(target_tokens, seed):
    # ~4.2 chars per token in Qwen tokenizer for simple prose; build a numbered log-ish text
    lines = []
    nlines = max(1, int(target_tokens / 20))
    i = seed
    for _ in range(nlines):
        i += 1
        w = WORDS[i % len(WORDS)]
        lines.append(f"Row {i} {w} {WORDS[(i*7) % len(WORDS)]} {WORDS[(i*13) % len(WORDS)]} token "
                     f"{w}-{i}-{(i*3)%97} status ok latency {i%53}ms host chronos-{i%9}")
    return "\n".join(lines)

def post(url, body, timeout=600):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    t0 = time.time()
    r = json.load(urllib.request.urlopen(req, timeout=timeout))
    return r, time.time() - t0

def metrics():
    return json.load(urllib.request.urlopen(BASE + '/metrics', timeout=10))

WORDY_Q = "\n\nWrite a detailed 200-word explanation of how MoE expert caching works on a 12GB GPU. Use plain prose, no lists."
SHORT_Q = "\n\nReply with the single word OK and nothing else."
CASES = [
    ("decode_150", 150, 300, WORDY_Q),
    ("decode_2k", 2000, 300, WORDY_Q),
    ("prefill_12k", 12000, 8, SHORT_Q),
    ("prefill_30k", 30000, 8, SHORT_Q),
]

results = {"tag": TAG, "base": BASE, "when": time.strftime('%Y-%m-%dT%H:%M:%S'), "cases": []}
try:
    m0 = metrics()
    results["engine_version"] = m0.get("engine", {}).get("version") or m0.get("engine", {}).get("engine")
    results["engine_meta"] = {k: m0.get("engine", {}).get(k) for k in
                              ("model", "kv", "spec", "drafting", "mtp_max", "lookup", "pool_workers",
                               "expert_slots", "experts", "expert_cache_mib", "prefill_cap", "arena_mib", "vram_free_mib")}
except Exception as e:
    results["metrics_error"] = str(e)

seen_ids = set()
try:
    for mid in (metrics().get("requests") or []):
        seen_ids.add(mid.get("id"))
except Exception:
    pass

for name, ptok, maxout, q in CASES:
    prompt = filler(ptok, seed=sum(ord(c) for c in name) + 101) + q
    t0 = time.time()
    r, wall = post(BASE + "/v1/chat/completions", {
        "model": "auto",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": maxout, "temperature": 0.0, "stream": False,
    })
    rec = None
    mm = metrics()
    for x in (mm.get("requests") or []):
        if x.get("id") not in seen_ids:
            rec = x
            break
    if rec:
        seen_ids.add(rec["id"])
    entry = {"case": name, "target_prompt_tokens": ptok, "wall_s": round(wall, 2),
             "usage": r.get("usage"), "finish": r.get("choices", [{}])[0].get("finish_reason")}
    if rec:
        entry.update({
            "prompt_tokens": rec.get("prompt_tokens"),
            "prompt_read": rec.get("prompt_read"),
            "reused": rec.get("reused"),
            "prompt_ms": rec.get("prompt_ms"),
            "prefill_tok_s": round((rec.get("prompt_read") or 0) / (rec.get("prompt_ms") or 1) * 1000, 1),
            "output_tokens": rec.get("output_tokens"),
            "decode_ms": rec.get("decode_ms"),
            "decode_tok_s": rec.get("decode_tok_s"),
            "drafts_offered": rec.get("drafts_offered"),
            "drafts_accepted": rec.get("drafts_accepted"),
            "pcie_share": rec.get("pcie_share"),
            "ram_blobs": rec.get("ram_blobs"),
            "first_engine_token_s": rec.get("first_engine_token_s"),
        })
    results["cases"].append(entry)
    print(name, json.dumps(entry), flush=True)

json.dump(results, open(OUT, 'w'), indent=1)
print('wrote', OUT)
