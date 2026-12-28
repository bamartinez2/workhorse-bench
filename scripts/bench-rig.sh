#!/usr/bin/env bash
# Bench rig for GPU1 on chronos. Run ON chronos as bamar:
#   bench-rig.sh start <gguf-filename> [alias]   swap GPU1 to a bench model on :8095
#   bench-rig.sh stop                            tear down, restore workhorse+broker, prove it
#   bench-rig.sh status                          who holds GPU1 right now
# Env overrides: CTX=65536 KV=q8_0 MODELS=/mnt/slim/models/muse-glimmer IMAGE=... ALIAS=...
set -euo pipefail

BIND=${BIND:-$(hostname -I | awk '{print $1}')}
PORT=8095
NAME=bench-rig
IMAGE=${IMAGE:-ghcr.io/ggml-org/llama.cpp:server-cuda12}
MODELS=${MODELS:-/mnt/slim/models/muse-glimmer}
CTX=${CTX:-65536}
KV=${KV:-q8_0}
UB=${UB:-512}

die() { echo "bench-rig: $*" >&2; exit 1; }

gpu1_mib() {
  # the util line reads: |  0%   43C    P2   44W / 170W |   221MiB /  12288MiB | ...
  nvidia-smi | grep -A1 '^|   1  ' | tail -1 | grep -oE '[0-9]+MiB' | head -1 | tr -d 'MiB'
}

wait_http() {  # wait_http <url> <needle> <seconds>
  local url=$1 needle=$2 secs=$3 i
  for ((i=0; i<secs; i+=3)); do
    if curl -s -m 4 "$url" | grep -q "$needle"; then return 0; fi
    sleep 3
  done
  return 1
}

cmd_start() {
  local file=${1:?usage: bench-rig.sh start <gguf-filename> [alias]}
  local alias=${2:-bench}
  local path="$MODELS/$file"
  [ -f "$path" ] || die "no such file: $path"

  local used; used=$(gpu1_mib || echo 0)
  if [ "${used:-0}" -gt 600 ] && [ "${FORCE:-0}" != "1" ]; then
    die "GPU1 still holds ${used} MiB — stop the tenant first (or FORCE=1)"
  fi

  # Fit warning: dense 52-layer hybrid = ~13.3 KB/token f16 (13 full-attn layers), ~6.7 KB/token q8_0.
  local mb bytes kv_mb total
  bytes=$(stat -c %s "$path"); mb=$((bytes / 1048576))
  if [ "$KV" = "q8_0" ]; then kv_mb=$((CTX * 7 / 1024)); else kv_mb=$((CTX * 14 / 1024)); fi
  total=$((mb + kv_mb + 400))
  echo "weights ${mb} MiB + kv ${kv_mb} MiB + overhead 400 MiB = ${total} MiB (card 12288)"
  [ "$total" -gt 12000 ] && echo "WARNING: over budget — drop CTX or the quant will OOM at load"

  sudo -n systemctl stop gpu1-tenant-broker strata-workhorse strata-workhorse-uncensored || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" --gpus '"device=1"' -p "$BIND:$PORT:8080" \
    -v "$MODELS:/models:ro" "$IMAGE" \
    -m "/models/$file" --alias "$alias" --host 0.0.0.0 --port 8080 \
    --ctx-size "$CTX" --n-gpu-layers 99 --flash-attn on \
    --cache-type-k "$KV" --cache-type-v "$KV" --parallel 1 \
    --batch-size 2048 --ubatch-size "$UB" --jinja --metrics \
    --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 >/dev/null
  wait_http "http://$BIND:$PORT/health" '"ok"' 180 || { docker logs --tail 20 "$NAME"; die "server never became healthy"; }
  echo "ready: http://$BIND:$PORT/v1  alias=$alias  ctx=$CTX  kv=$KV"
  echo "next: python3 bench_preflight.py http://$BIND:$PORT $alias --thinking=on"
}

cmd_stop() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  sudo -n systemctl start strata-workhorse gpu1-tenant-broker
  wait_http "http://$BIND:8093/v1/models" '"loaded"' 150 || die "strata workhorse did not report loaded"
  wait_http "http://$BIND:8080/health" '"resident_ready": true' 120 || true
  echo -n "broker: "; curl -s -m 5 "http://$BIND:8080/health"; echo
  echo -n "completion: "
  curl -s -m 120 "http://$BIND:8080/v1/chat/completions" -H 'Content-Type: application/json' \
    -d '{"model":"qwen4","messages":[{"role":"user","content":"Reply with exactly: WORKHORSE_BACK"}],"max_tokens":32,"temperature":0,"chat_template_kwargs":{"enable_thinking":false,"reasoning_effort":"low"}}' \
    | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d["choices"][0]["message"]["content"][:60],"|",d.get("model"))'
}

cmd_status() {
  echo "units:  $(systemctl is-active gpu1-tenant-broker strata-workhorse strata-workhorse-uncensored | tr '\n' ' ')"
  echo "gpu1:   $(gpu1_mib) MiB"
  echo "broker: $(curl -s -m 4 http://$BIND:8080/health || echo down)"
  echo "rig:    $(curl -s -m 4 http://$BIND:$PORT/health || echo down)"
  docker ps --filter "name=$NAME" >/dev/null 2>&1 && docker ps | grep -E "^CONTAINER|$NAME" || true
}

case "${1:-usage}" in
  start) shift; cmd_start "$@" ;;
  stop)  cmd_stop ;;
  status) cmd_status ;;
  *) echo "usage: bench-rig.sh start <gguf-file> [alias] | stop | status"; exit 2 ;;
esac
