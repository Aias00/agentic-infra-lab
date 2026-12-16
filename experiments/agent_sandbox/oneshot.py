"""Observe completed SandboxClaims after removal of one owned child (#2522)."""
import argparse
import json
import sys
import time

from .lab import LABEL, Lab, owned, uid

CASES = ("control", "pod", "sandbox")


def status(claim):
    return {c["type"]: (c["status"], c["reason"], c["lastTransitionTime"])
            for c in claim.get("status", {}).get("conditions", [])
            if c["type"] in ("Finished", "Ready")}


def manifest(source, run):
    pod = source["spec"]["podTemplate"]["spec"]
    image = next(c["image"] for c in pod["containers"] if c["name"] == "sandbox")
    if pod["runtimeClassName"] != "gvisor":
        raise ValueError("expected gVisor lab template")
    return {"networkPolicyManagement": "Unmanaged", "podTemplate": {
        "metadata": {"labels": {LABEL: run}},
        "spec": {
            "runtimeClassName": "gvisor", "nodeSelector": pod.get("nodeSelector", {}),
            "automountServiceAccountToken": False, "restartPolicy": "Never",
            "activeDeadlineSeconds": 120,
            "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001},
            "containers": [{
                "name": "task", "image": image,
                "command": ["sh", "-ec", 'echo "ran $POD_UID"; sleep 12'],
                "env": [{"name": "POD_UID", "valueFrom": {"fieldRef": {"fieldPath": "metadata.uid"}}}],
                "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                "resources": {"requests": {"cpu": "125m", "memory": "128Mi"},
                              "limits": {"cpu": "250m", "memory": "256Mi"}},
            }],
        }}}


class Trial:
    def __init__(self, lab, case, number):
        self.lab = lab
        self.name = f"{lab.run}-{number}-{case}"
        self.ref = "sandboxclaim/" + self.name
        self.case = case
        self.pods = set()
        self.sandboxes = set()
        self.executions = set()
        self.transitions = []
        self.started = None
        self.lab.create("SandboxClaim", self.name, {
            "warmPoolRef": {"name": lab.run},
            "lifecycle": {"ttlSecondsAfterFinished": 1800, "shutdownPolicy": "Retain"},
        })

    def sample(self):
        objects = self.lab.get(self.ref, "sandbox/" + self.name, "pod/" + self.name)
        claim = objects["sandboxclaim", self.name]
        if uid(claim) != self.lab.created[self.ref]:
            raise RuntimeError("claim changed")
        conditions = status(claim)
        if not self.transitions or self.transitions[-1] != conditions:
            self.transitions.append(conditions)
        sb = objects.get(("sandbox", self.name))
        pod = objects.get(("pod", self.name))
        if not sb or not owned(sb, claim):
            return None
        self.sandboxes.add(uid(sb))
        if not pod or not owned(pod, sb) or pod["metadata"]["labels"].get(LABEL) != self.lab.run:
            return None
        self.pods.add(uid(pod))
        if pod["status"]["phase"] == "Failed":
            raise RuntimeError("task failed")
        if pod["status"]["phase"] != "Succeeded" or conditions.get("Finished", ())[:2] != ("True", "PodSucceeded"):
            return None
        if uid(pod) not in self.executions:
            log = self.lab.kubectl("logs", self.name, "-c", "task")
            if log != "ran " + uid(pod) or pod["status"]["containerStatuses"][0]["restartCount"]:
                raise RuntimeError("expected one execution marker per successful pod")
            self.executions.add(uid(pod))
        return sb, pod

    def start(self, initial):
        if len(self.executions) != 1:
            raise RuntimeError("unstable baseline")
        self.transitions = self.transitions[-1:]
        if self.case != "control":
            target = self.case + "/" + self.name
            current = self.lab.get(target)[self.case, self.name]
            if uid(current) != uid(initial[1 if self.case == "pod" else 0]):
                raise RuntimeError("child changed before deletion")
            self.lab.kubectl("delete", target, "--wait=false")
        self.started = time.monotonic()

    def result(self):
        return dict(case=self.case, observed_s=round(time.monotonic() - self.started, 2),
                    distinct_sandboxes=len(self.sandboxes), distinct_pods=len(self.pods),
                    successful_pods_with_marker=len(self.executions), conditions=self.transitions)


def run_round(lab, number):
    trials = [Trial(lab, case, number) for case in CASES]
    deadline = time.monotonic() + 420
    while True:
        initial = [t.sample() for t in trials]
        if all(initial):
            break
        if time.monotonic() > deadline:
            raise TimeoutError("expected three successful tasks with Finished=True")
        time.sleep(3)
    for trial, children in zip(trials, initial):
        trial.start(children)
    print("Observing round", number, file=sys.stderr)
    while True:
        for trial in trials:
            trial.sample()
        if time.monotonic() - trials[-1].started >= 60:
            break
        time.sleep(1)
    return [t.result() for t in trials]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--context", required=True)
    parser.add_argument("--rounds", type=int, choices=range(1, 5), default=3)
    args = parser.parse_args()
    lab = Lab(args.context)
    image = lab.kubectl("get", "deployment/agent-sandbox-controller",
                        "-o", "jsonpath={.spec.template.spec.containers[0].image}", namespace="agent-sandbox-system")
    version = image.split("/")[-1]
    print("Disposable resources", lab.run, file=sys.stderr)
    try:
        lab.setup(manifest)
        for number in range(1, args.rounds + 1):
            for row in run_round(lab, number):
                print(json.dumps(dict(controller=version, round=number, **row)), flush=True)
    finally:
        lab.cleanup()


if __name__ == "__main__":
    main()
