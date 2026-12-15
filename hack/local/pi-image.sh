#!/usr/bin/env bash
# Build the optional Kind client layer locally. No npm credentials enter the image.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
umask 022
dir=.out/kind/pi-build
mkdir -p "$dir"
read -r node checksum < <(python3 -B - <<'PY'
import json, yaml
pi = yaml.safe_load(open("versions.yaml"))["harness"]["pi"]
deps = json.load(open("hack/local/pi/package.json"))["dependencies"]
for package in ("pi-agent-core", "pi-ai"):
    if deps["@earendil-works/" + package] != pi["version"]:
        raise SystemExit("Pi dependency out of sync with versions.yaml")
print(pi["node"], pi["node_linux_arm64_sha256"])
PY
)
archive=".out/kind/node-linux-arm64-$node.tgz"
if [ ! -f "$archive" ]; then
  curl -fsSL --retry 3 "https://registry.npmjs.org/node-linux-arm64/-/node-linux-arm64-$node.tgz" -o "$archive.part"
  mv "$archive.part" "$archive"
fi
echo "$checksum  $archive" | shasum -a 256 -c -
tar -xOf "$archive" package/bin/node > "$dir/node"
chmod 755 "$dir/node"
cp hack/local/pi/package*.json "$dir/"
(cd "$dir" && npm ci --ignore-scripts --prefer-offline --omit=dev --no-audit --no-fund)
docker build --platform linux/arm64 --build-arg "CLIENT_IMAGE=$1" -t "$2" -f hack/local/pi/Dockerfile "$dir"
