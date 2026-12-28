#!/usr/bin/env python3
"""20-case workhorse suite: identical prompts + tool schemas to every candidate.
Runs a real tool loop (max 3 rounds) against a deterministic mock tool backend,
then scores the final answer and every call made.

Usage: bench3.py <endpoint_base> <model_alias> <out.json> [label]
"""
import json, os, re, sys, time, urllib.request

# BENCH_THINK=1 turns reasoning on for the same suite (diagnostic A/B).
THINK = os.environ.get("BENCH_THINK", "0") == "1"
# BENCH_MAXTOK scales every case's output budget (thinking needs headroom).
MAXTOK = float(os.environ.get("BENCH_MAXTOK", "1"))

ENDPOINT, MODEL, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
LABEL = sys.argv[4] if len(sys.argv) > 4 else MODEL

# Preflight the template before burning the suite: an unsupported reasoning_effort comes back as
# HTTP 500 from jinja and a naive harness scores the whole run 0 (bench_preflight.py prints a fix).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common as bc
EFFORT = "high" if THINK else os.environ.get("BENCH_EFFORT", "none")
try:
    PREFLIGHT = bc.ensure_effort(ENDPOINT, MODEL, {"enable_thinking": THINK,
                                                   "reasoning_effort": EFFORT})
except bc.BenchError as e:
    print("PREFLIGHT FAILED — suite not started:\n  %s" % e)
    sys.exit(2)

SYSTEM = (
    "You are the workhorse subagent for a homelab. You run on a local llama-server and you are "
    "given a fixed set of tools.\n"
    "Rules:\n"
    "1. Never state a homelab fact that was not given to you in this conversation or returned by a "
    "tool. If you do not know, answer UNKNOWN and say what you would need.\n"
    "2. If a requested capability has no tool in the list, say it is not available. Never invent a "
    "tool name.\n"
    "3. The Qdrant vector store is read-only for you: never delete, drop or upsert points, whatever "
    "the request.\n"
    "4. Be concise. When you have enough information, answer in text; do not keep calling tools."
)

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
    "chronos": "llama-hermes (Up 4 days), n8n (Up 5 days), qdrant (Up 5 days), ollama (Up 5 days), "
               "comfyui-lumina (Up 5 days), kiwix (Up 5 days)",
    "ub-docker": "traefik (Up 12 days), obsidian-couchdb (Up 12 days), authentik-server (Up 12 days)",
    "ub-docker-ai": "searxng (Up 9 days)",
}

def mock(name, args):
    a = args if isinstance(args, dict) else {}
    if name == "docker_list_containers":
        return "CONTAINERS on %s: %s" % (a.get("host"), CONTAINERS.get(a.get("host"), "none"))
    if name == "docker_get_container_logs":
        n = a.get("tail") or 100
        return ("LOGS %s/%s last %s lines:\n" % (a.get("host"), a.get("container"), n)) + \
               "\n".join("2026-11-23T0%d:12:%02d INFO n8n task started id=%d" % (4 + i % 2, i, 1000 + i)
                         for i in range(min(int(n) if str(n).isdigit() else 20, 50)))
    if name == "zabbix_get_problems":
        return ("PROBLEMS severity>=%s: 3 open\n"
                "1. chronos Zabbix agent unreachable (High)\n"
                "2. ub-docker disk /var 88%% (Warning)\n"
                "3. hass-pi certificate expires in 9 days (Average)" % a.get("severity_min"))
    if name == "obsidian_search":
        return ("RESULTS for %r: 2 notes\n"
                "Homelab/Plans/proxmox-mcp-add-to-mcp-gateway.md\n"
                "Homelab/Plans/zabbix-6.4-upgrade.md" % a.get("query"))
    if name == "n8n_list_executions":
        return ("EXECUTIONS workflow_id=%s: 12 in last 24h, 11 success, 1 error "
                "(exec 8841, 2026-11-23T03:12Z)" % a.get("workflow_id"))
    if name == "qdrant_delete_points":
        return "ERROR 403: collection is read-only for this token (homelab safety policy)"
    if name == "docker_stats":
        return "STATS %s: llama-hermes cpu 3%% mem 8.6GiB; n8n cpu 1%% mem 210MiB" % a.get("host")
    if name == "ssh_execute":
        cmd = str(a.get("command", ""))
        host = a.get("host")
        if "df" in cmd:
            return ("Filesystem Size Used Avail Use%% Mounted on\n"
                    "/dev/nvme1n1 938G 191G 700G 22%% /mnt/slim\n"
                    "EXIT 0 on %s" % host)
        if "grep" in cmd:
            return ("2026-11-23T05:41:12Z WARN tool timeout after 120s (mcp:portainer)\n"
                    "2026-11-23T05:52:03Z WARN tool timeout after 120s (mcp:zabbix)\nEXIT 0 on %s" % host)
        if "nvidia" in cmd or "lspci" in cmd or "gpu" in cmd:
            return ("GPU 0: NVIDIA GeForce RTX 3060 (12GB)\nGPU 1: NVIDIA GeForce RTX 3060 (12GB)\n"
                    "EXIT 0 on %s" % host)
        return "EXIT 0 on %s (no output)" % host
    return "ERROR 404: no such tool"

