#!/usr/bin/env bash
# Existing ARM64 Kind lab only. The two controllers must already be running.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
umask 077
dir=experiments/sandbox
mkdir -p .out
out=$(mktemp -d "$PWD/.out/sandbox-run.XXXXXXXX")
echo "Results in $out"
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker KUBECONFIG="$out/kubeconfig"
kind get kubeconfig --name hiroute-k8s > "$KUBECONFIG"
test "$(kubectl config current-context)" = kind-hiroute-k8s
trap 'unlink "$KUBECONFIG"' EXIT
kubectl -n agent-sandbox-system rollout status deploy/agent-sandbox-controller --timeout=30s
kubectl -n opensandbox-system rollout status deploy/opensandbox-server --timeout=30s
test "$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o name)" = node/hiroute-k8s-worker
ip=$(kubectl -n inference get svc inference-gateway -o jsonpath='{.spec.clusterIP}')
test -n "$ip"
# The generated gRPC client and wheels live only in the disposable load driver.
hack/local/sandboxd-client.sh "$out"
kubectl get namespace ail-compare -o name
sed "s/GATEWAY_IP/$ip/g" "$dir/fixture.yaml" > "$out/fixture.yaml"
echo '---' >> "$out/fixture.yaml"
sed -e "s/GATEWAY_IP/$ip/g" -e 's/namespace: ail-agent-sandbox/namespace: ail-compare/g' \
  components/agent-sandbox/workload.yaml >> "$out/fixture.yaml"
existing=$(kubectl get --ignore-not-found -f "$out/fixture.yaml" -o name)
[ -z "$existing" ] || { echo "Fixture already exists: $existing" >&2; exit 1; }
kubectl create -f "$out/fixture.yaml"
cleanup() {
  kubectl delete -f "$out/fixture.yaml" --ignore-not-found --timeout=90s || echo "Check remaining comparison resources" >&2
  unlink "$KUBECONFIG"
}
trap cleanup EXIT
kubectl -n opensandbox-system wait --for=condition=Ready pod/ail-compare --timeout=90s
client() { kubectl -n opensandbox-system exec -i ail-compare -- "$@"; }
(cd "$out" && COPYFILE_DISABLE=1 tar -cf - *.whl process_pb2.py) | client tar xf - -C /tmp
client sh -ec 'cd /tmp; python -m pip install --no-deps --no-index --target=/tmp/vendor *.whl'
measure() {
  client env PYTHONPATH=/tmp/vendor:/tmp:/app python -B -u - "$@" < "$dir/compare.py"
}
measure smoke 1 > "$out/smoke.jsonl"
if [ "${1:-}" = "--smoke" ]; then
  cat "$out/smoke.jsonl"
  exit 0
fi
{
  measure cold 12
  measure warm 8
  measure pair 4
  measure checks 1
  measure ttl 1
} | tee "$out/samples.jsonl"
python3 -B "$dir/idle.py" > "$out/idle.jsonl"
python3 -B "$dir/summarize.py" "$out"
