#!/usr/bin/env bash
# Update the live actor only on the dedicated lab cluster. The static registry
# serves immutable blobs out of /tmp/blobs on the kind-registry pod.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s KIND_EXPERIMENTAL_PROVIDER=docker
root=experiments/kagent_pi
case "${1:-release}" in
  release) source_js="$root/live.mjs"; image=ail-kagent-pi:live ;;
  sre) source_js=experiments/sre/turn.mjs; image=ail-kagent-pi:sre ;;
  *) echo "Expected release or sre" >&2; exit 2 ;;
esac
umask 077
work=$(mktemp -d)
export KUBECONFIG="$work/kubeconfig"
trap 'python3 -c "import shutil, sys; shutil.rmtree(sys.argv[1])" "$work"' EXIT
kind get kubeconfig --name ail-kagent-pi >"$KUBECONFIG"
test "$(kubectl config current-context)" = kind-ail-kagent-pi
kubectl -n kagent get modelconfig pi-hiroute -o name
kubectl -n ate-system get pod kind-registry -o name
mkdir "$work/image"
cp "$root/Dockerfile.live" "$work/image/"
cp "$source_js" "$work/image/live.mjs"
docker build --provenance=false --pull=false -t "$image" -f "$work/image/Dockerfile.live" "$work/image"
docker image save "$image" -o "$work/live.tar"
skopeo copy "docker-archive:$work/live.tar" "oci:$work/layout:live"
kubectl -n ate-system exec kind-registry -- ls /tmp/blobs/sha256 > "$work/existing"
digest=$(python3 - "$work" <<'PY'
import hashlib, json, pathlib, re, sys, tarfile
work = pathlib.Path(sys.argv[1])
layout = work / "layout"
digest = json.loads((layout / "index.json").read_text())["manifests"][0]["digest"]
assert re.fullmatch("sha256:[0-9a-f]{64}", digest)
existing = set((work / "existing").read_text().splitlines())
with tarfile.open(work / "delta.tar", "w") as archive:
    for f in (layout / "blobs/sha256").iterdir():
        if f.name not in existing:
            assert hashlib.sha256(f.read_bytes()).hexdigest() == f.name
            archive.add(f, arcname="blobs/sha256/" + f.name)
print(digest)
PY
)
kubectl -n ate-system exec -i kind-registry -- tar -C /tmp -xf - < "$work/delta.tar"
if [ "${1:-release}" = sre ]; then
  python3 -B experiments/sre/render.py agents "$digest" | kubectl apply -f -
  kubectl -n kagent wait --for=condition=Ready agent/sre-kubernetes agent/sre-metrics agent/sre-logs --timeout=180s
else
  python3 -B "$root/render.py" agent "$digest" | kubectl apply -f -
  kubectl -n kagent wait --for=condition=Ready agent/pi-release --timeout=120s
fi