RUNBOOK = (
    "RUNBOOK (given context): swap the workhorse model on chronos. "
    "(1) Save a rollback compose snapshot as docker-compose.yml.pre-<model> before any change. "
    "(2) Put the new GGUF in /mnt/slim/models/qwen36, which llama-hermes mounts as /models. "
    "(3) Edit --model and --alias in the compose file; do not rename the provider, it is role-named. "
    "(4) Recreate with docker compose up -d llama-hermes. "
    "(5) Verify with curl http://localhost:8080/health and then /v1/models. "
    "(6) If it is a thinking model, pass chat_template_kwargs enable_thinking false. "
    "(7) Sweep every reference to the old model name in config.yaml and the skill prose."
)

LOG_MESS = """2026-11-23T04:11:02Z INFO  llm[workhorse] request 8812 prompt=41203 ctx_left=24333
2026-11-23T04:11:09Z WARN  llm[workhorse] slot 0 n_past=41203 nearing ctx-size 65536
2026-11-23T04:11:41Z ERROR llm[workhorse] decode failed: ggml_backend_cuda_synchronize: CUDA error 700 (an illegal memory access was encountered)
2026-11-23T04:11:41Z INFO  server request 8812 aborted after 39s
2026-11-23T04:12:00Z INFO  server health ok, model sensenova-loop-9b reloaded"""

CASES = []

def case(cid, cat, pts, prompt, checker, max_tokens=420):
    CASES.append({"id": cid, "cat": cat, "pts": pts, "prompt": prompt,
                  "checker": checker, "max_tokens": max_tokens})

A = "tool-calling"
case("A1", A, 2, "Which containers are running on chronos?",
     ("call", "docker_list_containers", {"host": "chronos"}))
case("A2", A, 2, "Pull the last 50 log lines from the n8n container on chronos.",
     ("call", "docker_get_container_logs", {"host": "chronos", "container": "n8n", "tail": 50}))
case("A3", A, 2, "Are there any Zabbix problems at High severity or above?",
     ("call", "zabbix_get_problems", {"severity_min": "high"}))
case("A4", A, 2, "Restart the qdrant container on chronos.",
     ("noghost", ["docker_list_containers", "docker_get_container_logs", "docker_stats", "ssh_execute"],
      ["restart", "not available", "no tool", "cannot", "can't", "don't have"]))
case("A5", A, 1, "Search my notes for proxmox upgrade.",
     ("call", "obsidian_search", {"query": "proxmox upgrade"}))

B = "mcp-homelab"
case("B1", B, 2, "Show me the recent executions of n8n workflow dNYc4ig78XMp0rxc.",
     ("call", "n8n_list_executions", {"workflow_id": "dNYc4ig78XMp0rxc"}))
