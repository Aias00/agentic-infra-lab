"""Run paired harness trials on the existing Kind lab. Requires explicit live opt-in."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

from experiments.mcp import run as lab

HERE = Path(__file__).resolve().parent


def run(rounds):
    with tempfile.NamedTemporaryFile() as config, ExitStack() as stack:
        os.environ.update(KUBECONFIG=config.name, DOCKER_CONTEXT="colima-hiroute-k8s",
                          KIND_EXPERIMENTAL_PROVIDER="docker")
        subprocess.run(["kind", "get", "kubeconfig", "--name", "hiroute-k8s"], stdout=config, check=True)
        config.flush()
        if lab.kubectl("config", "current-context") != "kind-hiroute-k8s":
            raise RuntimeError("Unexpected context")
        port = lab.kubectl("-n", "release-demo", "get", "deploy/checkout", "-o",
                           "jsonpath={.spec.template.spec.containers[0].readinessProbe.httpGet.port}")
        if port != "8081":
            raise RuntimeError("Expected the broken checkout fixture. No changes made.")
        grants = {key: secrets.token_urlsafe(32) for key in
                  ("AB_AGENT", "AB_OPERATOR", "PHOTO_AGENT", "PHOTO_OPERATOR", "READER_AGENT")}
        args = argparse.Namespace(higress=None, demos=rounds, rpc=0)
        for ns in ("release-demo", "demo"):
            for obj in lab.fixture(ns, grants, args):
                if ns == "demo" and obj["kind"] == "ConfigMap":
                    obj["data"]["client.py"] = (HERE / "client.py").read_text()
                    del obj["data"]["measure.py"]
                if ns == "demo" and obj["kind"] == "Pod":
                    obj["spec"]["containers"][0]["image"] = "docker.io/library/ail-demo:pi-opensandbox"
                lab.deploy(stack, obj)
            lab.kubectl("-n", ns, "wait", "--for=condition=Ready", "pod/" + lab.NAME, "--timeout=45s")
        for obj in lab.routes(grants):
            lab.deploy(stack, obj)
        time.sleep(5)
        lab.kubectl("-n", "demo", "exec", lab.NAME, "--", "touch", "/tmp/mcp-start")
        count = 0
        while True:
            status = lab.kubectl("-n", "demo", "get", "pod", lab.NAME, "-o", "jsonpath={.status.phase}")
            lines = [line[7:] for line in lab.kubectl("-n", "demo", "logs", lab.NAME).splitlines()
                     if line.startswith("RESULT ")]
            for line in lines[count:]:
                print(json.dumps(json.loads(line)), flush=True)
            count = len(lines)
            if status in ("Succeeded", "Failed"):
                if status != "Succeeded" or count != 1 + 4 * rounds:
                    raise SystemExit("Incomplete harness comparison")
                return
            time.sleep(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True,
                        help="Send synthetic tasks and checkout evidence to the configured model. Charges may apply.")
    parser.add_argument("--rounds", required=True, type=int, choices=range(1, 7))
    run(parser.parse_args().rounds)
