#!/usr/bin/env bash
# Exercise the exit handler's removal order with a fake kubectl and clock.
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

sleep() { SECONDS=$((SECONDS + $1)); }
kubectl() {
  case "$*" in
    "-n opensandbox-system delete pod -l ail.run=$run,app=ail-compare "*)
      touch "$tmp/client" ;;
    "-n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods -l ail.owner=$run -o name"*)
      test -f "$tmp/client" || return 1
      if [ "$scenario" = forbidden ]; then return 1; fi
      if [ "$scenario" = empty ]; then return 0; fi
      # A create started by the disconnected client completes after the first empty list.
      if [ ! -f "$tmp/first" ]; then
        touch "$tmp/first"
      elif [ ! -f "$tmp/deleted" ]; then
        touch "$tmp/created"
        echo batchsandbox.sandbox.opensandbox.io/late
        echo pod/late-0
      elif [ "$scenario" = stuck ] || [ ! -f "$tmp/terminating" ]; then
        touch "$tmp/terminating"
        echo pod/late-0
      else
        touch "$tmp/gone"
      fi ;;
    "-n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l ail.owner=$run --cascade=foreground "*)
      test -f "$tmp/created" && touch "$tmp/deleted" ;;
    "-n ail-compare get pods -o name") ;;
    "-n opensandbox-system delete "*|"-n opensandbox delete role,rolebinding "*|"-n ail-compare delete "*)
      touch "$tmp/teardown"
      [[ " $* " == *" -l ail.run=$run "* ]] || return 1
      if [ "$scenario" != empty ]; then test -f "$tmp/gone" || return 1; fi
      if [[ "$*" == *" delete deployment "* ]]; then touch "$tmp/servers"; fi ;;
    *) echo "Unexpected kubectl call: $*" >&2; return 1 ;;
  esac
}

for scenario in late empty forbidden stuck; do
  tmp="$root/$scenario"
  mkdir "$tmp"
  SECONDS=0
  if remove_fixture; then
    [[ "$scenario" = late || "$scenario" = empty ]]
    test "$SECONDS" -ge 60
    test -f "$tmp/teardown"
    if [ "$scenario" = late ]; then test -f "$tmp/gone"; fi
    if [[ "$run" = rt-* ]]; then test -f "$tmp/servers"; fi
  else
    [[ "$scenario" = forbidden || "$scenario" = stuck ]]
    test ! -f "$tmp/teardown"
    if [ "$scenario" = stuck ]; then test -f "$tmp/terminating"; fi
  fi
done
