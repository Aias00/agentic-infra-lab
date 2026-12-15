"""Explicitly target the isolated Kind fixture. No demo, model or image API calls."""
import argparse
import json
from pathlib import Path
import secrets
import subprocess as sp
import time

import httpx

HERE = Path(__file__).resolve().parent
IMAGE = "docker.io/library/ail-substrate-bench:ab2"
SPACE = "ail-runtime"
EXEC = ["kubectl", "-n", "ate-system", "exec", "-i", "ail-bench", "--"]
CLOCK = time.monotonic


def ms(start):
    return round((CLOCK() - start) * 1000, 3)


def ate(action, name, *args):
    return sp.check_output(["kubectl-ate", action, "actor", name, "-a", SPACE, *args],
                           stderr=sp.PIPE, text=True, timeout=60)


def trial(api, manager, index, template):
    name = None
    timed = {"manager": manager, "index": index}
    child = sp.Popen([*EXEC, "python3", "-B", "/tmp/client.py", manager, "new"],
                     stdin=sp.PIPE, stdout=sp.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        start = CLOCK()
        if manager == "open":
            payload = {"image": {"uri": IMAGE}, "timeout": 300,
                       "resourceLimits": {"cpu": "1", "memory": "512Mi"},
                       "metadata": {"ail.owner": "ail-bench"},
                       "entrypoint": ["/usr/local/bin/python3", "-B", "/opt/ail/compare.py"]}
            result = api.post("/sandboxes", json=payload).raise_for_status().json()
            name = result["id"]
            assert result["status"]["state"] == "Running"
        else:
            proposed = "bench-" + secrets.token_hex(6)
            result = ate("create", proposed, "--template", template)
            name = proposed
            assert "ACTOR_STATE_SUSPENDED" in result
        timed["create_ms"] = ms(start)
        child.stdin.write(name + "\n")
        child.stdin.flush()
        assert child.stdout.readline().strip() == "first"
        timed["first_ms"] = ms(start)
        out, _ = child.communicate(timeout=80)
        assert child.returncode == 0
        timed.update(json.loads(out))
        if manager == "open":
            pod = json.loads(sp.check_output(["kubectl", "-n", "opensandbox", "get", "pod", name+"-0", "-o", "json"]))
            spec = pod["spec"]
            assert spec["runtimeClassName"] == "gvisor"
            assert spec["containers"][0]["resources"]["limits"] == {"cpu": "1", "memory": "512Mi"}
            assert spec["containers"][0]["image"] == IMAGE
            response = api.post(f"/sandboxes/{name}/pause")
            timed["pause_status"] = response.status_code
            if response.status_code == 409 and "rootfs snapshot committer" in response.text:
                timed["pause_reason"] = "gvisor_rootfs_unsupported"
            else:
                raise RuntimeError("Pause behavior changed, recheck the recorded limitation")
        else:
            before = CLOCK()
            state = ate("suspend", name, "--mode", "sync")
            timed["suspend_ms"] = ms(before)
            assert "ACTOR_STATE_SUSPENDED" in state
            reply = sp.check_output([*EXEC, "python3", "-B", "/tmp/client.py", manager, "resume"],
                                    text=True, input=name+"\n", timeout=65)
            restored = json.loads(reply.splitlines()[-1])
            timed.update(resume_ms=restored["first_http_ms"], restored_counter=restored["counter"],
                         restored_file=restored["sha256"])
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=8)
        if name:
            before = CLOCK()
            if manager == "open":
                api.delete("/sandboxes/" + name).raise_for_status()
            else:
                ate("delete", name)
            timed["delete_ack_ms"] = ms(before)
    print(json.dumps(timed), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--pairs", type=int, choices=range(1, 13), required=True)
    parser.add_argument("--template", choices=("bench-v2", "bench-cold"), required=True)
    args = parser.parse_args()
    if not __debug__ or sp.check_output(["kubectl", "config", "current-context"], text=True).strip() != "kind-ail-substrate-ab":
        raise SystemExit("Expected the isolated comparison cluster and Python checks enabled")
    sp.run([*EXEC, "sh", "-ec", "cat >/tmp/client.py"], input=(HERE / "client.py").read_bytes(), check=True)
    with httpx.Client(base_url="http://127.0.0.1:19314", trust_env=False, timeout=60,
                      headers={"OPEN-SANDBOX-API-KEY": args.key_file.read_text().strip()}) as api:
        for index in range(args.pairs):
            for manager in (("open", "substrate") if index % 2 == 0 else ("substrate", "open")):
                trial(api, manager, index, args.template)


if __name__ == "__main__":
    main()
