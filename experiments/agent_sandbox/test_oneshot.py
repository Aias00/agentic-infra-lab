"""Offline checks for success markers, replacement and deletion scope."""
from unittest import TestCase
from unittest.mock import Mock

from experiments.agent_sandbox.lab import LABEL, Lab
from experiments.agent_sandbox.oneshot import Trial


def resource(uid, owner=None):
    return {"metadata": {"uid": uid, "labels": {LABEL: "run"},
                         "ownerReferences": [{"uid": owner, "controller": True}]}}


class TrialTests(TestCase):
    def setUp(self):
        self.lab = Mock(spec=Lab)
        self.lab.run = "run"
        self.trial = Trial(self.lab, "pod", 1)
        self.lab.created = {self.trial.ref: "c"}
        self.claim = resource("c")
        self.claim["status"] = {"conditions": [
            {"type": "Finished", "status": "True", "reason": "PodSucceeded", "lastTransitionTime": "t"},
        ]}
        self.sb = resource("s", "c")
        self.pod = resource("p1", "s")
        self.pod["status"] = {"phase": "Succeeded", "containerStatuses": [{"restartCount": 0}]}
        self.lab.get.return_value = {
            ("sandboxclaim", self.trial.name): self.claim,
            ("sandbox", self.trial.name): self.sb,
            ("pod", self.trial.name): self.pod,
        }
        self.lab.kubectl.return_value = "ran p1"

    def test_counts_each_logged_success_once(self):
        self.trial.sample()
        self.trial.sample()
        self.pod["metadata"]["uid"] = "p2"
        self.claim["status"]["conditions"] = []
        self.trial.sample()
        self.assertEqual(self.trial.executions, {"p1"})
        self.set_finished()
        self.lab.kubectl.return_value = "ran p2"
        self.trial.sample()
        self.assertEqual(self.trial.executions, {"p1", "p2"})
        self.assertEqual(self.trial.sandboxes, {"s"})

    def set_finished(self):
        self.claim["status"]["conditions"] = [
            {"type": "Finished", "status": "True", "reason": "PodSucceeded", "lastTransitionTime": "t2"},
        ]

    def test_wrong_execution_marker_is_not_success(self):
        self.lab.kubectl.return_value = "ran unrelated"
        with self.assertRaisesRegex(RuntimeError, "marker"):
            self.trial.sample()
        self.assertFalse(self.trial.executions)

    def test_unrelated_pod_is_not_a_target(self):
        self.pod["metadata"]["ownerReferences"][0]["uid"] = "other"
        self.assertIsNone(self.trial.sample())
        self.lab.kubectl.assert_not_called()

    def test_replacement_before_delete_aborts(self):
        children = self.trial.sample()
        self.lab.get.return_value = {("pod", self.trial.name): resource("new", "s")}
        self.lab.kubectl.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.trial.start(children)
        self.lab.kubectl.assert_not_called()
