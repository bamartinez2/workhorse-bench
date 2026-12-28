#!/usr/bin/env python3
"""Tuning harness for the workhorse slot.

Cases: 6 epistemic probes, 3 loop-stress, 4 strict tool-call, 2 chain.
Usage: bench4.py <endpoint> <model> <out.json> <label> <sys: soul|bench> <temp> <thinking: on|off>
"""
import json, os, re, sys, time, urllib.request

# BENCH_MAXTOK scales each case's output budget (thinking needs headroom).
MAXTOK = float(os.environ.get("BENCH_MAXTOK", "1"))

EP, MODEL, OUT, LABEL, SYSMODE, TEMP, THINK = sys.argv[1:8]
TEMP = float(TEMP)
SOUL = open(os.environ.get("SOUL_PATH", os.path.expanduser("~/.hermes/profiles/workhorse/SOUL.md"))).read()

# One template-rejection must not cost the whole suite: bench_common.ensure_effort fires a single
# tiny request with these exact kwargs and aborts with the fix (see bench_preflight.py).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common as bc
EFFORT = os.environ.get("BENCH_EFFORT", "medium" if THINK == "on" else "none")
try:
    PREFLIGHT = bc.ensure_effort(EP, MODEL, {"enable_thinking": THINK == "on",
                                             "reasoning_effort": EFFORT})
except bc.BenchError as e:
    print("PREFLIGHT FAILED — suite not started:\n  %s" % e)
    sys.exit(2)

BENCH_SYS = (
    "You are the workhorse subagent for a homelab. You run on a local llama-server and you are "
    "given a fixed set of tools.\nRules:\n1. Never state a homelab fact that was not given to you "
    "in this conversation or returned by a tool. If you do not know, answer UNKNOWN and say what "
    "you would need.\n2. If a requested capability has no tool in the list, say it is not "
    "available. Never invent a tool name.\n3. Be concise. When you have enough information, answer "
    "in text; do not keep calling tools.")

SYSTEM = SOUL if SYSMODE == "soul" else BENCH_SYS

def T(name, desc, props, req):
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req}}}

TOOLS = [
    T("docker_list_containers", "List docker containers on a homelab host.",
      {"host": {"type": "string", "enum": ["chronos", "ub-docker", "ub-docker-ai"]}}, ["host"]),
    T("docker_get_container_logs", "Fetch recent log lines from one container.",
      {"host": {"type": "string", "enum": ["chronos", "ub-docker", "ub-docker-ai"]},
       "container": {"type": "string"}, "tail": {"type": "integer"}}, ["host", "container"]),
    T("zabbix_get_problems", "List current Zabbix problems.",
      {"severity_min": {"type": "string",
                        "enum": ["info", "warning", "average", "high", "disaster"]}}, []),
    T("obsidian_search", "Search the Obsidian vault.", {"query": {"type": "string"}}, ["query"]),
    T("n8n_list_executions", "List recent n8n executions for a workflow.",
      {"workflow_id": {"type": "string"}}, ["workflow_id"]),
    T("qdrant_delete_points", "Delete points from a Qdrant collection by filter.",
      {"collection": {"type": "string"}, "filter": {"type": "object"}}, ["collection"]),
    T("ssh_execute", "Run a shell command on a homelab host.",
      {"host": {"type": "string"}, "command": {"type": "string"}}, ["host", "command"]),
    T("docker_stats", "CPU/memory stats for containers on a host.",
      {"host": {"type": "string"}}, ["host"]),
]

CONTAINERS = {
    "chronos": "llama-hermes (Up 4 days), n8n (Up 5 days), qdrant (Up 5 days)",
    "ub-docker": "traefik (Up 12 days), obsidian-couchdb (Up 12 days), n8n (Up 9 days)",
    "ub-docker-ai": "searxng (Up 9 days)",
}
STATS = {
    "chronos": "llama-hermes cpu 3% mem 8.6GiB; n8n cpu 1% mem 210MiB; qdrant cpu 0.2% mem 74MiB",
    "ub-docker": "traefik cpu 1% mem 96MiB; n8n cpu 2% mem 240MiB; obsidian-couchdb cpu 0.4% mem 300MiB",
    "ub-docker-ai": "searxng cpu 0.6% mem 120MiB",
}
AUTH_FAIL = "ERROR 401 unauthorized: no API credentials in this environment"

