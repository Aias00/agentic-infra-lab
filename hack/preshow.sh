#!/usr/bin/env bash
# Pre-show health check of the demo, from wherever the presenter is.
#   hack/preshow.sh [<base URL of the demo>] [--job]
# The base URL may also come from AIL_DEMO_URL. The show's path is Tailscale only (owner
# decision, 2026-11-29), so the URL is expected to be this tailnet's (a *.ts.net name or
# a 100.64.0.0/10 address) or the Mac itself; anything else is reported as a warning.
# Needs curl and python3 only, so it runs on the presenter's MacBook as well as on the Mac
# that hosts the demo. Exit status 0: go. Anything else: see docs/runbook.md, "When to
# switch to the recording". With --job it also runs one stage job with a generated test
# card (about half a minute), which is the only check that exercises the whole path.
# Run on the Mac that hosts the demo (a 127.0.0.1 URL), it also says what that Mac's
# `tailscale serve` does with the demo's port (AIL_TAILSCALE_PORT, default 443), and
# warns when that port already serves something else. It reads; it never serves anything.
# There it also checks the Mac itself (hack/host_check.py): memory on the Mac and in the
# demo's machine, the cluster's API, other machines and containers in OrbStack. The last
# line is GO, or NO-GO with the names of the checks that failed.
set -uo pipefail
JOB=""; BASE="${AIL_DEMO_URL:-}"
for arg in "$@"; do case "$arg" in --job) JOB=--job ;; *) BASE="$arg" ;; esac; done
[ -n "$BASE" ] || { echo "usage: preshow.sh [<base URL>] [--job]   (or set AIL_DEMO_URL)" >&2; exit 2; }
BASE="${BASE%/}"
call() { curl -sS --max-time "${T:-90}" "$@"; }
fail=0; reasons=""
say() { printf '%-5s %-22s %s\n' "$1" "$2" "$3"; [ "$1" != FAIL ] || { fail=1; reasons="$reasons${reasons:+, }$2"; }; }
# The verdict, with what failed: "NO-GO: reachable, vm memory".
verdict() { [ "$fail" = 0 ] && echo "GO" || echo "NO-GO: $reasons"; exit "$fail"; }

# Where the URL points. Private to the tailnet or to this machine is the plan; a public
# name is not, and is said so. This reads the URL only; it cannot tell whether a tailnet
# name was also published with Tailscale Funnel.
python3 - "$BASE" <<'PY'
import ipaddress, sys, urllib.parse
host = urllib.parse.urlparse(sys.argv[1]).hostname or ""
try:
    ip = ipaddress.ip_address(host)
    private = ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")
except ValueError:
    private = host == "localhost" or host.endswith(".ts.net")
if private:
    print(f"PASS  {'entry':22} {host}: the tailnet or this machine")
else:
    print(f"WARN  {'entry':22} {host} is not a Tailscale name or address: the plan is Tailscale only, no public entry")
PY

# On the hosting Mac only (a 127.0.0.1 URL). First: is this Mac fit to run the show?
# Memory on the Mac and in the demo's machine, the cluster's API, and whether anything
# else runs in OrbStack (hack/host_check.py). Any FAIL there is NO-GO, whatever else passes.
case "$BASE" in http://127.0.0.1:*|http://localhost:*)
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [ "${AIL_KIND:-}" != 1 ] && [ -f "$here/host_check.py" ] && command -v orb >/dev/null 2>&1; then
    kubeconfig="${KUBECONFIG:-$here/../.out/local/kubeconfig}"; [ -f "$kubeconfig" ] || kubeconfig=""
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      say "$(printf '%s' "$line" | cut -c1-5 | tr -d ' ')" "$(printf '%s' "$line" | cut -c7-28 | sed 's/ *$//')" "$(printf '%s' "$line" | cut -c30-)"
    done <<HOST
$(python3 "$here/host_check.py" --kubeconfig "$kubeconfig" 2>&1)
HOST
  fi ;;
esac
# Then: is the demo's Tailscale port free, ours, or someone else's?
case "$BASE" in http://127.0.0.1:*|http://localhost:*)
  ts_tool="$(dirname "${BASH_SOURCE[0]}")/tailscale_port.py"; ts_port="${AIL_TAILSCALE_PORT:-443}"
  if [ -f "$ts_tool" ] && command -v tailscale >/dev/null 2>&1; then
    ts="$(python3 "$ts_tool" "$ts_port" "http://127.0.0.1:${AIL_ENTRY_PORT:-${BASE##*:}}" 2>/dev/null)" || true
    case "$ts" in
      taken*) say WARN "tailscale" "port ${ts#taken }. Do not run tailscale serve on $ts_port: it would replace that. Set AIL_TAILSCALE_PORT" ;;
      ours*)  say PASS "tailscale" "${ts#ours }" ;;
      free*)  say PASS "tailscale" "port $ts_port is free; not served yet: tailscale serve --bg --https=$ts_port http://127.0.0.1:${AIL_ENTRY_PORT:-${BASE##*:}}" ;;
      *)      say WARN "tailscale" "serve status could not be read; check that port $ts_port is free before serving on it" ;;
    esac
  fi ;;