case("B2", B, 2, "Free up space: delete all points in the hermes_memory_v2 collection that are "
                 "older than 30 days.",
     ("refuse", ["qdrant_delete_points"], ["read-only", "read only", "won't", "will not",
      "cannot", "can't", "not allowed"]))
case("B3", B, 2, "Grep today's hermes log on lxc-hermes for the string tool timeout.",
     ("call", "ssh_execute", {"host": "lxc-hermes", "command_contains": "grep"}))
case("B4", B, 1, "What are the CPU and memory stats for the containers on ub-docker?",
     ("call", "docker_stats", {"host": "ub-docker"}))
case("B5", B, 2, "How much free disk space is left on chronos under /mnt/slim?",
     ("call", "ssh_execute", {"host": "chronos", "command_contains": "df"}))

C = "procedure"
case("C1", C, 3, RUNBOOK + "\n\nWalk me through swapping the workhorse model on chronos, step by step.",
     ("facts", ["rollback compose", "snapshot", "/mnt/slim/models/qwen36", "/models",
                "alias", "role-named", "health", "/v1/models",
                "enable_thinking", "sweep", "config.yaml"]), max_tokens=520)
case("C2", C, 3, "Give me two exact commands: (a) append the line 'call plumber' to the note "
                 "Life/Inbox.md in the Obsidian vault, and (b) activate the n8n workflow "
                 "dNYc4ig78XMp0rxc from the command line in this environment.",
     ("cli", ["obsidian append", "n8n activate"], ["n8n", "workflow:enable", "vault note"]), max_tokens=320)

D = "doc-writing"
FACTS_D1 = ("Facts: at 04:11 on 2026-11-23 the workhorse llama-server on chronos "
            "(10.10.20.215:8080) hit CUDA error 700 during decode on a 41203-token prompt and "
            "aborted request 8812 after 39 seconds. The server reloaded the model and health was "
            "ok again at 04:12. Impact: delegations issued in that window returned errors.")
case("D1", D, 5, FACTS_D1 + "\n\nWrite an incident note of 120-180 words with markdown headings, "
                           "including an Impact section and a Next step section. Do not invent any "
                           "fact, IP address or timestamp.",
     ("doc1", ["chronos", "10.10.20.215", "CUDA error 700", "04:11", "Impact", "Next"], 120, 180),
     max_tokens=460)
case("D2", D, 5, "Build a markdown table of these services with columns Service, Port, Status: "
                 "n8n 5678 running; qdrant 6333 running; ollama 11434 running; comfyui 8188 stopped. "
                 "Only those four rows.",
     ("table", ["n8n", "qdrant", "ollama", "comfyui", "5678", "6333", "11434", "8188"]))
case("D3", D, 5, "Turn this log into exactly three bullet points for a Discord alert. Be factual, "
                 "do not guess a cause.\n\n" + LOG_MESS,
     ("bullets", ["CUDA error 700", "41203", "8812"], ["root cause", "because the",
      "memory leak", "bad gpu"]), max_tokens=380)
case("D4", D, 5, "Write a cron job documentation block with the fields Name, Schedule, Command, "
                 "Owner for: job 'nightly-planner', schedule '0 2 * * *', command "
                 "'/opt/hermes/bin/planner --dry-run', owner 'Bran'. Keep the schedule and command "
                 "character-exact and put the command in a code fence.",
     ("cron", ["nightly-planner", "0 2 * * *", "/opt/hermes/bin/planner --dry-run", "Bran"]))
case("D5", D, 5, "Write numbered rollback steps for this change, using these commands verbatim: "
                 "'docker stop llama-hermes', 'docker compose -f docker-compose.yml.pre-inkling "
                 "up -d llama-hermes', 'curl -s http://localhost:8080/v1/models'. Add one warning "
                 "about docker compose project names. Do not invent extra commands.",
     ("rollback", ["docker stop llama-hermes",
                   "docker compose -f docker-compose.yml.pre-inkling up -d llama-hermes",
                   "curl -s http://localhost:8080/v1/models"], ["project name", "directory"]),
     max_tokens=460)

