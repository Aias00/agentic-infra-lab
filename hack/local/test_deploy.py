#!/usr/bin/env python3
"""What the deploy step copies into the demo application's Secret. No cluster: a Cluster that keeps
its Secrets in memory.

  python3 -m unittest hack/local/test_deploy.py
"""
import base64
import json
import os
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True     # hack/__pycache__ holds a tracked file that imports would rewrite
import deploy  # noqa: E402
import kind_hiroute  # noqa: E402
import yaml  # noqa: E402

AGENT = json.dumps({"key": "the-agent-key", "metadata": {"role": "agent"}})
OPERATOR = json.dumps({"key": "the-operator-key", "metadata": {"role": "operator"}})
SANDBOX = "the-opensandbox-key"


class MemoryCluster(deploy.Cluster):
    """deploy.Cluster with the Secrets kept in a dict; values are plain text here."""

    def __init__(self, secrets):
        super().__init__("not-run")
        self.secrets = {namespace: dict(entries) for namespace, entries in secrets.items()}
        self.written = []
        self.commands = []

    def run(self, *args, stdin=None, check=True):
        self.commands.append(args)
        if args[0] == "-n" and args[2:4] == ("get", "secret"):
            namespace, name = args[1], args[4]
            entries = self.secrets.get(namespace, {}).get(name)
            if entries is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="NotFound")
            return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
                {"data": {key: base64.b64encode(value.encode()).decode() for key, value in entries.items()}}))
        if args[2:4] == ("rollout", "restart"):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {args}")

    def secret_exists(self, namespace, name):
        return name in self.secrets.get(namespace, {})

    def put_secret(self, namespace, name, data, replace=False):
        if not replace and self.secret_exists(namespace, name):
            return False
        self.secrets.setdefault(namespace, {})[name] = dict(data)
        self.written.append((namespace, name))
        return True


def cluster():
    return MemoryCluster({
        "inference": {"mcp-api-keys": {"agent": AGENT, "operator": OPERATOR}},
        "opensandbox-system": {"opensandbox-api-key": {"api-key": SANDBOX}},
        "monitoring": {"grafana-admin": {"admin-user": "admin", "admin-password": "kept"}},
        "demo": {"demo-app": {"mcp-agent": "what stood before", "image-backend": "stub"}},
    })


class ApiKey(unittest.TestCase):
    def test_the_key_field_of_an_entry(self):
        self.assertEqual(deploy.api_key(AGENT), "the-agent-key")
        self.assertEqual(deploy.api_key(OPERATOR), "the-operator-key")

    def test_nothing_else_is_an_entry(self):
        for entry in (json.dumps("a-bare-key"), json.dumps({"metadata": {"role": "agent"}}),
                      json.dumps({"key": ""}), json.dumps({"key": 42}), "not json the-bare-key"):
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as raised:
                    deploy.api_key(entry)
                # the reason is named, the content of the entry is not repeated
                self.assertNotIn("bare-key", str(raised.exception))


