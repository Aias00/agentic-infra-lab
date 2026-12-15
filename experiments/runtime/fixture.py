"""Render temporary fixtures for both runtime arms without changing the live deployments."""
import ipaddress
from pathlib import Path
import sys
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKER = "hiroute-k8s-worker"


def render(gateway):
    ip = str(ipaddress.IPv4Address(gateway))
    fixture = (ROOT / "experiments/sandbox/fixture.yaml").read_text()
    for obj in yaml.safe_load_all(fixture.replace("GATEWAY_IP", ip)):
        if obj["kind"] == "Pod":
            # Only the load driver uses the image with the compiled gRPC client.
            driver = obj["spec"]["containers"][0]
            driver["image"] = "docker.io/library/ail-demo:agent-sandbox"
            obj["spec"]["terminationGracePeriodSeconds"] = 2
            obj["spec"]["nodeSelector"] = {"kubernetes.io/hostname": WORKER}
        yield obj
    base = (ROOT / "components/agent-sandbox/workload.yaml").read_text()
    for runtime in ("gvisor", "runc"):
        template, pool = yaml.safe_load_all(base.replace("GATEWAY_IP", ip))
        name = "ail-" + runtime
        for resource in (template, pool):
            resource["metadata"].update(name=name, namespace="ail-compare")
        spec = template["spec"]["podTemplate"]["spec"]
        spec["nodeSelector"] = {"kubernetes.io/hostname": WORKER}
        if runtime == "runc":
            del spec["runtimeClassName"]
        pool["spec"]["sandboxTemplateRef"]["name"] = name
        yield template
        yield pool


if __name__ == "__main__":
    from open_fixture import resources
    ip, run = sys.argv[1:]
    docs = [*render(ip), *resources("runc", run), *resources("gvisor", run)]
    for doc in docs:
        doc["metadata"].setdefault("labels", {})["ail.run"] = run
    print(yaml.safe_dump_all(docs, sort_keys=False))
