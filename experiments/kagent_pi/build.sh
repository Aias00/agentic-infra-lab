#!/usr/bin/env bash
# Rebuild the BYO image using kagent v1.0.1's Go module and the lab Pi client.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DOCKER_CONTEXT=colima-hiroute-k8s
repo=$PWD/experiments/kagent_pi
out=$PWD/.out/kagent-pi-build
archive=$out/source.tgz
commit=558e3d761d8ed2b0d23bfef1867a9d1915210121
mkdir -p "$out/image" "$out/source"
if [ ! -s "$archive" ]; then
  curl -fLsS --retry 3 "https://codeload.github.com/kagent-dev/kagent/tar.gz/$commit" -o "$archive.tmp"
  mv "$archive.tmp" "$archive"
fi
echo "59bd27fb56eb25f98e20674921d521f072db90a07051122c5cc56e572ee28b67  $archive" | shasum -a 256 -c -
tar -xzf "$archive" -C "$out/source" --strip-components 1
cp "$repo"/adapter/*.go "$out/source/go/core/test/byoa2a/"
(
  cd "$out/source/go"
  go test -race ./core/test/byoa2a
  go vet ./core/test/byoa2a
  CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -trimpath -o "$out/image/pi-adapter" ./core/test/byoa2a
)
cp "$repo"/{Dockerfile,turn.mjs,checkout.json} "$out/image/"
docker build --pull=false --provenance=false -t "ail-kagent-pi:${PI_TAG:-local}" "$out/image"
