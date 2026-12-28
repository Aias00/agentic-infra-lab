#!/usr/bin/env bash
# Existing Colima/Kind cluster only. No provision, node restart, or destroy action.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker
cluster=hiroute-k8s
action=${1:-check}
mode_file=.out/kind/model-gateway
harness_file=.out/kind/harness
if [ -z "${AIL_MODEL_GATEWAY:-}" ] && [ -f "$mode_file" ]; then
  export AIL_MODEL_GATEWAY="$(cat "$mode_file")"
fi
if [ -z "${AIL_HARNESS:-}" ] && [ -f "$harness_file" ]; then
  export AIL_HARNESS="$(cat "$harness_file")"
fi
if [ "$action" = render ]; then exec python3 -B hack/local/kind_hiroute.py; fi
umask 077
cfg=$(mktemp)
trap 'rm -f "$cfg"' EXIT
# Helm must use the same temporary cluster config as kubectl.
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY
export KUBECONFIG="$cfg"
kind get kubeconfig --name "$cluster" > "$cfg"
test "$(kubectl config current-context)" = "kind-$cluster"
deploy() {
  python3 -B hack/local/deploy.py --kind-hiroute --target "$1" --kubectl kubectl --runtime gvisor
}
check_secret() {
  if [ "$1" = ail-hiroute-direct ]; then
    test "$(kubectl -n demo get secret "$1" -o go-template='{{if and .data.Authorization .data.baseURL .data.model}}present{{end}}')" = present ||
      { echo "missing demo/$1 Authorization, baseURL or model" >&2; exit 1; }
    return
  fi
  test "$(kubectl -n inference get secret "$1" -o go-template='{{if .data.Authorization}}present{{end}}')" = present ||
    { echo "missing inference/$1 Authorization header" >&2; exit 1; }
}
check() {
  kubectl get nodes -L agentic-infra-lab/gvisor
  test "$(kubectl get runtimeclass gvisor -o jsonpath='{.handler}')" = runsc
  test -n "$(kubectl get nodes -l agentic-infra-lab/gvisor=true -o name)"
  kubectl wait --for=condition=Ready node -l agentic-infra-lab/gvisor=true --timeout=15s
  kubectl get storageclass standard
  if [ "${AIL_MODEL_GATEWAY:-}" = hiroute ]; then
    check_secret ail-hiroute-direct
    return
  fi
  if [ -z "${AIL_MODEL+x}" ] && [ -f .out/kind/model.json ]; then
    local secret
    secret=$(python3 -B hack/local/kind_hiroute.py secret-name)
    if [ "$secret" != hiroute-api ]; then
      check_secret "$secret"
      return
    fi
  fi
  kubectl -n hiroute-validation get svc hiroute-gateway
  test -n "$(kubectl -n hiroute-validation get endpointslice -l kubernetes.io/service-name=hiroute-gateway \
    -o jsonpath='{.items[*].endpoints[?(@.conditions.ready==true)].addresses}')"
}
load_image() {
  # The local Kind CLI cannot detect the snapshotter on these containerd 2.x nodes.
  local node workers image=${1:-$image}
  workers=$(docker ps --filter "label=io.x-k8s.kind.cluster=$cluster" \
    --filter label=io.x-k8s.kind.role=worker --format '{{.Names}}')
  [ -n "$workers" ] || { echo "no running Kind workers" >&2; exit 1; }
  for node in $workers; do
    docker image save --platform linux/arm64 "$image" |
      docker exec -i "$node" ctr -n k8s.io images import --platform linux/arm64 - >/dev/null
    docker exec "$node" crictl inspecti "$image" >/dev/null
    echo "Imported $image on $node"
  done
}
image=docker.io/library/ail-demo:dev
prepare_backend() {
  case "${AIL_SANDBOX_BACKEND:-opensandbox}" in
    opensandbox) return ;;
    agent-sandbox) ;;
    *) echo "Expected opensandbox or agent-sandbox" >&2; exit 2 ;;
  esac
  # Validate before building images or applying any workload changes.
  AIL_MODEL_GATEWAY=hiroute python3 -B hack/local/kind_hiroute.py sandbox-workload >/dev/null
  if [ -n "${AIL_KUEUE_QUEUE:-}" ]; then
    test "$(kubectl get crd workloads.kueue.x-k8s.io -o jsonpath='{.spec.versions[?(@.name=="v1beta2")].served}')" = true
    kubectl -n ail-agent-sandbox get localqueue.kueue.x-k8s.io "$AIL_KUEUE_QUEUE" -o name
  fi
  kubectl -n agent-sandbox-system rollout status deployment/agent-sandbox-controller --timeout=30s
  local ip dir="$PWD/.out/kind/grpc" client_image=docker.io/library/ail-demo:agent-sandbox
  ip=$(kubectl -n inference get service inference-gateway -o jsonpath='{.spec.clusterIP}')
  test -n "$ip"
  hack/local/sandboxd-client.sh "$dir"
  docker build --platform linux/arm64 -f hack/local/agent-sandbox.Dockerfile -t "$client_image" "$dir"
  load_image "$client_image"
  if [ -z "$(kubectl get ns ail-agent-sandbox --ignore-not-found -o name)" ]; then
    kubectl create namespace ail-agent-sandbox
  fi
  kubectl apply --server-side -f components/agent-sandbox/access.yaml
  if [ -n "${AIL_KUEUE_QUEUE:-}" ]; then
    kubectl apply --server-side -f components/agent-sandbox/kueue-access.yaml
  fi
  python3 -B hack/local/kind_hiroute.py sandbox-workload | sed "s/GATEWAY_IP/$ip/g" | kubectl apply --server-side -f -
}
build_image() {
  docker build --platform linux/arm64 --build-arg "BASE_IMAGE=${AIL_BASE_IMAGE:-public.ecr.aws/docker/library/python:3.12-slim}" -t "$image" apps/demo
  load_image
}
current_model() {
  local mode model
  mode=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_MODEL_GATEWAY")].value}')
  export AIL_MODEL_GATEWAY=${mode:-agentgateway}
  if [ "$AIL_MODEL_GATEWAY" = agentgateway ]; then
    model=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_MODEL")].value}')
    test -n "$model"
    export AIL_MODEL="$model"
  fi
}
current_sandbox() {
  local backend
  backend=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_SANDBOX_BACKEND")].value}')
  export AIL_SANDBOX_BACKEND=${backend:-opensandbox}
  current_kueue
}
current_kueue() {
  if [ -z "${AIL_KUEUE_QUEUE+x}" ]; then
    AIL_KUEUE_QUEUE=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_KUEUE_QUEUE")].value}')
    export AIL_KUEUE_QUEUE
  fi
  if [ -z "${AIL_KUEUE_WAIT_SECONDS+x}" ]; then
    AIL_KUEUE_WAIT_SECONDS=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_KUEUE_WAIT_SECONDS")].value}')
    export AIL_KUEUE_WAIT_SECONDS=${AIL_KUEUE_WAIT_SECONDS:-600}
  fi
}
current_harness() {
  local harness
  harness=$(kubectl -n demo get deploy demo-app -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="AIL_HARNESS")].value}')
  export AIL_HARNESS=${harness:-deepseek}
}
prepare_harness() {
  client_image=$image
  if [ "${AIL_SANDBOX_BACKEND:-opensandbox}" = agent-sandbox ]; then
    client_image=docker.io/library/ail-demo:agent-sandbox
  fi
  case "${AIL_HARNESS:-deepseek}" in
    deepseek) ;;
    pi)
      local pi_image=docker.io/library/ail-demo:pi-${AIL_SANDBOX_BACKEND:-opensandbox}
      hack/local/pi-image.sh "$client_image" "$pi_image"
      load_image "$pi_image"
      client_image=$pi_image ;;
    *) echo "Expected pi or deepseek" >&2; exit 2 ;;
  esac
  # Rebuilt images keep their tags. The digest forces a rollout for changed layers.
  AIL_CLIENT_REVISION=$(docker image inspect --format '{{json .RootFS.Layers}}' "$client_image" | shasum -a 256 | cut -d' ' -f1)
  export AIL_CLIENT_REVISION
}
case "$action" in
  check) check ;;
  load-image) load_image ;;
  bootstrap)
    check
    deploy bootstrap ;;
  deploy)
    if [ -n "$(kubectl -n demo get deploy demo-app --ignore-not-found -o name)" ]; then
      if [ -z "${AIL_HARNESS:-}" ]; then current_harness; fi
      if [ -z "${AIL_SANDBOX_BACKEND:-}" ]; then current_sandbox; fi
      current_kueue
    fi
    check
    secret=$(python3 -B hack/local/kind_hiroute.py secret-name)
    check_secret "$secret"
    build_image
    prepare_backend
    prepare_harness
    deploy deploy ;;
  sandbox|model|harness)
    case "$action/${2:-}" in
      sandbox/opensandbox|sandbox/agent-sandbox)
        export AIL_SANDBOX_BACKEND=$2
        current_kueue
        if [ "$2" = opensandbox ]; then export AIL_KUEUE_QUEUE=; fi
        current_model
        current_harness
        target=switch ;;
      model/hiroute|model/agentgateway)
        export AIL_MODEL_GATEWAY=$2
        current_sandbox
        current_harness
        check_secret "$(python3 -B hack/local/kind_hiroute.py secret-name)"
        target=model ;;
      harness/pi|harness/deepseek)
        export AIL_HARNESS=$2
        current_model
        current_sandbox
        target=harness ;;
      *) echo "usage: $0 sandbox opensandbox|agent-sandbox OR model hiroute|agentgateway OR harness pi|deepseek" >&2; exit 2 ;;
    esac
    # Only update the relevant clients. Keep the gateway listeners and checkout fixture.
    kubectl -n demo get deployment release-console -o name
    build_image
    prepare_backend
    prepare_harness
    kubectl -n demo exec deployment/demo-app -- python -c '
