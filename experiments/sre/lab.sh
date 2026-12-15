#!/usr/bin/env bash
# For the existing private two-cluster kagent + Pi lab only.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker PYTHONDONTWRITEBYTECODE=1
root=experiments/sre
umask 077
tmp=$(mktemp -d)
trap 'python3 -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$tmp"' EXIT
kind get kubeconfig --name hiroute-k8s > "$tmp/demo"
kind get kubeconfig --name ail-kagent-pi > "$tmp/agent"
demo() { kubectl --kubeconfig "$tmp/demo" --context kind-hiroute-k8s "$@"; }
agent() { kubectl --kubeconfig "$tmp/agent" --context kind-ail-kagent-pi "$@"; }
status() {
  agent -n kagent get agent sre-kubernetes sre-metrics sre-logs
  agent -n kagent get workerpool sre-worker
  demo -n ail-sre get pods
  demo -n demo get httproute sre-web
}
case "${1:-status}" in
  status) status; exit ;;
  deploy) ;;
  *) echo "usage: $0 status|deploy" >&2; exit 2 ;;
esac
agent -n kagent get modelconfig pi-hiroute -o name
agent -n kagent get workerpool pi-worker -o name
demo -n monitoring get svc monitoring-kube-prometheus-prometheus -o name
demo -n demo get svc demo-app -o name
# Use the verified arm64 image on the worker that runs this private Loki.
if ! docker exec hiroute-k8s-worker crictl inspecti docker.io/grafana/loki:3.7.11 >/dev/null 2>&1; then
  skopeo --override-os linux --override-arch arm64 copy --retry-times 3 \
    docker://docker.io/grafana/loki@sha256:a9d83124c7e145c5829ba41899ae369a1d311f65a6eb01f4b4f5a6a09b9c24dc \
    "oci-archive:$tmp/loki.tar:docker.io/grafana/loki:3.7.11"
  docker exec -i hiroute-k8s-worker ctr -n k8s.io images import --platform linux/arm64 - < "$tmp/loki.tar"
fi
demo create namespace ail-sre --dry-run=client -o yaml | demo apply -f -
demo -n ail-sre create configmap sre-fixture --from-file="$root/fixture.py" --dry-run=client -o yaml | demo apply -f -
demo apply -f "$root/loki.yaml" -f "$root/fixture.yaml"
# The controller and demo clusters receive one matching random key per role.
for role in kubernetes metrics logs coordinator; do
  ns=ail-sre
  if [ "$role" = coordinator ]; then ns=demo; fi
  name=sre-$role
  a=$(agent -n kagent get secret "$name" --ignore-not-found -o name)
  b=$(demo -n "$ns" get secret "$name" --ignore-not-found -o name)
  if [ -z "$a$b" ]; then
    key=$(python3 -c 'import secrets;print(secrets.token_urlsafe(36))')
    printf %s "$key" | demo -n "$ns" create secret generic "$name" --from-file=key=/dev/stdin
    printf %s "$key" | agent -n kagent create secret generic "$name" --from-file=key=/dev/stdin
    unset key
  else
    left=$(agent -n kagent get secret "$name" -o jsonpath='{.data.key}')
    right=$(demo -n "$ns" get secret "$name" -o jsonpath='{.data.key}')
    [ -n "$left" ] && [ "$left" = "$right" ] || { echo "Mismatched credentials for $role" >&2; exit 1; }
    unset left right
  fi
done
python3 "$root/render.py" reader | demo apply -f -
demo -n ail-sre rollout status deployment/sre-evidence --timeout=90s
demo -n ail-sre rollout status deployment/loki --timeout=120s
demo -n ail-sre rollout status deployment/orders --timeout=90s
# inventory is deliberately not ready.
experiments/kagent_pi/load_live.sh sre
python3 "$root/render.py" coordinator | agent apply -f -
agent -n kagent rollout status deploy/sre-coordinator --timeout=90s
python3 "$root/render.py" web | demo apply -f -
demo -n demo rollout status deploy/sre-web --timeout=90s
demo apply -f "$root/route.yaml"
status
