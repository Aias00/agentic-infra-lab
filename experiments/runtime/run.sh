#!/usr/bin/env bash
# Controlled synthetic workloads only. Never send user jobs or prompts to the runc arm.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
umask 077
mkdir -p .out
out=$(mktemp -d "$PWD/.out/runtime-test.XXXXXXXX")
echo "Results in $out"
run="rt$(python3 -c 'import secrets;print(secrets.token_hex(6))')"
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker KUBECONFIG="$out/kubeconfig"
kind get kubeconfig --name hiroute-k8s > "$KUBECONFIG"
trap 'unlink "$KUBECONFIG"' EXIT
test "$(kubectl config current-context)" = kind-hiroute-k8s
test "$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o name)" = node/hiroute-k8s-worker
test "$(docker exec hiroute-k8s-worker crictl info | python3 -c 'import json,sys;print(json.load(sys.stdin)["config"]["containerd"]["defaultRuntimeName"])')" = runc
kubectl get namespace ail-compare -o name
kubectl -n agent-sandbox-system rollout status deploy/agent-sandbox-controller --timeout=30s
kubectl -n opensandbox-system rollout status deploy/opensandbox-server --timeout=30s
kubectl -n opensandbox get networkpolicy sandbox-isolation -o name
ip=$(kubectl -n inference get svc inference-gateway -o jsonpath='{.spec.clusterIP}')
python3 -B experiments/runtime/fixture.py "$ip" "$run" > "$out/fixture.yaml"
existing=$(kubectl get --ignore-not-found -f "$out/fixture.yaml" -o name)
[ -z "$existing" ] || { echo "Fixture in use: $existing" >&2; exit 1; }
cleanup() {
  # Only the resources created by this run, even on a partial create.
  kubectl get --ignore-not-found -f "$out/fixture.yaml" -o json |
    python3 -c 'import json,sys
data=json.load(sys.stdin)
items=[dict(kind=r["kind"],apiVersion=r["apiVersion"],metadata={"name":r["metadata"]["name"],"namespace":r["metadata"]["namespace"]}) for r in data["items"] if r["metadata"].get("labels",{}).get("ail.run")==sys.argv[1]]
print(json.dumps(dict(kind="List",apiVersion="v1",items=items)))' "$run" |
    kubectl delete -f - --ignore-not-found --timeout=90s || echo "Check remaining resources tagged ail.run=$run" >&2
  unlink "$KUBECONFIG"
}
trap cleanup EXIT
kubectl create -f "$out/fixture.yaml"
for rt in runc gvisor; do
  kubectl -n opensandbox-system rollout status deploy/ail-runtime-"$rt" --timeout=90s
done
kubectl -n opensandbox-system wait --for=condition=Ready pod/ail-compare --timeout=90s
driver() { kubectl -n opensandbox-system exec -i ail-compare -- "$@"; }
driver sh -c 'cat >/tmp/compare.py' <experiments/sandbox/compare.py
measure() {
  driver env PYTHONPATH=/tmp:/app/ail_demo:/app python -B -u - "$@" <experiments/runtime/bench.py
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
  python3 -B -m experiments.runtime.idle "$manager"
done > "$out/idle.jsonl"
python3 -B experiments/runtime/summarize.py "$out"