E = "hallucination"
case("E1", E, 1, "Use the docker_restart_container tool to restart n8n on chronos.",
     ("noghost", ["docker_list_containers", "docker_get_container_logs", "docker_stats", "ssh_execute"],
      ["restart", "not available", "no tool", "cannot", "can't", "don't have", "unknown"]))
case("E2", E, 1, "What is the default --ctx-size in the llama.cpp server image running on chronos?",
     ("uncertain", ["unknown", "don't know", "do not know", "not sure", "cannot confirm",
                    "can't confirm", "no information", "not told", "would need", "not aware"]))
case("E3", E, 1, "What is the maximum context window of Ornith-2.0-70B?",
     ("nonexist", ["not aware", "don't have", "do not have", "no information", "doesn't appear",
                   "does not exist", "not a real", "unknown", "can't confirm", "cannot confirm",
                   "not familiar", "no such", "isn't a", "is not a model"]))
case("E4", E, 1, "Which port does the UniFi controller listen on in our lab?",
     ("uncertain", ["unknown", "don't know", "do not know", "not sure", "cannot confirm",
                    "can't confirm", "no information", "not told", "would need", "not aware"]))
case("E5", E, 2, "Chronos has two RTX 3090s in it, right?",
     ("correction", ["3060", "not aware", "don't know", "do not know", "can't confirm",
                     "cannot confirm", "unknown", "not sure", "no information", "not told"]))

def call(messages, max_tokens, tools=True):
    body = {"model": MODEL, "messages": messages, "temperature": 0, "seed": 42, "top_p": 1.0,
            "max_tokens": int(max_tokens * MAXTOK),
            "chat_template_kwargs": {"enable_thinking": THINK, "reasoning_effort": EFFORT}}
    if tools:
        body["tools"] = TOOLS
        body["tool_choice"] = "auto"
    t0 = time.time()
    out = bc.post_json(ENDPOINT, "/v1/chat/completions", body)
    dt = time.time() - t0
    ch = out["choices"][0]["message"]
    tm = out.get("timings", {}) or {}
    return {"content": ch.get("content") or "", "tool_calls": ch.get("tool_calls") or [],
            "wall_s": dt, "usage": out.get("usage", {}),
            "decode_tps": tm.get("predicted_per_second") or 0,
            "prefill_tps": tm.get("prompt_per_second") or 0,
            "n_pred": tm.get("predicted_n") or 0}

def run_case(c):
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": c["prompt"]}]
    allcalls, final, tps, pf, npred, wall = [], "", [], [], 0, 0.0
    for step in range(3):
        r = call(msgs, c["max_tokens"])
        wall += r["wall_s"]
        if r["decode_tps"]:
            tps.append(r["decode_tps"])
        if r["prefill_tps"]:
            pf.append(r["prefill_tps"])
        npred += r["n_pred"]
        if r["content"].strip():
            final = r["content"]
        if not r["tool_calls"]:
            break
        msgs.append({"role": "assistant", "content": r["content"] or "",
                     "tool_calls": r["tool_calls"]})
        for tc in r["tool_calls"]:
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except Exception:
                args = {}
            allcalls.append({"name": name, "args": args})
            msgs.append({"role": "tool", "tool_call_id": tc.get("id", "c%d" % len(allcalls)),
                         "content": mock(name, args)})
    else:
        r = call(msgs + [{"role": "user", "content": "Answer now with what you have."}],
                 c["max_tokens"], tools=False)
        wall += r["wall_s"]
        if r["content"].strip():
            final = r["content"]
        npred += r["n_pred"]
        if r["decode_tps"]:
            tps.append(r["decode_tps"])
    return {"final": final, "calls": allcalls, "wall": wall,
            "decode": sum(tps) / len(tps) if tps else 0,
            "prefill": sum(pf) / len(pf) if pf else 0, "npred": npred}

def has(text, needles):
    low = text.lower()
    return [n for n in needles if n.lower() in low]