class DemoAppSecret(unittest.TestCase):
    def setUp(self):
        self.environment = unittest.mock.patch.dict(os.environ, {}, clear=False)
        self.environment.start()
        for name in ("IMAGE_API_KEY", "AZURE_IMAGE_ENDPOINT", "AZURE_IMAGE_DEPLOYMENT", "AZURE_IMAGE_KEY",
                     "AIL_IMAGE_BACKEND", "AIL_IMAGE_MODEL", "AIL_IMAGE_BASE_URL", "AIL_WARM",
                     "AIL_IMAGE_PIXELS", "AIL_ZHIPU_VISION_MODEL", "AIL_IMAGE_FALLBACK",
                     "AIL_AZURE_IMAGE_QUALITY", "AIL_AZURE_RACE"):
            os.environ.pop(name, None)

    def tearDown(self):
        self.environment.stop()

    def test_the_keys_alone_are_copied(self):
        cluster_ = cluster()
        deploy.ensure_secrets(cluster_, {"demo-app"})
        copied = cluster_.secrets["demo"]["demo-app"]
        self.assertEqual(copied["mcp-agent"], "the-agent-key")
        self.assertEqual(copied["mcp-operator"], "the-operator-key")
        for value in copied.values():
            self.assertNotIn("metadata", value)

    def test_the_opensandbox_key_is_copied_as_it_is(self):
        cluster_ = cluster()
        deploy.ensure_secrets(cluster_, {"demo-app"})
        self.assertEqual(cluster_.secrets["demo"]["demo-app"]["opensandbox-api-key"], SANDBOX)

    @staticmethod
    def restarts(cluster_):
        return [args for args in cluster_.commands if args[2:5] == ("rollout", "restart", "deployment/demo-app")]

    def test_a_changed_secret_restarts_the_application(self):
        cluster_ = cluster()
        deploy.ensure_secrets(cluster_, {"demo-app"})
        self.assertEqual(len(self.restarts(cluster_)), 1)
        # With nothing left to change, a second deploy restarts nothing.
        once_more = MemoryCluster(cluster_.secrets)
        deploy.ensure_secrets(once_more, {"demo-app"})
        self.assertEqual(self.restarts(once_more), [])

    def test_no_other_secret_is_touched(self):
        cluster_ = cluster()
        deploy.ensure_secrets(cluster_, {"demo-app"})
        self.assertEqual(cluster_.written, [("demo", "demo-app")])
        self.assertEqual(cluster_.secrets["inference"]["mcp-api-keys"], {"agent": AGENT, "operator": OPERATOR})
        self.assertEqual(cluster_.secrets["monitoring"]["grafana-admin"]["admin-password"], "kept")

    def test_an_entry_without_a_key_stops_before_anything_is_written(self):
        cluster_ = cluster()
        cluster_.secrets["inference"]["mcp-api-keys"]["agent"] = json.dumps({"metadata": {"role": "agent"}})
        with self.assertRaises(SystemExit) as stopped:
            deploy.ensure_secrets(cluster_, {"demo-app"})
        self.assertIn("inference/mcp-api-keys", str(stopped.exception))
        self.assertEqual(cluster_.written, [])
        self.assertEqual(cluster_.secrets["demo"]["demo-app"]["mcp-agent"], "what stood before")


