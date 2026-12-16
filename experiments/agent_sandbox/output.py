"""Run the two output probes inside a disposable gVisor lab Pod."""
import argparse
import json
from pathlib import Path
import sys
import time

from .lab import LABEL, Lab, owned, uid


def manifest(source, run):
    spec = source["spec"]
    template = spec["podTemplate"]
    template["metadata"] = {"labels": {LABEL: run}}
    pod = template["spec"]
    if pod["runtimeClassName"] != "gvisor" or pod["automountServiceAccountToken"]:
        raise ValueError("expected the token-free gVisor lab template")
    container, = pod["containers"]
    container["env"] = []
    container["resources"]["requests"] = {"cpu": "250m", "memory": "512Mi"}
    return spec


def ready(lab):
    name = lab.run
    ref = "sandboxclaim/" + name
    deadline = time.monotonic() + 420
    while time.monotonic() < deadline:
        items = lab.get(ref, "sandbox/" + name, "pod/" + name)
        claim = items["sandboxclaim", name]
        sb = items.get(("sandbox", name))
        pod = items.get(("pod", name))
        if sb and pod and any(c["type"] == "Ready" and c["status"] == "True"
                              for c in pod.get("status", {}).get("conditions", [])):
            if (uid(claim) != lab.created[ref] or not owned(sb, claim) or not owned(pod, sb)
                    or pod["metadata"]["labels"].get(LABEL) != name):
                raise RuntimeError("unexpected Pod ownership")
            return pod
        time.sleep(3)
    raise TimeoutError("test pod not ready")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    lab = Lab(args.context, prefix="output")
    print("Disposable resources", lab.run, file=sys.stderr)
    try:
        lab.setup(manifest)
        lab.create("SandboxClaim", lab.run, {"warmPoolRef": {"name": lab.run}})
        pod = ready(lab)
        image = next(c["image"] for c in pod["spec"]["initContainers"] if c["name"] == "inject")
        for probe in ("stream.py", "execute.py"):
            script = Path(__file__).with_name(probe).read_text()
            output = lab.kubectl("exec", "-i", lab.run, "-c", "sandbox", "--",
                                 "python3", "-u", "-", body=script, timeout=180)
            for line in output.splitlines():
                row = json.loads(line)
                row.update(sandboxd_version=image.rsplit(":", 1)[-1], runtime=pod["spec"]["runtimeClassName"])
                print(json.dumps(row, sort_keys=True), flush=True)
    finally:
        lab.cleanup()


if __name__ == "__main__":
    main()
