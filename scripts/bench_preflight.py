#!/usr/bin/env python3
"""Which reasoning-effort values does this server's chat template accept?

Run this BEFORE a bench suite. A template can whitelist a fixed set and raise on anything else
(Muse Glimmer 1.5 accepts low|medium|high|xhigh and has no "off"; Qwen-family wants off/low/high).
The failure mode is an HTTP 500 from jinja that a naive harness records as a 0-point suite.

Usage: bench_preflight.py <endpoint_base> <model_alias> [--thinking on|off]
Exit: 0 if at least one value is accepted, 2 if none are (run with --raw to see the server error).
"""
import json, sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common as bc

args = [a for a in sys.argv[1:] if not a.startswith("--")]
EP, MODEL = args[0], args[1]
THINK = "on"
for a in sys.argv[1:]:
    if a.startswith("--thinking="):
        THINK = a.split("=", 1)[1]
    elif a == "--thinking" and sys.argv.index(a) + 1 < len(sys.argv):
        THINK = sys.argv[sys.argv.index(a) + 1]

print("endpoint %s  model %s  thinking=%s" % (EP, MODEL, THINK))
print("server   ", json.dumps(bc.server_meta(EP, MODEL)))

tried, ok = [], []
for eff in bc.EFFORT_LADDER:
    kw = {"enable_thinking": THINK == "on", "reasoning_effort": eff}
    try:
        d = bc.probe(EP, MODEL, kw)
        ok.append(eff)
        tried.append({"effort": eff, "accepted": True, "content": d["content"][:40],
                      "ctok": d["completion_tokens"], "rtok": d["reasoning_tokens"],
                      "empty": d["empty_content"]})
        print("  %-8s ACCEPTED  content=%-30r comple=%s reasoning=%s%s"
              % (eff, d["content"][:30], d["completion_tokens"], d["reasoning_tokens"],
                 "  <-- EMPTY CONTENT, raise BENCH_MAXTOK" if d["empty_content"] else ""))
    except bc.BenchError as e:
        tried.append({"effort": eff, "accepted": False, "error": str(e)[:160]})
        print("  %-8s rejected  %s" % (eff, str(e).split("\n")[0][:110]))

# Also try the no-kwargs shape: some templates reason by default and need the body override anyway.
try:
    d = bc.probe(EP, MODEL, None)
    print("  %-8s ACCEPTED  content=%r (template default, no chat_template_kwargs)"
          % ("<default>", d["content"][:30]))
except bc.BenchError as e:
    print("  %-8s rejected  %s" % ("<default>", str(e).split("\n")[0][:110]))

print()
if not ok:
    print("NO ACCEPTED EFFORT — the suite would score 0. Inspect the template before benching.")
    print(json.dumps(tried, indent=1))
    sys.exit(2)
cheapest = ok[0]
print("export BENCH_EFFORT=%s   # cheapest accepted: %s%s"
      % (cheapest, ", ".join(ok), "  (set BENCH_MAXTOK=4 — reasoning is on)" if THINK == "on" else ""))
print(json.dumps(tried, indent=1))