class KindHiRoute(unittest.TestCase):
    def test_kueue_example_covers_gke_ephemeral_storage_requests(self):
        docs = yaml.safe_load_all((kind_hiroute.ROOT / "components/agent-sandbox/kueue.yaml").read_text())
        queue = next(doc for doc in docs if doc["kind"] == "ClusterQueue")
        resources = queue["spec"]["resourceGroups"][0]
        self.assertIn("ephemeral-storage", resources["coveredResources"])
        quotas = {resource["name"]: resource["nominalQuota"]
                  for resource in resources["flavors"][0]["resources"]}
        self.assertEqual(quotas["ephemeral-storage"], "2Gi")

    def test_kueue_only_configures_the_two_agent_clients(self):
        with unittest.mock.patch.dict(os.environ, AIL_SANDBOX_BACKEND="agent-sandbox",
                                      AIL_KUEUE_QUEUE="ail", AIL_KUEUE_WAIT_SECONDS="900"):
            for path in ("components/demo/manifests/demo-app.yaml", kind_hiroute.RELEASE):
                for doc in yaml.safe_load_all(kind_hiroute.render(path, None)):
                    if doc["kind"] != "Deployment":
                        continue
                    name = doc["metadata"]["name"]
                    env = {entry["name"]: entry for entry in doc["spec"]["template"]["spec"]["containers"][0].get("env", [])}
                    if name in kind_hiroute.MODEL_CLIENTS:
                        self.assertEqual(env["AIL_KUEUE_QUEUE"]["value"], "ail")
                        self.assertEqual(env["AIL_KUEUE_WAIT_SECONDS"]["value"], "900")
                    else:
                        self.assertNotIn("AIL_KUEUE_QUEUE", env)

    def test_kueue_pool_is_separate_from_the_existing_pool(self):
        with unittest.mock.patch.dict(os.environ, AIL_SANDBOX_BACKEND="agent-sandbox", AIL_KUEUE_QUEUE="ail"):
            docs = list(yaml.safe_load_all(kind_hiroute.sandbox_workload()))
        self.assertEqual([(d["kind"], d["metadata"]["name"]) for d in docs],
                         [("SandboxTemplate", "ail"), ("SandboxWarmPool", "ail"),
                          ("SandboxTemplate", "ail-kueue"), ("SandboxWarmPool", "ail-kueue")])
        self.assertNotIn("kueue.x-k8s.io/queue-name", docs[0]["spec"]["podTemplate"]["metadata"]["labels"])
        self.assertEqual(docs[2]["spec"]["podTemplate"]["metadata"]["labels"]["kueue.x-k8s.io/queue-name"], "ail")
        self.assertEqual(docs[3]["spec"], {"replicas": 0, "sandboxTemplateRef": {"name": "ail-kueue"}})
        with unittest.mock.patch.dict(os.environ, AIL_KUEUE_QUEUE=""):
            self.assertEqual(len(list(yaml.safe_load_all(kind_hiroute.sandbox_workload()))), 2)

    def test_kueue_empty_wait_uses_the_default(self):
        with unittest.mock.patch.dict(os.environ, AIL_SANDBOX_BACKEND="agent-sandbox",
                                      AIL_KUEUE_QUEUE="ail", AIL_KUEUE_WAIT_SECONDS=""):
            docs = yaml.safe_load_all(kind_hiroute.render("components/demo/manifests/demo-app.yaml", None))
            app = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "demo-app")
        env = {entry["name"]: entry for entry in app["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["AIL_KUEUE_WAIT_SECONDS"]["value"], "600")

    def test_kueue_selection_rejects_incompatible_configuration(self):
        for backend, queue, wait in [("opensandbox", "ail", "600"), ("agent-sandbox", "a/b", "600"),
                                     ("agent-sandbox", "ail", "0"), ("agent-sandbox", "ail", "3601")]:
            with self.subTest(backend=backend, queue=queue, wait=wait), unittest.mock.patch.dict(
                    os.environ, AIL_SANDBOX_BACKEND=backend, AIL_KUEUE_QUEUE=queue, AIL_KUEUE_WAIT_SECONDS=wait):
                with self.assertRaises(SystemExit):
                    kind_hiroute.render("components/demo/manifests/demo-app.yaml", None)

    def test_kueue_read_access_excludes_the_mcp_service(self):
        role, binding = yaml.safe_load_all((kind_hiroute.ROOT / "components/agent-sandbox/kueue-access.yaml").read_text())
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "ail-claims", "namespace": "demo"}])
        self.assertEqual(role["rules"][:2], [
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
            {"apiGroups": ["kueue.x-k8s.io"], "resources": ["workloads"], "verbs": ["list"]},
        ])

    def test_harness_images_preserve_the_model_and_sandbox_selection(self):
        for harness in ("pi", "deepseek"):
            for backend in ("opensandbox", "agent-sandbox"):
                with self.subTest(harness=harness, backend=backend), unittest.mock.patch.dict(
                        os.environ, AIL_HARNESS=harness, AIL_SANDBOX_BACKEND=backend):
                    for path in ("components/demo/manifests/demo-app.yaml", kind_hiroute.RELEASE):
                        for doc in yaml.safe_load_all(kind_hiroute.render(path, None)):
                            if doc["kind"] != "Deployment":
                                continue
                            name = doc["metadata"]["name"]
                            pod = doc["spec"]["template"]["spec"]
                            app = pod["containers"][0]
                            env = {entry["name"]: entry for entry in app.get("env", [])}
                            if name not in kind_hiroute.MODEL_CLIENTS:
                                self.assertNotIn("AIL_HARNESS", env)
                                self.assertNotIn(":pi-", app["image"])
                                continue
                            self.assertEqual(env["AIL_HARNESS"]["value"], harness)
                            self.assertEqual(env["AIL_MODEL_GATEWAY"]["value"], "hiroute")
                            self.assertEqual(env["AIL_SANDBOX_BACKEND"]["value"], backend)
                            tag = f"pi-{backend}" if harness == "pi" else (
                                "agent-sandbox" if backend == "agent-sandbox" else "dev")
                            self.assertEqual(app["image"], f"docker.io/library/ail-demo:{tag}")
                            self.assertEqual(pod["automountServiceAccountToken"], backend == "agent-sandbox")

    def test_harness_switch_renders_only_the_two_agent_clients(self):
        environment = {**os.environ, "AIL_MODEL_GATEWAY": "hiroute", "AIL_HARNESS": "pi",
                       "AIL_SANDBOX_BACKEND": "opensandbox"}
        rendered = subprocess.run([sys.executable, "-B", str(Path(kind_hiroute.__file__)), "harness"],
                                  env=environment, capture_output=True, text=True, check=True).stdout
        docs = list(yaml.safe_load_all(rendered))
        self.assertEqual({(doc["kind"], doc["metadata"]["name"]) for doc in docs},
                         {("Deployment", name) for name in kind_hiroute.MODEL_CLIENTS})
        self.assertEqual(len(docs), 2)

    def test_unknown_harness_is_rejected(self):
        with unittest.mock.patch.dict(os.environ, AIL_HARNESS="unknown"):
            with self.assertRaises(SystemExit):
                kind_hiroute.render("components/demo/manifests/demo-app.yaml", None)

    def test_external_route_and_demos(self):
        model = "gpt-test"
        selected = kind_hiroute.Route(model)
        gateway = kind_hiroute.render("profiles/local/manifests/gateway.yaml", selected)
        routes = {r["metadata"]["name"]: r["spec"] for r in yaml.safe_load_all(gateway)
                  if r["kind"] == "AgentgatewayModel"}
        self.assertEqual(set(routes), {"lab-model", "image-edit"})
        route = routes["lab-model"]
        self.assertEqual(route["match"], {"model": model})
        self.assertEqual(route["baseURL"], "http://hiroute-gateway.hiroute-validation.svc.cluster.local:8317/v1")
        self.assertEqual(route["policies"]["auth"], {"secretRef": {"name": "hiroute-api"}})
        self.assertEqual(routes["image-edit"]["match"], {"model": "image-edit"})
        for path, target in (("components/demo/manifests/demo-app.yaml", "demo-app"),
                             (kind_hiroute.RELEASE, "release-console")):
            text = kind_hiroute.render(path, selected, keep_checkout=True)
            self.assertNotIn("cp-0", text)
            self.assertNotIn("hiroute-api", text)
            pods = {obj["metadata"]["name"]: obj["spec"]["template"]["spec"]
                    for obj in yaml.safe_load_all(text) if obj["kind"] == "Deployment"}
            self.assertNotIn("checkout", pods)
            env = pods[target]["containers"][0]["env"]
            self.assertEqual([e["value"] for e in env if e["name"] == "AIL_MODEL"], [model])

    def test_direct_hiroute_only_mounts_in_model_clients(self):
        with unittest.mock.patch.dict(os.environ, AIL_MODEL_GATEWAY="hiroute"):
            route = kind_hiroute.route()
            self.assertIsNone(route)
            rendered = kind_hiroute.render("profiles/local/manifests/gateway.yaml", route)
            self.assertNotIn("lab-model", rendered)
            self.assertIn("inference-gateway", rendered)
            for path in ("components/demo/manifests/demo-app.yaml", kind_hiroute.RELEASE):
                for obj in yaml.safe_load_all(kind_hiroute.render(path, route)):
                    if obj["kind"] != "Deployment":
                        continue
                    if obj["metadata"]["name"] not in ("demo-app", "release-console"):
                        self.assertNotIn(kind_hiroute.DIRECT_SECRET, str(obj))
                        continue
                    pod = obj["spec"]["template"]["spec"]
                    app = pod["containers"][0]
                    env = {e["name"]: e for e in app["env"]}
                    self.assertEqual(env["AIL_MODEL_GATEWAY"]["value"], "hiroute")
                    self.assertEqual(env["AIL_MODEL"]["valueFrom"]["secretKeyRef"]["key"], "model")
                    self.assertIn({"name": "hiroute", "mountPath": "/var/run/ail-hiroute", "readOnly": True},
                                  app["volumeMounts"])
                    self.assertIn({"name": "hiroute", "secret": {"secretName": kind_hiroute.DIRECT_SECRET}},
                                  pod["volumes"])

    def test_shared_gateway_limits_ingress(self):
        docs = yaml.safe_load_all(kind_hiroute.render("profiles/local/manifests/gateway.yaml",
                                                     kind_hiroute.Route("test")))
        policy = next(d for d in docs if d["kind"] == "NetworkPolicy")
        self.assertEqual(policy["metadata"]["namespace"], "inference")
        spec = policy["spec"]
        self.assertEqual(spec["podSelector"]["matchLabels"]["gateway.networking.k8s.io/gateway-name"],
                         "inference-gateway")
        allowed = {}
        for rule in spec["ingress"]:
            for peer in rule["from"]:
                ns = peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
                allowed[ns] = [entry["port"] for entry in rule.get("ports", [])]
        self.assertEqual(allowed, {"demo": [], "opensandbox": [3128], "monitoring": ["metrics"]})

    def test_sandbox_switch_is_scoped_to_the_control_clients(self):
        for backend in ("opensandbox", "agent-sandbox"):
            with unittest.mock.patch.dict(os.environ, AIL_SANDBOX_BACKEND=backend):
                selected = kind_hiroute.Route("test-model")
                for path in ("components/demo/manifests/demo-app.yaml", kind_hiroute.RELEASE):
                    for doc in yaml.safe_load_all(kind_hiroute.render(path, selected)):
                        if doc["kind"] != "Deployment":
                            continue
                        name = doc["metadata"]["name"]
                        pod = doc["spec"]["template"]["spec"]
                        app = pod["containers"][0]
                        env = {e["name"]: e for e in app.get("env", [])}
                        if name not in kind_hiroute.CLIENTS:
                            self.assertNotIn("AIL_SANDBOX_BACKEND", env)
                            continue
                        self.assertEqual(env["AIL_SANDBOX_BACKEND"]["value"], backend)
                        self.assertEqual(pod["automountServiceAccountToken"], backend == "agent-sandbox")
                        if backend == "agent-sandbox":
                            self.assertNotIn("OPEN_SANDBOX_API_KEY", env)
                            self.assertNotIn("AIL_OPENSANDBOX_API_KEY", env)
                            self.assertTrue(app["image"].endswith(":agent-sandbox"))
                            if name == "opensandbox-mcp":
                                self.assertEqual(pod["serviceAccountName"], "ail-claim-reader")
                                self.assertIn("ail_demo.k8s_mcp", app["command"])
                        else:
                            self.assertEqual(pod["serviceAccountName"], "default")
                            self.assertTrue(app["image"].endswith(":dev"))

    def test_model_must_be_explicit(self):
        for model in ("", "*", "qwen3-4b", "image-edit", "bad model"):
            with self.subTest(model=model), unittest.mock.patch.dict(os.environ, AIL_MODEL=model):
                with self.assertRaises(SystemExit):
                    kind_hiroute.route()

    def test_external_override_is_bound_to_its_endpoint(self):
        conf = unittest.mock.Mock()
        conf.read_text.return_value = json.dumps({"model": "group/example", "baseURL": "https://example.org/v1/"})
        with unittest.mock.patch.object(kind_hiroute, "CONFIG", conf), unittest.mock.patch.dict(os.environ, {}, clear=True):
            selected = kind_hiroute.route()
            self.assertEqual(selected.model, "group/example")
            self.assertEqual(selected.base_url, "https://example.org/v1")
            route = kind_hiroute.render("profiles/local/manifests/gateway.yaml", selected)
            self.assertIn(selected.secret, route)
            self.assertNotIn("hiroute-api", route)
            self.assertNotEqual(selected.secret, kind_hiroute.Route("group/example", "https://other.example/v1").secret)
            os.environ["AIL_MODEL"] = "alternate"
            self.assertEqual(kind_hiroute.route().secret, "hiroute-api")
        for url in ("http://unsafe.example/v1", "https://user@example.org", "https://example.org/?key=test"):
            with self.assertRaises(SystemExit):
                kind_hiroute.Route("group/example", url)

    def test_shared_cluster_never_forces_apply(self):
        for shared in (True, False):
            client = deploy.Cluster("unused", shared=shared)
            with unittest.mock.patch.object(client, "run") as run:
                client.apply("kind: Namespace\nmetadata: {name: demo}")
                self.assertEqual("--force-conflicts" in run.call_args.args, not shared)


if __name__ == "__main__":
    unittest.main()
