#!/usr/bin/env bash
# Run just the fixture teardown with a fake kubectl, without a cluster or credentials.
set -euo pipefail
case "${1:-}" in
  experiments/sandbox/run.sh) run=cmp-123456789abc ;;
  experiments/runtime/run.sh) run=rt-123456789abc ;;
  *) exit 2 ;;
esac
root=$(mktemp -d)
trap 'rm -r "$root"' EXIT
sed -n '/^remove_fixture() {/,/^}/p' "$1" > "$root/cleanup"
source "$root/cleanup"
declare -F remove_fixture >/dev/null

sleep() { :; }
kubectl() {
  case "$*" in
    "-n opensandbox-system delete pod -l ail.run=$run,app=ail-compare "*)
      touch "$tmp/client" ;;
    "-n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l ail.owner=$run --cascade=foreground "*)
      test -f "$tmp/client" && touch "$tmp/deleted" ;;
    "-n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods -l ail.owner=$run -o name")
      test -f "$tmp/deleted" || return 1
      if [ "$scenario" = forbidden ]; then return 1; fi
      if [ "$scenario" = stuck ] || [ ! -f "$tmp/polled" ]; then
        touch "$tmp/polled"
        echo pod/terminating
      else
        touch "$tmp/empty"
      fi ;;
    "-n ail-compare get pods -o name") ;;
    "-n opensandbox-system delete "*|"-n opensandbox delete role,rolebinding "*|"-n ail-compare delete "*)
      touch "$tmp/teardown"
      test -f "$tmp/empty" && [[ " $* " == *" -l ail.run=$run "* ]] ;;
    *) echo "Unexpected kubectl call: $*" >&2; return 1 ;;
  esac
}

for scenario in delayed forbidden stuck; do
  tmp="$root/$scenario"
  mkdir "$tmp"
  if remove_fixture; then
    test "$scenario" = delayed
    test -f "$tmp/empty" && test -f "$tmp/teardown" || exit 1
  else
    test "$scenario" != delayed
    test -f "$tmp/deleted" && test ! -f "$tmp/teardown" || exit 1
  fi
done
