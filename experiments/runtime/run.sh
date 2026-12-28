#!/usr/bin/env bash
# Existing ARM64 Kind lab only. Never fall back to the current kubectl context.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
umask 077
case "${1:-}" in
  ""|--smoke) ;;
  *) echo "Usage: KIND_CLUSTER=name $0 [--smoke]" >&2; exit 2 ;;
esac
: "${KIND_CLUSTER:?Set KIND_CLUSTER to the name of a dedicated Kind lab}"
dir=experiments/runtime
mkdir -p .out
out=$(mktemp -d "$PWD/.out/runtime-run.XXXXXXXX")
run="rt-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
echo "Results in $out (ail.run=$run)"
export KUBECONFIG="$out/kubeconfig"
trap 'rm -f "$KUBECONFIG"' EXIT
kind get kubeconfig --name "$KIND_CLUSTER" > "$KUBECONFIG"
test "$(kubectl config current-context)" = "kind-$KIND_CLUSTER"
kind get nodes --name "$KIND_CLUSTER" > "$out/nodes"
kubectl -n agent-sandbox-system rollout status deploy/agent-sandbox-controller --timeout=30s
kubectl -n opensandbox-system rollout status deploy/opensandbox-server --timeout=30s
kubectl -n opensandbox get networkpolicy sandbox-isolation -o name
kubectl get namespace ail-compare -o name
existing=$(kubectl -n ail-compare get pods,networkpolicies,sandboxclaims.extensions.agents.x-k8s.io -o name)
[ -z "$existing" ] || { echo "Use an empty ail-compare namespace" >&2; exit 1; }
arch=$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o jsonpath='{.items[*].status.nodeInfo.architecture}')
[ "$arch" = arm64 ] || { echo "Expected one ARM64 gVisor worker" >&2; exit 1; }
worker=$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o jsonpath='{.items[0].metadata.name}')
server_worker=$(kubectl get nodes -l '!node-role.kubernetes.io/control-plane,agentic-infra-lab/gvisor!=true' -o jsonpath='{.items[0].metadata.name}')
for node in "$worker" "$server_worker"; do grep -Fxq -- "$node" "$out/nodes"; done
test "$worker" != "$server_worker"
kubectl get runtimeclass gvisor -o name
docker exec "$worker" crictl info | python3 -c '
import json, sys
if json.load(sys.stdin)["config"]["containerd"]["defaultRuntimeName"] != "runc":
    sys.exit("The unclassified runtime must be runc")'
ip=$(kubectl -n inference get svc inference-gateway -o jsonpath='{.spec.clusterIP}')
python3 "$dir/prepare.py" "$out" "$ip" "$run" "$worker" "$server_worker"
existing=$(kubectl get --ignore-not-found -f "$out/fixture.yaml" -o name)
[ -z "$existing" ] || { echo "Fixture already exists: $existing" >&2; exit 1; }

remove_fixture() {
  # Keep isolation in place until the last claimed or pooled Pod is gone.
  local ext=extensions.agents.x-k8s.io remaining=""
  local owner="ail.owner=$run"
  # Stop the client before sweeping work it may have created just before interruption.
  kubectl -n opensandbox-system delete pod -l "ail.run=$run,app=ail-compare" --timeout=90s || return 1
  # OpenSandbox may finish an in-flight create after the first empty list.
  # Sweep for the client's 60s readiness window, allowing 30s more for Pod deletion.
  local start=$SECONDS elapsed
  while true; do
    elapsed=$((SECONDS - start))
    if (( elapsed >= 90 )); then
      echo "Could not confirm OpenSandbox cleanup for $owner: $remaining" >&2
      return 1
    fi
    remaining=$(kubectl -n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods \
      -l "$owner" -o name --request-timeout=10s) || return 1
    if [ -n "$remaining" ]; then
      kubectl -n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l "$owner" \
        --cascade=foreground --ignore-not-found --wait=false --request-timeout=10s || return 1
    elif (( elapsed >= 60 )); then
      break
    fi
    sleep 2
  done
  # Deleting the server Pods first would make their ReplicaSets replace them.
  kubectl -n opensandbox-system delete deployment -l "ail.run=$run" --cascade=foreground --timeout=90s || return 1
  kubectl -n opensandbox-system delete serviceaccount,service,configmap,networkpolicy -l "ail.run=$run" --timeout=90s || return 1
  kubectl -n opensandbox delete role,rolebinding -l "ail.run=$run" --timeout=90s || return 1
  kubectl -n ail-compare delete "sandboxclaims.$ext,sandboxwarmpools.$ext" -l "ail.run=$run" --timeout=90s || return 1
  kubectl -n ail-compare delete "sandboxtemplates.$ext,role,rolebinding" -l "ail.run=$run" --timeout=90s || return 1
  for _ in {1..90}; do
    local pods
    pods=$(kubectl -n ail-compare get pods -o name) || return 1
    if [ -z "$pods" ]; then
      kubectl -n ail-compare delete networkpolicy -l "ail.run=$run"
      return
    fi
    sleep 1
  done
  return 1
}
cleanup() {
  local status=$?
  if ! remove_fixture; then
    echo "Cleanup incomplete. Check fixture label ail.run=$run and OpenSandbox owner ail.owner=$run" >&2
    status=1
  fi
  rm -f "$KUBECONFIG"
  exit "$status"
}
trap cleanup EXIT
kubectl create -f "$out/fixture.yaml"
for rt in runc gvisor; do
  kubectl -n opensandbox-system rollout status deploy/ail-runtime-"$rt" --timeout=90s
done
kubectl -n opensandbox-system wait --for=condition=Ready pod/ail-compare --timeout=90s
client() { kubectl -n opensandbox-system exec -i ail-compare -- "$@"; }
(cd "$out" && COPYFILE_DISABLE=1 tar -cf - *.whl process_pb2.py) | client tar xf - -C /tmp
client sh -ec 'cd /tmp; python -m pip install --no-deps --no-index --target=/tmp/vendor *.whl'
measure() {
  client env PYTHONPATH=/tmp/vendor:/tmp:/app python -B -u - "$@" < "$dir/bench.py"
}
for manager in k8s open; do measure "$manager" smoke 1; done | tee "$out/smoke.jsonl"
if [ "${1:-}" = "--smoke" ]; then exit 0; fi
for manager in k8s open; do
  measure "$manager" checks 1
  measure "$manager" cold 12
  measure "$manager" warm 6
  measure "$manager" pair 3
  measure "$manager" ttl 1
done | tee "$out/kind.jsonl"
for manager in k8s open; do
  python3 -B "$dir/idle.py" "$manager" "$worker"
done > "$out/idle.jsonl"
python3 -B "$dir/summarize.py" "$out"
