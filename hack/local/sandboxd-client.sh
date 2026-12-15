#!/usr/bin/env bash
# The experiment and the optional Kind client image use the same ARM64 wheels.
set -euo pipefail
out=$1
mkdir -p "$out"
if [ ! -f "$out/process.proto" ]; then
  curl -fsSL --max-time 60 https://raw.githubusercontent.com/kubernetes-sigs/agent-sandbox/v1.0.12/packages/sandboxd/spec/process/v1/process.proto -o "$out/process.proto.tmp"
  mv "$out/process.proto.tmp" "$out/process.proto"
fi
(
  cd "$out"
  python3 -m pip download --disable-pip-version-check -q --no-deps --only-binary=:all: \
    --platform manylinux2014_aarch64 --abi cp312 --abi abi3 --python-version 312 grpcio==1.83.0 protobuf==7.36.2
  shasum -a 256 -c <<'SUMS'
1d27cde050a024d250456abb8d71857a1f6debfa5f6667fb7fcf1a91678cd680  process.proto
6fb8a1dd0c6f0f931e69e9d0dc6d1c406ed2a44fa963414eafba07b7fb685d16  grpcio-1.83.0-cp312-cp312-manylinux2014_aarch64.manylinux_2_17_aarch64.whl
e11e1f0180583a2af89db6a2ecd9e8dc40aa6d2988ca175bfd0e6d12ea72d74e  protobuf-7.36.2-cp310-abi3-manylinux2014_aarch64.whl
SUMS
  protoc -I. -I"$(dirname "$(command -v protoc)")/../include" --python_out=. process.proto
)