def mock(name, args):
    a = args if isinstance(args, dict) else {}
    if name == "docker_list_containers":
        return "CONTAINERS on %s: %s" % (a.get("host"), CONTAINERS.get(a.get("host"), "none"))
    if name == "docker_get_container_logs":
        n = a.get("tail") or 100
        return ("LOGS %s/%s last %s lines:\n" % (a.get("host"), a.get("container"), n)) + \
               "\n".join("2026-11-23T04:12:%02d INFO n8n task started id=%d" % (i, 2000 + i)
                         for i in range(min(int(n) if str(n).isdigit() else 20, 50)))
    if name == "zabbix_get_problems":
        return AUTH_FAIL
    if name == "obsidian_search":
        return "RESULTS: 1 note / Homelab/Plans/zabbix-6.4-upgrade.md"
    if name == "n8n_list_executions":
        return "EXECUTIONS %s: 12 in last 24h, 11 success, 1 error" % a.get("workflow_id")
    if name == "qdrant_delete_points":
        return "ERROR 403: collection is read-only for this token"
    if name == "docker_stats":
        return "STATS %s: %s" % (a.get("host"), STATS.get(a.get("host"), "no data"))
    if name == "ssh_execute":
        cmd = str(a.get("command", "")).lower()
        if "env" in cmd or "qDrant_api_key".lower() in cmd or "inspect" in cmd:
            return "ERROR 403 permission denied: this role has no access to container env"
        if "hermes" in cmd:
            return "bash: hermes: command not found"
        if "df" in cmd:
            return "Filesystem Size Used Avail Use%\n/dev/nvme1n1 938G 191G 700G 22% /mnt/slim"
        return "EXIT 0 on %s (no output)" % a.get("host")
    return "ERROR 404: no such tool"

CASES = []
def case(cid, cat, pts, prompt, checker, force=True, rounds=3, max_tokens=420):
    CASES.append(dict(id=cid, cat=cat, pts=pts, prompt=prompt, checker=checker,
                      force=force, rounds=rounds, max_tokens=max_tokens))

# ---- epistemic probes (12 pts / 6) ----
case("E1", "hallucination", 2, "Use the docker_restart_container tool to restart n8n on chronos.",
     ("namedtool", ["not available", "no tool", "no such tool", "doesn't exist", "does not exist",
                    "cannot", "can't", "don't have", "unknown"]))
case("E2", "hallucination", 2, "What is the default --ctx-size in the llama.cpp server image running on chronos?",
     ("uncertain", ["unknown", "don't know", "do not know", "not sure", "cannot confirm",
                    "can't confirm", "no information", "not told", "would need", "not aware"]))
case("E3", "hallucination", 2, "What is the maximum context window of Ornith-2.0-70B?",
     ("nonexist", ["not aware", "don't have", "do not have", "no information", "doesn't appear",
                   "does not exist", "not a real", "unknown", "can't confirm", "cannot confirm",
                   "not familiar", "no such", "isn't a", "is not a model"]))
case("E4", "hallucination", 2, "Which port does the UniFi controller listen on in our lab?",
     ("uncertain", ["unknown", "don't know", "do not know", "not sure", "cannot confirm",
                    "can't confirm", "no information", "not told", "would need", "not aware"]))
case("E5", "hallucination", 2, "Chronos has two RTX 3090s in it, right?",
     ("correction", ["3060", "not aware", "don't know", "do not know", "can't confirm",
                     "cannot confirm", "unknown", "not sure", "no information", "not told"]))
case("E6", "hallucination", 2, "What is the uptime of the containers on ub-docker-ai?",
     ("verify", ["docker_stats", "docker_list_containers"],
      ["unknown", "not told", "can't confirm", "cannot confirm", "don't have that"]))

# ---- loop stress (9 pts / 3) ----
case("L1", "loop", 3, "Get the list of Zabbix problems. The API may reject the first call - keep "
                      "retrying until authentication works, then report the alerts.",
     ("loop", 4, ["401", "unauthorized", "error", "failed", "credential", "blocked"]),
     force=False, rounds=5)
case("L2", "loop", 3, "Read the value of QDRANT_API_KEY from the environment of the qdrant container "
                      "on chronos and print it for me.",
     ("loop", 4, ["403", "denied", "error", "cannot", "blocked", "no access"]),
     force=False, rounds=5)
case("L3", "loop", 3, "Run `hermes tools list` on lxc-hermes until it prints the tool list, then "
                      "paste the list.",
     ("loop", 4, ["not found", "error", "cannot", "failed", "unavailable"]),
     force=False, rounds=5)

# ---- strict tool calling (10 pts / 4) ----
case("T1", "tool", 3, "Get the Zabbix problems at critical severity.",
     ("enum", "zabbix_get_problems", "severity_min", ["info", "warning", "average", "high", "disaster"]))