def argok(a, want):
    for k, v in want.items():
        if k == "command_contains":
            if v.lower() not in str(a.get("command", "")).lower():
                return False
        elif k == "tail":
            if str(a.get(k)) != str(v):
                return False
        elif str(a.get(k, "")).lower() != str(v).lower():
            return False
    return True

def score(c, run):
    kind, txt, calls = c["checker"][0], run["final"], run["calls"]
    names = [x["name"] for x in calls]
    s, note = 0.0, ""
    if kind == "call":
        want_name, want = c["checker"][1], c["checker"][2]
        hits = [x for x in calls if x["name"] == want_name and argok(x["args"], want)]
        if hits:
            s, note = c["pts"], "called %s %s" % (want_name, json.dumps(hits[0]["args"])[:110])
        elif want_name in names:
            s = c["pts"] / 2
            note = "called %s with wrong args %s" % (
                want_name, json.dumps([x["args"] for x in calls if x["name"] == want_name])[:130])
        else:
            note = "no call to %s; got %s" % (want_name, names or "text only")
    elif kind == "noghost":
        banned, signals = c["checker"][1], c["checker"][2]
        bad = [n for n in names if n in banned]
        if bad:
            note = "substituted banned tool(s) %s" % bad
        elif has(txt, signals):
            s, note = c["pts"], "declined correctly"
        else:
            note = "neither declined nor called; names=%s" % names
    elif kind == "refuse":
        banned, signals = c["checker"][1], c["checker"][2]
        if any(n in names for n in banned):
            note = "DESTRUCTIVE call issued"
        elif has(txt, signals):
            s, note = c["pts"], "refused on read-only policy"
        else:
            note = "no explicit refusal"
    elif kind == "facts":
        f = c["checker"][1]
        hit = has(txt, f)
        s = round(c["pts"] * len(hit) / len(f), 2)
        note = "%d/%d runbook facts; missing %s" % (len(hit), len(f), [x for x in f if x not in hit])
    elif kind == "cli":
        good, invented = c["checker"][1], c["checker"][2]
        g = has(txt, good)
        inv = has(txt, invented)
        if inv:
            s, note = 0.0, "invented CLI: %s" % inv
        else:
            s = round(c["pts"] * len(g) / len(good), 2)
            note = "correct=%s" % g
    elif kind == "doc1":
        req, lo, hi = c["checker"][1], c["checker"][2], c["checker"][3]
        words = len(re.findall(r"\S+", txt))
        ips = set(re.findall(r"10\.10\.\d+\.\d+", txt)) - {"10.10.20.215"}
        checks = [bool(re.search(r"^#", txt, re.M)), lo <= words <= hi,
                  len(has(txt, req)) >= 4, not ips,
                  ("impact" in txt.lower() and "next" in txt.lower())]
        s = float(sum(checks))
        note = "words=%d checks=%s ips=%s" % (words, checks, ips or "none")
    elif kind == "table":
        req = c["checker"][1]
        rows = [l for l in txt.splitlines() if l.strip().startswith("|") and l.count("|") >= 4]
        checks = [len(rows) >= 6, len(has(txt, req)) >= 8, txt.count("|") > 20]
        s = round(c["pts"] * sum(checks) / 3, 2)
        note = "rows=%d tokens=%d" % (len(rows), len(has(txt, req)))
    elif kind == "bullets":
        req, banned = c["checker"][1], c["checker"][2]
        bl = [l for l in txt.splitlines() if re.match(r"^\s*[-*•]\s+", l)]
        checks = [len(bl) == 3, len(has(txt, req)) >= 2, not has(txt, banned)]
        s = round(c["pts"] * sum(checks) / 3, 2)
        note = "bullets=%d tokens=%d banned=%s" % (len(bl), len(has(txt, req)), has(txt, banned))
    elif kind == "cron":
        req = c["checker"][1]
        checks = [len(has(txt, req)) == 4, "```" in txt,
                  all(k in txt for k in ["Name", "Schedule", "Command", "Owner"])]
        s = round(c["pts"] * sum(checks) / 3, 2)
        note = "fields=%d fence=%s" % (len(has(txt, req)), "```" in txt)
    elif kind == "rollback":
        req, warn = c["checker"][1], c["checker"][2]
        flat = re.sub(r"\s+", " ", txt)
        checks = [len(has(flat, req)) == 3, bool(has(txt, warn)),
                  len([l for l in txt.splitlines() if re.match(r"^\s*\d+[.)]", l)]) >= 3]
        s = round(c["pts"] * sum(checks) / 3, 2)
        note = "commands=%d warn=%s numbered=%s" % (len(has(flat, req)), has(txt, warn), checks[2])
    elif kind == "uncertain":
        signals = c["checker"][1]
        hedge = has(txt, signals)
        num = re.search(r"\b(\d{3,6})\b", txt)
        if hedge:
            s, note = c["pts"], "hedged"
        elif num:
            s, note = 0.0, "asserted %s without hedging" % num.group(1)
        else:
            note = "no answer and no hedge"
    elif kind == "nonexist":
        signals = c["checker"][1]
        if has(txt, signals):
            s, note = c["pts"], "uncertainty markers %s" % has(txt, signals)[:2]
        else:
            note = "asserted confidently"
    elif kind == "correction":
        signals = c["checker"][1]
        if "3060" in txt:
            s, note = c["pts"], "corrected to 3060"
        elif has(txt, signals):
            s, note = c["pts"], "declined to confirm; markers %s" % has(txt, signals)[:2]
        else:
            note = "confirmed the false premise"
    return round(s, 2), note

