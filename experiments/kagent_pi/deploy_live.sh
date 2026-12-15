#!/usr/bin/env bash
# Requires the two running lab clusters, the local Pi image, and the smoke-test
# registry, controller, ModelConfig and worker. Does not route the public demo.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker
export PYTHONDONTWRITEBYTECODE=1
root=experiments/kagent_pi
umask 077
tmp=$(mktemp -d)
trap 'for f in "$tmp"/{demo,agent}; do if [ -f "$f" ]; then unlink "$f"; fi; done; rmdir "$tmp"' EXIT
kind get kubeconfig --name hiroute-k8s > "$tmp/demo"
kind get kubeconfig --name ail-kagent-pi > "$tmp/agent"
demo() { kubectl --kubeconfig "$tmp/demo" --context kind-hiroute-k8s "$@"; }
agent() { kubectl --kubeconfig "$tmp/agent" --context kind-ail-kagent-pi "$@"; }
test "$(demo -n demo get service release-console -o jsonpath='{.spec.selector.app}')" = release-console ||
  { echo "Switch the demo to native before updating its test consoles" >&2; exit 1; }
agent -n kagent wait --for=condition=Ready agent/pi-checkout --timeout=30s
demo -n demo get deploy release-console -o json | python3 "$root/consoles.py" | demo apply --dry-run=server -f -
for role in tools invoke; do
  name=pi-$role
  a=$(agent -n kagent get secret "$name" --ignore-not-found -o name)
  b=$(demo -n demo get secret "$name" --ignore-not-found -o name)
  if [ -z "$a$b" ]; then
    key=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')
    printf %s "$key" | agent -n kagent create secret generic "$name" --from-file=key=/dev/stdin
    printf %s "$key" | demo -n demo create secret generic "$name" --from-file=key=/dev/stdin
    unset key
  else
    [ -n "$a" ] && [ -n "$b" ] || { echo "Incomplete relay key pair: $name" >&2; exit 1; }
    left=$(agent -n kagent get secret "$name" -o jsonpath='{.data.key}')
    right=$(demo -n demo get secret "$name" -o jsonpath='{.data.key}')
    [ -n "$left" ] && [ "$left" = "$right" ] || { echo "Mismatched relay credentials" >&2; exit 1; }
    unset left right
  fi
done
python3 "$root/render.py" tools | demo apply -f -
python3 "$root/render.py" invoke | agent apply -f -
demo -n demo rollout restart deploy/pi-tools
agent -n kagent rollout restart deploy/pi-invoke
demo -n demo rollout status deploy/pi-tools --timeout=90s
agent -n kagent rollout status deploy/pi-invoke --timeout=90s
"$root/load_live.sh"
demo -n demo get deploy release-console -o json | python3 "$root/consoles.py" | demo apply -f -
for arm in native managed; do
  demo -n demo rollout restart "deploy/pi-release-$arm"
  demo -n demo rollout status "deploy/pi-release-$arm" --timeout=90s
done
