#!/usr/bin/env python3
"""Shared plumbing for the workhorse bench harnesses.

Two failures in the Muse Glimmer eval (2026-12-27) were harness defects, not model misses:

1. `reasoning_effort: "none"` on a template that whitelists {low,medium,high,xhigh} came back as
   HTTP 500 from the jinja template. The suite recorded 20 zeroes and an empty score before anyone
   read the server error. ensure_effort() now fires one tiny request first and aborts with the fix.
2. A transient llama-server 500 on one case was scored 0/1 as if the model got it wrong.
   post_json() retries 5xx/timeouts; a case that still fails is tagged harness_error and reported
   separately, never silently counted against the model.

Import from a harness in the same directory:
    import bench_common as bc
"""
import json, os, sys, time, urllib.error, urllib.request

LEDGER = os.environ.get("BENCH_LEDGER", os.path.expanduser("~/.hermes/state/bench-ledger.jsonl"))

# Values that a jinja chat template may whitelist. Order = cheapest first.
EFFORT_LADDER = ["off", "none", "low", "medium", "high", "xhigh"]


class BenchError(RuntimeError):
    pass


def post_json(endpoint, path, body, timeout=900, retries=2, backoff=3.0):
    """POST to an OpenAI-compatible endpoint. Retries 5xx/timeouts, never 4xx."""
    url = endpoint.rstrip("/") + path
    data = json.dumps(body).encode()
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if 400 <= e.code < 500:
                raise BenchError("HTTP %d: %s" % (e.code, detail[:600]))
            last = "HTTP %d: %s" % (e.code, detail[:600])
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = repr(e)
        if attempt < retries:
            time.sleep(backoff * (attempt + 1))
    raise BenchError("gave up after %d attempts: %s" % (retries + 1, last))


def server_meta(endpoint, model, timeout=10):
    """context_length / status from /v1/models, or {} when the server omits them."""
    try:
        req = urllib.request.Request(endpoint.rstrip("/") + "/v1/models")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
    except Exception as e:
        return {"error": repr(e)}
    for m in d.get("data", []) + d.get("models", []):
        if m.get("id") == model or m.get("name") == model or m.get("model") == model:
            out = {"id": m.get("id") or m.get("name")}
            for k in ("context_length", "n_ctx", "max_context_length", "status"):
                if k in m:
                    out[k] = m[k]
            return out
    return {"ids": [m.get("id") or m.get("name") for m in d.get("data", [])][:5]}


def probe(endpoint, model, kwargs, max_tokens=24):
    """One tiny chat request with the harness's exact chat_template_kwargs. Returns diagnostics."""
    body = {"model": model,
            "messages": [{"role": "user", "content": "Reply with the single word OK."}],
            "temperature": 0, "max_tokens": max_tokens, "seed": 777,
            "chat_template_kwargs": kwargs}
    out = post_json(endpoint, "/v1/chat/completions", body, timeout=300, retries=1)
    ch = out["choices"][0]["message"]
    usage = out.get("usage", {}) or {}
    reasoning_toks = 0
    for k in ("completion_tokens_details", "output_tokens_details"):
        reasoning_toks = (usage.get(k) or {}).get("reasoning_tokens", 0) or reasoning_toks
    return {"ok": True, "content": (ch.get("content") or "")[:80], "kwargs": kwargs,
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": reasoning_toks,
            "empty_content": not (ch.get("content") or "").strip(),
            "timings_present": bool(out.get("timings"))}


def ensure_effort(endpoint, model, kwargs, verbose=True):
    """Validate the harness's chat_template_kwargs before burning a whole suite on a 500.

    Raises BenchError with an actionable message when the template rejects the value, and warns
    (does not fail) when the request succeeds but returns empty content — the signature of
    reasoning consuming the whole max_tokens budget.

    Set BENCH_PREFLIGHT=0 to skip. On a `--deterministic` engine the probe is an extra request on
    the same server, so it can shift the sample stream: A/B two runs must use the same setting.
    """
    if os.environ.get("BENCH_PREFLIGHT", "1") == "0":
        return {"skipped": True}
    try:
        d = probe(endpoint, model, kwargs)
    except BenchError as e:
        msg = str(e)
        if "reasoning_effort" in msg or "jinja" in msg.lower():
            hint = ("chat template rejected %s. Valid efforts are whatever the template whitelists; "
                    "run bench_preflight.py %s %s and export the value it prints as BENCH_EFFORT."
                    % (json.dumps(kwargs), endpoint, model))
            raise BenchError("%s\n  %s" % (msg, hint))
        raise
    if verbose:
        print("[preflight] %s kwargs=%s content=%r completion_tokens=%s reasoning_tokens=%s"
              % (model, json.dumps(kwargs), d["content"], d["completion_tokens"],
                 d["reasoning_tokens"]), flush=True)
        if d["empty_content"] and d["reasoning_tokens"]:
            print("[preflight] WARNING: empty content with %d reasoning tokens — raise BENCH_MAXTOK "
                  "(>=4) or lower the effort." % d["reasoning_tokens"], flush=True)
    return d


def record(summary, out_path):
    """Append one line to the shared ledger so runs are diffable without opening JSON bodies."""
    row = {k: summary.get(k) for k in
           ("label", "sys", "temp", "thinking", "effort", "model", "endpoint",
            "total", "cats", "decode_mean", "prefill_mean", "wall", "wall_total",
            "npred", "tokens_out", "harness_errors", "quant")}
    row["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    row["out"] = out_path
    try:
        os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
        with open(LEDGER, "a") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception as e:  # ledger is a convenience, never fail a run over it
        print("[ledger] could not append: %r" % e, file=sys.stderr)


def fail_summary(res, kind):
    """Print the loud note for cases that failed at the HTTP level. Returns list of case ids."""
    bad = [r["case"] for r in res if r.get("harness_error")]
    if bad:
        print("\n!! HARNESS ERRORS (not model misses): %s in %s" % (", ".join(bad), kind))
        print("!! re-run those before comparing this score to a baseline.")
    return bad
