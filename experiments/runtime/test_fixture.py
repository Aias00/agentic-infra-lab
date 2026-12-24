"""Check the Kind runner's generated resources offline with PyYAML."""
from pathlib import Path
import tomllib
import unittest

import yaml

from experiments.runtime import prepare


class FixtureTest(unittest.TestCase):
    def setUp(self):
        versions = yaml.safe_load((Path(__file__).resolve().parents[2] / "versions.yaml").read_text())
        docs = prepare.render("10.96.0.8", "rt-test", "worker-a", "worker-b", versions)
        self.objects = {(o["kind"], o["metadata"]["namespace"], o["metadata"]["name"]): o for o in docs}
        self.assertEqual(len(docs), len(self.objects))
        for obj in docs:
            self.assertEqual(obj["metadata"]["labels"]["ail.run"], "rt-test")
            self.assertNotIn(obj["kind"], {"Namespace", "Secret", "ClusterRole", "ClusterRoleBinding"})

    def test_runtime_arms(self):
        for runtime in ("runc", "gvisor"):
            name = "ail-" + runtime
            pool = self.objects["SandboxWarmPool", "ail-compare", name]["spec"]
            self.assertEqual(pool, {"replicas": 0, "sandboxTemplateRef": {"name": name}})
            template = self.objects["SandboxTemplate", "ail-compare", name]["spec"]["podTemplate"]["spec"]
            self.assertEqual(template.get("runtimeClassName"), "gvisor" if runtime == "gvisor" else None)
            self.assertFalse(template["automountServiceAccountToken"])
            self.assertEqual(template["containers"][0]["env"][0]["value"], "http://10.96.0.8:3128")
            server = "ail-runtime-" + runtime
            config = self.objects["ConfigMap", "opensandbox-system", server]["data"]
            workload = yaml.safe_load(config["runtime-template.yaml"])["spec"]["template"]["spec"]
            self.assertFalse(workload["automountServiceAccountToken"])
            self.assertEqual(workload["nodeSelector"]["kubernetes.io/hostname"], "worker-a")
            settings = tomllib.loads(config["config.toml"])
            self.assertEqual(settings.get("secure_runtime", {}).get("k8s_runtime_class"),
                             "gvisor" if runtime == "gvisor" else None)
            pod = self.objects["Deployment", "opensandbox-system", server]["spec"]["template"]["spec"]
            self.assertEqual(pod["nodeSelector"]["kubernetes.io/hostname"], "worker-b")
            self.assertEqual(pod["volumes"][0]["configMap"]["name"], server)

    def test_only_comparison_pools_can_be_scaled(self):
        rules = self.objects["Role", "ail-compare", "ail-compare"]["rules"]
        patches = [rule for rule in rules if "patch" in rule["verbs"]]
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0]["resources"], ["sandboxwarmpools"])
        self.assertCountEqual(patches[0]["resourceNames"], ["ail-runc", "ail-gvisor"])
