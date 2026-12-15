#!/usr/bin/env bash
# Route the existing rollout Demo to either controller without replacing Pods.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker
umask 077
tmp=$(mktemp -d)
export KUBECONFIG="$tmp/config"
trap 'for file in "$tmp/config" "$tmp/kagent"; do if [ -f "$file" ]; then unlink "$file"; fi; done; rmdir "$tmp"' EXIT
kind get kubeconfig --name hiroute-k8s >"$KUBECONFIG"
test "$(kubectl config current-context)" = kind-hiroute-k8s
demo() { kubectl -n demo "$@"; }
source_app=$(demo get svc release-console -o jsonpath='{.spec.selector.app}')
case "${1:-status}" in
  managed)
    target=pi-release-managed
    expected=kagent-pi
    kind get kubeconfig --name ail-kagent-pi >"$tmp/kagent"
    kubectl --kubeconfig "$tmp/kagent" -n kagent wait --for=condition=Ready agent/pi-release --timeout=45s
    kubectl --kubeconfig "$tmp/kagent" -n kagent rollout status deploy/pi-invoke --timeout=45s
    demo rollout status deploy/pi-tools --timeout=45s ;;
  native) target=release-console; expected=pi ;;
  status) echo "release-console -> $source_app"; demo get deploy release-console pi-release-managed; exit ;;
  *) echo "usage: $0 status|managed|native" >&2; exit 2 ;;
esac
case "$source_app" in release-console|pi-release-managed) ;; *) echo "Unexpected selector" >&2; exit 1;; esac
demo rollout status "deploy/$target" --timeout=45s
for app in "$source_app" "$target"; do
  demo exec "deploy/$app" -- python -c '
import httpx,sys
r=httpx.get("http://127.0.0.1:8080/state",trust_env=False).raise_for_status().json()
if r.get("busy"): sys.exit("Console is busy")
if sys.argv[1]==sys.argv[2] and r["harness"]!=sys.argv[3]: sys.exit("Unexpected target harness")
' "$app" "$target" "$expected"
done
assets=experiments/kagent_pi/cutover.yaml
if [ "$target" = pi-release-managed ]; then kubectl apply -f "$assets"; fi
if [ "$source_app" != "$target" ]; then
  demo patch service release-console --type=json -p="[
    {\"op\":\"test\",\"path\":\"/spec/selector\",\"value\":{\"app\":\"$source_app\"}},
    {\"op\":\"replace\",\"path\":\"/spec/selector/app\",\"value\":\"$target\"}]"
fi
if [ "$target" = release-console ]; then kubectl delete --ignore-not-found -f "$assets"; fi
demo exec deploy/demo-app -- python -c '
import sys,time,httpx
with httpx.Client(timeout=4,trust_env=False) as c:
    for _ in range(30):
        try:
            s=c.get("http://127.0.0.1:8080/demos/release/state").raise_for_status().json()
            js=c.get("http://inference-gateway.inference.svc.cluster.local:8080/static/topology-data.mjs").raise_for_status()
            if s["harness"]==sys.argv[1] and (sys.argv[1]=="pi" or "kagent-pi" in js.text):
                print(s["harness"],s["model_gateway"],s["sandbox_backend"],s["state"])
                break
        except (httpx.HTTPError,ValueError,KeyError):
            pass
        time.sleep(1)
    else: sys.exit("Check the Service and HTTPRoute before using the demo")
' "$expected"