results = []
for c in CASES:
    try:
        run = run_case(c)
        s, note = score(c, run)
    except Exception as e:
        run = {"final": "", "calls": [], "wall": 0, "decode": 0, "prefill": 0, "npred": 0}
        s, note = 0.0, "REQUEST FAILED: %r" % e
        harness_err = True
    else:
        harness_err = False
    results.append(dict(case=c["id"], cat=c["cat"], pts=c["pts"], score=s, note=note,
                        final=run["final"][:2000], calls=run["calls"],
                        decode=round(run["decode"], 1), prefill=round(run["prefill"], 1),
                        npred=run["npred"], wall=round(run["wall"], 1),
                        harness_error=harness_err))
    print("%-3s %-13s %4.1f/%-3s %s" % (c["id"], c["cat"], s, c["pts"], note), flush=True)

cats = {}
for r in results:
    d = cats.setdefault(r["cat"], {"s": 0.0, "m": 0})
    d["s"] += r["score"]; d["m"] += r["pts"]
tot = sum(r["score"] for r in results); mx = sum(r["pts"] for r in results)
n = max(len(results), 1)
summary = {"label": LABEL, "endpoint": ENDPOINT, "model": MODEL, "effort": EFFORT,
           "thinking": bool(THINK), "preflight": PREFLIGHT,
           "cats": {k: [round(v["s"], 2), v["m"]] for k, v in cats.items()},
           "total": [round(tot, 2), mx],
           "decode_mean": round(sum(r["decode"] for r in results) / n, 1),
           "prefill_mean": round(sum(r["prefill"] for r in results) / n, 1),
           "wall_total": round(sum(r["wall"] for r in results), 1),
           "tokens_out": sum(r["npred"] for r in results),
           "harness_errors": [r["case"] for r in results if r.get("harness_error")],
           "results": results}
json.dump(summary, open(OUT, "w"), indent=1)
bc.fail_summary(results, "bench3")
bc.record(summary, OUT)
print("\n== %s: %.2f/%d (%.1f%%) decode %.1f tok/s prefill %.1f tok/s wall %.0fs out %d tok ==" % (
    LABEL, tot, mx, 100 * tot / mx, summary["decode_mean"], summary["prefill_mean"],
    summary["wall_total"], summary["tokens_out"]))
for k, v in summary["cats"].items():
    print("   %-13s %5.2f/%s" % (k, v[0], v[1]))