import httpx
c=httpx.Client(base_url="http://127.0.0.1:8080", trust_env=False)
s=c.get("/api/state").raise_for_status().json()
r=c.get("/demos/release/state").raise_for_status().json()
if s["busy"] or (s.get("drill") or {}).get("status")=="running" or r.get("busy"):
    raise SystemExit("A demo operation is in progress. Switch after it finishes.")'
    python3 -B hack/local/kind_hiroute.py "$target" | kubectl apply --server-side -f -
    kubectl -n opensandbox-system rollout status deploy/opensandbox-mcp --timeout=120s
    kubectl -n demo rollout status deploy/release-console --timeout=120s
    kubectl -n demo rollout status deploy/demo-app --timeout=120s
    if [ "$action" = model ]; then
      mkdir -p .out/kind
      echo "$2" > "$mode_file"
    fi
    if [ "$action" = harness ]; then
      mkdir -p .out/kind
      echo "$2" > "$harness_file"
    fi
    if [ "$2" = opensandbox ] && [ -n "$(kubectl get ns ail-agent-sandbox --ignore-not-found -o name)" ]; then
      # The old worker held a disposable prewarmed photo Claim. Release only its Claims.
      kubectl -n ail-agent-sandbox delete sandboxclaims.extensions.agents.x-k8s.io \
        -l 'app.kubernetes.io/managed-by=ail-demo,ail.owner=demo-app' --timeout=45s
    fi ;;
  release)
    current_model
    current_sandbox
    current_harness
    unset KEEP_CHECKOUT
    # Preserve a repaired checkout on subsequent deployments.
    if [ -n "$(kubectl get ns release-demo --ignore-not-found -o name)" ] &&
       [ -n "$(kubectl -n release-demo get deploy checkout --ignore-not-found -o name)" ]; then
      export KEEP_CHECKOUT=1
    fi
    python3 -B hack/local/kind_hiroute.py release | kubectl apply --server-side -f - ;;
  verify)
    check
    for ns in agentgateway-system inference opensandbox-system monitoring demo; do
      kubectl -n "$ns" wait --for=condition=Available deployment --all --timeout=30s
    done
    kubectl -n inference wait --for=condition=Programmed gateway/inference-gateway --timeout=30s
    # The optional release fixture starts unready by design. Only report its state.
    if [ -n "$(kubectl get ns release-demo --ignore-not-found -o name)" ]; then
      kubectl -n release-demo get deployments
    fi
    AIL_KIND=1 hack/preshow.sh "http://127.0.0.1:${AIL_ENTRY_PORT:-8088}" ;;
  demo)
    kubectl -n inference port-forward --address 127.0.0.1 service/inference-gateway "${AIL_ENTRY_PORT:-8088}:8080" ;;
  *) echo "usage: $0 check|render|bootstrap|load-image|deploy|release|sandbox|model|harness|verify|demo" >&2; exit 2 ;;
esac