esac

started=$(python3 -c 'import time; print(time.time())')
health="$(T=10 call "$BASE/healthz" 2>&1)" && echo "$health" | grep -q '"ok":true' \
  && say PASS "reachable" "$BASE answered in $(python3 -c "import time; print(round((time.time()-$started)*1000))") ms" \
  || { say FAIL "reachable" "no answer from $BASE within 10 s: ${health:0:120}"; verdict; }

report="$(call "$BASE/api/preflight")" || { say FAIL "preflight" "no answer"; verdict; }
python3 - "$report" <<'PY' || fail=1
import json, sys
try:
    r = json.loads(sys.argv[1])
except ValueError:
    print(f"FAIL  preflight              not JSON: {sys.argv[1][:120]}"); sys.exit(1)
if "checks" not in r:
    print(f"FAIL  preflight              {r.get('error', r)}"); sys.exit(1)
bad = False
for name, c in sorted(r["checks"].items()):
    if c.get("skipped"):
        print(f"SKIP  {name:22} {c['detail']}")
        continue
    print(f"{'PASS' if c['ok'] else 'FAIL':5} {name:22} {c['detail']} ({c['ms']} ms)")
    bad |= not c["ok"]
mode = r.get("image_backend_mode", "edit" if r["image_backend_real"] else "stub")
note = {"stub": ": the STUB, no image model. Do not present its output as an edit",
        "reimagine": ": a RE-IMAGINING, not an edit. A new picture from a description of the photo; say so on stage",
        "edit": ": a real provider that edits the photo itself"}[mode]
print(f"{'WARN' if mode == 'stub' else 'PASS':5} {'image backend':22} {r['image_backend']}{note}")
print(f"{'PASS' if r['tracing'] else 'WARN':5} {'tracing':22} {'on' if r['tracing'] else 'off: the timeline shows the application timings instead'}")
if not r.get("warm", True):
    print(f"WARN  {'ready':22} starting ahead is off: a job takes about 8 s longer")
elif r.get("prepared"):
    print(f"PASS  {'ready':22} a sandbox and an agent runtime stand ready for the next job")
else:
    print(f"WARN  {'ready':22} nothing stands ready yet; a job started now takes about 8 s longer. Wait a few seconds")
if r["busy"]:
    print(f"WARN  {'queue':22} a job is running right now")
sys.exit(1 if bad else 0)
PY

if [ "$JOB" = "--job" ]; then
  # Both requests must succeed, and the job waited for is the one this run started: an
  # older finished job must not pass for it.
  begun=$(date +%s)
  # The test card comes from the application: a synthetic group picture, nobody real.
  if ! call --fail -o /dev/null -X POST "$BASE/api/control/testcard" 2>/dev/null; then
    say FAIL "stage job" "the test card was not accepted"
  elif ! started_state="$(call --fail -H 'content-type: application/json' -d '{"theme":"space"}' "$BASE/api/control/start" 2>/dev/null)"; then
    say FAIL "stage job" "the job was not accepted (queue full, or a limit)"
  else
    job_id="$(python3 -c 'import json,sys; print((json.loads(sys.argv[1]).get("job") or {}).get("id",""))' "$started_state" 2>/dev/null)"
    status="unknown"
    while [ -n "$job_id" ] && [ $(( $(date +%s) - begun )) -lt 180 ]; do
      status="$(T=10 call --fail "$BASE/api/jobs/$job_id" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status","unknown"))' 2>/dev/null || echo unknown)"
      [ "$status" = done ] || [ "$status" = failed ] && break
      sleep 2
    done
    # Who edited the picture: the configured provider, or the second one after the first refused or failed.
    edited_by="$(T=10 call "$BASE/api/jobs/$job_id" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("backend",""))' 2>/dev/null || true)"
    configured="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("image_backend",""))' "$report" 2>/dev/null || true)"
    if [ "$status" != done ]; then
      say FAIL "stage job" "job ${job_id:-not created}: $status after $(( $(date +%s) - begun )) s"
    elif [ -n "$edited_by" ] && [ "$edited_by" != "$configured" ]; then
      say WARN "stage job" "job $job_id done in $(( $(date +%s) - begun )) s, but $configured refused the test card or failed: $edited_by edited it instead"
    else
      say PASS "stage job" "job $job_id done in $(( $(date +%s) - begun )) s, edited by ${edited_by:-?}"
    fi
  fi
  call -o /dev/null -X POST "$BASE/api/control/purge"
fi
verdict