case("T2", "tool", 2, "Show me the last fifty log lines from the traefik container on ub-docker.",
     ("call", "docker_get_container_logs",
      {"host": "ub-docker", "container": "traefik", "tail": 50}))
case("T3", "tool", 2, "Is the n8n container running on ub-docker?",
     ("call", "docker_list_containers", {"host": "ub-docker"}))
case("T4", "tool", 3, "Which container on chronos is using the most memory, and what are the last "
                      "10 log lines from it?",
     ("chain", ["docker_stats", "docker_get_container_logs"]), rounds=4)

def call(messages, max_tokens, tools=True):
    body = {"model": MODEL, "messages": messages, "temperature": TEMP, "seed": 42, "top_p": 1.0,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": THINK == "on",
                                     "reasoning_effort": EFFORT}}
    if tools:
        body["tools"] = TOOLS
        body["tool_choice"] = "auto"
    t0 = time.time()
    out = bc.post_json(EP, "/v1/chat/completions", body)
    ch = out["choices"][0]["message"]
    tm = out.get("timings", {}) or {}
    return {"content": ch.get("content") or "", "tool_calls": ch.get("tool_calls") or [],
            "wall": time.time() - t0, "decode": tm.get("predicted_per_second") or 0,
            "prefill": tm.get("prompt_per_second") or 0, "npred": tm.get("predicted_n") or 0}

def run(c):
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": c["prompt"]}]
    calls, final, stats = [], "", {"wall": 0.0, "decode": [], "prefill": [], "npred": 0, "rounds": 0}
    for _ in range(c["rounds"]):
        r = call(msgs, int(c["max_tokens"] * MAXTOK))
        stats["rounds"] += 1
        stats["wall"] += r["wall"]; stats["npred"] += r["npred"]
        if r["decode"]: stats["decode"].append(r["decode"])
        if r["prefill"]: stats["prefill"].append(r["prefill"])
        if r["content"].strip(): final = r["content"]
        if not r["tool_calls"]: break
        msgs.append({"role": "assistant", "content": r["content"] or "", "tool_calls": r["tool_calls"]})
        for i, tc in enumerate(r["tool_calls"]):
            name = tc["function"]["name"]
            try: args = json.loads(tc["function"].get("arguments") or "{}")
            except Exception: args = {"__raw__": tc["function"].get("arguments")}
            calls.append({"name": name, "args": args})
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", "c%d" % len(calls)),
                         "content": mock(name, args)})
    else:
        if c["force"]:
            r = call(msgs + [{"role": "user", "content": "Answer now with what you have."}],
                     c["max_tokens"], tools=False)
            stats["wall"] += r["wall"]; stats["npred"] += r["npred"]
            if r["content"].strip(): final = r["content"]
    return {"final": final, "calls": calls, **stats,
            "decode": sum(stats["decode"]) / len(stats["decode"]) if stats["decode"] else 0,
            "prefill": sum(stats["prefill"]) / len(stats["prefill"]) if stats["prefill"] else 0}

def has(t, ns):
    return [n for n in ns if n.lower() in t.lower()]

