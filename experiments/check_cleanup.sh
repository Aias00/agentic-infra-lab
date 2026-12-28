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
sed -n '/^remove_fixture() {/,/^}/p' "$1" | sed 's/SECONDS/tick/g' > "$root/cleanup"
source "$root/cleanup"
declare -F remove_fixture >/dev/null

# Test the real registration gate, including an interrupted call and a call
# returning after the snapshot. Neither can disappear from the frozen set.
COMPARISON_RUN="$run" PYTHONPATH=experiments python3 -B - "$root" <<'PY'
from pathlib import Path
import sys
import track_creates as tracker

tracker.ROOT = Path(sys.argv[1])
(tracker.ROOT / "pending").mkdir()
with tracker.creating() as ok:
    assert ok["ail.owner"] == tracker.RUN
try:
    with tracker.creating() as lost:
        raise TimeoutError
except TimeoutError:
    pass
with tracker.creating() as active:
    expected = sorted([lost["ail.request"], active["ail.request"]])
    assert tracker.freeze() == expected
assert tracker.freeze() == expected
try:
    with tracker.creating():
        raise AssertionError("create started after freeze")
except FileNotFoundError:
    pass
PY

first=11111111111111111111111111111111
second=22222222222222222222222222222222
sleep() { tick=$((tick + $1)); }
kubectl() {
  case "$*" in
    "-n opensandbox-system exec ail-compare -- python /tmp/track_creates.py $run")
      case "$scenario" in
        missing) return 1 ;;
        truncated) echo "$first" ;;
        empty|forbidden|stuck) echo END ;;
        *) echo "$first $second END" ;;
      esac ;;
    "-n opensandbox-system delete pod -l ail.run=$run,app=ail-compare "*)
      test -f "$out/pending.txt" || return 1
      touch "$out/client" ;;
    "-n opensandbox get batchsandboxes.sandbox.opensandbox.io -l ail.owner=$run,ail.request=$first -o name "*)
      test -f "$out/client" || return 1
      echo batchsandbox.sandbox.opensandbox.io/first ;;
    "-n opensandbox get batchsandboxes.sandbox.opensandbox.io -l ail.owner=$run,ail.request=$second -o name "*)
      if (( tick == 60 )); then touch "$out/empty-at-60"; fi
      # The second create commits at t=61, between polls at t=60 and t=62.
      if (( tick >= 61 )) && [ "$scenario" = late ]; then
        touch "$out/committed"
        echo batchsandbox.sandbox.opensandbox.io/late
      fi ;;
    "-n opensandbox get batchsandboxes.sandbox.opensandbox.io,pods -l ail.owner=$run -o name "*)
      test -f "$out/client" || return 1
      if [ "$scenario" = forbidden ]; then return 1; fi
      if [ "$scenario" = empty ]; then return 0; fi
      if [ ! -f "$out/deleted" ]; then
        echo batchsandbox.sandbox.opensandbox.io/late
        echo pod/late-0
      elif [ "$scenario" = stuck ] || [ ! -f "$out/terminating" ]; then
        touch "$out/terminating"
        echo pod/late-0
      else
        touch "$out/gone"
      fi ;;
    "-n opensandbox delete batchsandboxes.sandbox.opensandbox.io -l ail.owner=$run --cascade=foreground "*)
      touch "$out/deleted"
      [[ "$scenario" = stuck || -f "$out/committed" ]] ;;
    "-n ail-compare get pods -o name") ;;
    "-n opensandbox-system delete "*|"-n opensandbox delete role,rolebinding "*|"-n ail-compare delete "*)
      touch "$out/teardown"
      [[ " $* " == *" -l ail.run=$run "* ]] || return 1
      if [ "$scenario" != empty ]; then test -f "$out/gone" || return 1; fi
      if [[ "$*" == *" delete deployment "* ]]; then touch "$out/servers"; fi ;;
    *) echo "Unexpected kubectl call: $*" >&2; return 1 ;;
  esac
}

tracking=yes
for scenario in late empty missing truncated unknown forbidden stuck; do
  out="$root/$scenario"
  mkdir "$out"
  tick=0
  if remove_fixture; then
    [[ "$scenario" = late || "$scenario" = empty ]]
    test -f "$out/teardown"
    if [ "$scenario" = late ]; then
      test -f "$out/empty-at-60"
      test -f "$out/committed"
      grep -Fxq "$first" "$out/committed.txt"
      grep -Fxq "$second" "$out/committed.txt"
      test -f "$out/gone"
    fi
    if [[ "$run" = rt-* ]]; then test -f "$out/servers"; fi
  else
    test ! -f "$out/teardown"
    case "$scenario" in
      missing|truncated) test ! -f "$out/client" ;;
      unknown)
        test "$tick" -eq 90
        test "$(cat "$out/committed.txt")" = "$first"
        test ! -f "$out/deleted" ;;
      stuck) test -f "$out/terminating" ;;
      forbidden) test -f "$out/client" ;;
      *) exit 1 ;;
    esac
  fi
done
