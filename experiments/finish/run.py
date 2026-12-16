"""Run the Pi finish experiment on an existing lab with HiRoute and OpenSandbox."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import secrets
import sys
import time

from experiments.mcp import run as lab

HERE = Path(__file__).resolve().parent


def fixtures(rounds, delay, app):
    grants = {key: secrets.token_urlsafe(32) for key in ("AB_AGENT", "AB_OPERATOR", "PHOTO_AGENT", "PHOTO_OPERATOR")}
    args = argparse.Namespace(higress=None, demos=rounds, rpc=0)
    for obj in lab.fixture("demo", grants, args):
        if obj["kind"] == "ConfigMap":
            obj["data"] = {"servers.py": obj["data"]["servers.py"], "client.py": (HERE / "client.py").read_text()}
        if obj["kind"] == "Pod":
            pod = obj["spec"]
            del pod["nodeSelector"]
            pod["activeDeadlineSeconds"] = 600 + rounds * 600
            container = pod["containers"][0]
            container.update(image=app["containers"][0]["image"], imagePullPolicy="IfNotPresent")
            # Reuse the deployed OpenSandbox client timeouts, including GKE node startup.
            for vol in app["volumes"]:
                if vol["name"] == "gke-sdk":
                    pod["volumes"].append(vol)
                    container["volumeMounts"].extend(
                        m for m in app["containers"][0]["volumeMounts"] if m["name"] == "gke-sdk")
            values = {"AIL_HARNESS": "pi", "AIL_SANDBOX_IMAGE": container["image"], "EDIT_DELAY_MS": str(delay)}
            container["env"].extend({"name": k, "value": v} for k, v in values.items())
        yield obj
    for obj in lab.routes(grants):
        yield obj
        if obj["kind"] == "HTTPRoute":  # Only the photo fixture, no release reader.
            break


def run(context, rounds, delay):
    if lab.kubectl("config", "current-context") != context:
        raise RuntimeError("Unexpected Kubernetes context")
    app = json.loads(lab.kubectl("-n", "demo", "get", "deploy/demo-app", "-o", "json"))["spec"]["template"]["spec"]
    print("Temporary fixture:", lab.NAME, file=sys.stderr, flush=True)
    with ExitStack() as stack:
        for obj in fixtures(rounds, delay, app):
            lab.deploy(stack, obj)
        pod = "pod/" + lab.NAME
        lab.kubectl("-n", "demo", "wait", "--for=condition=Ready", pod, "--timeout=40s")
        lab.kubectl("-n", "demo", "exec", pod, "--", "touch", "/tmp/mcp-start")
        count = 0
        while True:
            phase = lab.kubectl("-n", "demo", "get", pod, "-o", "jsonpath={.status.phase}")
            lines = [line[7:] for line in lab.kubectl("-n", "demo", "logs", pod).splitlines()
                     if line.startswith("RESULT ")]
            for line in lines[count:]:
                print(line, flush=True)
            count = len(lines)
            if phase in ("Succeeded", "Failed"):
                if phase != "Succeeded" or count != 1 + 2 * rounds:
                    raise SystemExit("Incomplete experiment")
                return
            time.sleep(6)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True,
                        help="Send synthetic prompts to the configured HiRoute text model. Charges may apply.")
    parser.add_argument("--context", required=True)
    parser.add_argument("--rounds", type=int, choices=range(1, 7), default=4)
    parser.add_argument("--delay-ms", type=int, default=38318)
    args = parser.parse_args()
    if not 0 <= args.delay_ms <= 90000:
        parser.error("delay must be between 0 and 90000 ms")
    run(args.context, args.rounds, args.delay_ms)
