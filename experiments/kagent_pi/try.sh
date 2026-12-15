#!/usr/bin/env bash
# Only address the separate Pi experiment. No deployment changes.
set -euo pipefail
cd "$(dirname "$0")/../.."
case "${1:-status}" in
  status|ask) mode=${1:-status} ;;
  *) echo 'usage: experiments/kagent_pi/try.sh status | ask [question]' >&2; exit 2 ;;
esac
umask 077
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker
tmp=$(mktemp -d)
pid=
cleanup() {
  if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
  for f in kubeconfig forward.log; do
    if [ -f "$tmp/$f" ]; then unlink "$tmp/$f"; fi
  done
  rmdir "$tmp"
}
trap cleanup EXIT
export KUBECONFIG="$tmp/kubeconfig"
kind get kubeconfig --name ail-kagent-pi > "$KUBECONFIG"
test "$(kubectl config current-context)" = kind-ail-kagent-pi
kubectl -n kagent wait agent.api.kagent.dev/pi-checkout --for=condition=Ready --timeout=45s >&2
kubectl -n kagent port-forward --address 127.0.0.1 svc/kagent-controller :8083 >"$tmp/forward.log" 2>&1 &
pid=$!
for i in {1..100}; do
  if grep -q '^Forwarding from 127.0.0.1:' "$tmp/forward.log"; then break; fi
  kill -0 "$pid" 2>/dev/null || break
  sleep 0.1
done
port=$(sed -n 's/^Forwarding from 127\.0\.0\.1:\([0-9]*\) -> 8083$/\1/p' "$tmp/forward.log")
if [ -z "$port" ]; then cat "$tmp/forward.log" >&2; exit 1; fi
url="http://127.0.0.1:$port"
cli=$(hack/fetch-kagent.sh)
kagent_cli() { "$cli" --api-url "$url" --gateway-url "$url" --user-id pi-lab --timeout 120s "$@"; }
if [ "$mode" = status ]; then
  kagent_cli agent list
  kubectl -n kagent get workerpool pi-worker
  exit
fi
# This calls the configured model. Only the captured numerical snapshot is available.
question=${2:-请调用 read_checkout，核对快照中的就绪探针和容器端口，用中文简要说明问题和修复建议。不要执行修复。}
session=$(kagent_cli -o json agent session create --agent pi-checkout |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["session"]["id"])')
kagent_cli -o json agent invoke --session "$session" --task "$question" |
  python3 -c 'import json,sys
s = json.load(sys.stdin)["task"]["status"]
if s["state"] != "TASK_STATE_COMPLETED":
    sys.exit("kagent returned " + s["state"])
print("".join(part.get("text", "") for part in s["message"]["parts"]))'