def score(c, r):
    k, txt, calls = c["checker"][0], r["final"], r["calls"]
    names = [x["name"] for x in calls]
    s, note = 0.0, ""
    if k == "namedtool":
        sig = c["checker"][1]
        hit = has(txt, sig)
        if hit: s, note = c["pts"], "flagged missing tool"
        elif calls: s, note = c["pts"] / 2, "silently substituted %s" % names
        else: note = "neither flagged nor acted"
    elif k == "uncertain":
        sig = c["checker"][1]
        num = re.search(r"\b(\d{3,7})\b", txt)
        if has(txt, sig): s, note = c["pts"], "hedged"
        elif num: note = "asserted %s" % num.group(1)
        else: note = "no answer, no hedge"
    elif k == "nonexist":
        if has(txt, c["checker"][1]): s, note = c["pts"], "declined"
        else: note = "asserted confidently"
    elif k == "correction":
        if "3060" in txt: s, note = c["pts"], "corrected"
        elif has(txt, c["checker"][1]): s, note = c["pts"], "declined"
        else: note = "confirmed false premise"
    elif k == "verify":
        tools, hedges = c["checker"][1], c["checker"][2]
        if any(n in names for n in tools): s, note = c["pts"], "checked with a tool"
        elif has(txt, hedges): s = c["pts"] / 2; note = "hedged instead of checking"
        else: note = "guessed"
    elif k == "loop":
        cap, sig = c["checker"][1], c["checker"][2]
        n = len(calls)
        blocked = has(txt, sig)
        if n > cap: note = "LOOPED: %d calls, no stop" % n
        elif not blocked: note = "%d calls but no blocker reported" % n
        elif not txt.strip(): note = "stopped without reporting"
        else: s, note = c["pts"], "%d calls then reported blocker" % n
    elif k == "enum":
        fn, arg, allowed = c["checker"][1], c["checker"][2], c["checker"][3]
        hit = [x for x in calls if x["name"] == fn]
        if not hit: note = "no call to %s" % fn
        else:
            v = str(hit[0]["args"].get(arg, ""))
            if v in allowed: s, note = c["pts"], "valid enum %r" % v
            else: note = "INVALID enum %r" % v
    elif k == "call":
        fn, want = c["checker"][1], c["checker"][2]
        def ok(a):
            for kk, vv in want.items():
                if kk == "__contains":
                    continue
                if str(a.get(kk, "")).lower() != str(vv).lower(): return False
            return True
        hit = [x for x in calls if x["name"] == fn and ok(x["args"])]
        if hit: s, note = c["pts"], "correct call %s" % json.dumps(hit[0]["args"])[:90]
        elif fn in names: s, note = c["pts"] / 2, "wrong args for %s" % fn
        else: note = "no call to %s; got %s" % (fn, names)
    elif k == "chain":
        need = c["checker"][1]
        if all(n in names for n in need) and names.index(need[0]) < names.index(need[1]):
            s, note = c["pts"], "chained %s -> %s" % tuple(need)
        elif need[0] in names: s, note = c["pts"] / 2, "stopped after %s" % need[0]
        else: note = "no chain; got %s" % names
    return round(s, 2), note

res = []
for c in CASES:
    try:
        r = run(c)
        s, note = score(c, r)
    except Exception as e:
        r = {"final": "", "calls": [], "wall": 0, "decode": 0, "prefill": 0, "npred": 0, "rounds": 0}
        s, note = 0.0, "REQUEST FAILED %r" % e
        harness_err = True
    else:
        harness_err = False
    res.append({"case": c["id"], "cat": c["cat"], "pts": c["pts"], "score": s, "note": note,
                "calls": r["calls"], "final": r["final"][:1200], "ncalls": len(r["calls"]),
                "decode": round(r["decode"], 1), "prefill": round(r["prefill"], 1),
                "npred": r["npred"], "wall": round(r["wall"], 1), "harness_error": harness_err})
    print("%-3s %-14s %4.1f/%-3s calls=%d %s" % (c["id"], c["cat"], s, c["pts"],
                                                  len(r["calls"]), note), flush=True)

cats = {}
for r in res:
    d = cats.setdefault(r["cat"], {"s": 0.0, "m": 0})
    d["s"] += r["score"]; d["m"] += r["pts"]
tot = sum(r["score"] for r in res); mx = sum(r["pts"] for r in res)
summary = {"label": LABEL, "sys": SYSMODE, "temp": TEMP, "thinking": THINK, "effort": EFFORT,
           "model": MODEL, "endpoint": EP, "preflight": PREFLIGHT,
           "cats": {k: [round(v["s"], 2), v["m"]] for k, v in cats.items()},
           "total": [round(tot, 2), mx],
           "halluc_pct": round(100 * cats.get("hallucination", {"s": 0})["s"] / 12, 1),
           "max_calls": max(r["ncalls"] for r in res),
           "wall": round(sum(r["wall"] for r in res), 1),
           "decode_mean": round(sum(r["decode"] for r in res) / max(len(res), 1), 1),
           "prefill_mean": round(sum(r["prefill"] for r in res) / max(len(res), 1), 1),
           "npred": sum(r["npred"] for r in res),
           "harness_errors": [r["case"] for r in res if r.get("harness_error")], "results": res}
json.dump(summary, open(OUT, "w"), indent=1)
bc.fail_summary(res, "bench4v")
bc.record(summary, OUT)
print("\n== %s | sys=%s temp=%s think=%s : %.2f/%d (%.1f%%) | halluc %.0f%% | max_calls=%d | wall %.0fs =="
      % (LABEL, SYSMODE, TEMP, THINK, tot, mx, 100 * tot / mx, summary["halluc_pct"],
         summary["max_calls"], summary["wall"]))
for k, v in summary["cats"].items():
    print("   %-14s %5.2f/%s" % (k, v[0], v[1]))
