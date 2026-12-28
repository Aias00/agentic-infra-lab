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
dir=experiments/sandbox
mkdir -p .out
out=$(mktemp -d "$PWD/.out/sandbox-run.XXXXXXXX")
run="cmp-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
echo "Results in $out (ail.run=$run)"
export KUBECONFIG="$out/kubeconfig"
trap 'rm -f "$KUBECONFIG"' EXIT
kind get kubeconfig --name "$KIND_CLUSTER" > "$KUBECONFIG"
test "$(kubectl config current-context)" = "kind-$KIND_CLUSTER"
kubectl -n agent-sandbox-system rollout status deploy/agent-sandbox-controller --timeout=30s
kubectl -n opensandbox-system rollout status deploy/opensandbox-server --timeout=30s
kubectl -n opensandbox get networkpolicy sandbox-isolation -o name
kubectl get namespace ail-compare -o name
existing=$(kubectl -n ail-compare get pods,networkpolicies,sandboxclaims.extensions.agents.x-k8s.io -o name)
[ -z "$existing" ] || { echo "Use an empty ail-compare namespace" >&2; exit 1; }
workers=$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o jsonpath='{.items[*].status.nodeInfo.architecture}')
[ "$workers" = arm64 ] || { echo "Expected one ARM64 gVisor worker" >&2; exit 1; }
ip=$(kubectl -n inference get svc inference-gateway -o jsonpath='{.spec.clusterIP}')
python3 "$dir/prepare.py" "$out" "$ip" "$run"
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
  kubectl -n opensandbox-system delete serviceaccount -l "ail.run=$run" --timeout=90s || return 1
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
kubectl -n opensandbox-system wait --for=condition=Ready pod/ail-compare --timeout=90s
client() { kubectl -n opensandbox-system exec -i ail-compare -- "$@"; }
(cd "$out" && COPYFILE_DISABLE=1 tar -cf - *.whl process_pb2.py) | client tar xf - -C /tmp
client sh -ec 'cd /tmp; python -m pip install --no-deps --no-index --target=/tmp/vendor *.whl'
measure() {
  client env PYTHONPATH=/tmp/vendor:/tmp:/app python -B -u - "$@" < "$dir/compare.py"
}
measure smoke 1 | tee "$out/smoke.jsonl"
if [ "${1:-}" = "--smoke" ]; then exit 0; fi
{
  measure cold 12
  measure warm 8
  measure pair 4
  measure checks 1
  measure ttl 1
} | tee "$out/samples.jsonl"
python3 -B "$dir/idle.py" > "$out/idle.jsonl"
python3 -B "$dir/summarize.py" "$out"
