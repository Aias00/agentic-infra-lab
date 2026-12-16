"""Offline checks of request identity, ambiguity, cleanup and recorded outcomes."""
import io
import json
import unittest
from unittest.mock import Mock, patch

import httpx

from experiments.retry.create import Operation, operation, run_creates
from experiments.retry.summarize import RECORD, read, summarize


class CreateTests(unittest.TestCase):
    def setUp(self):
        self.client = httpx.Client(base_url="http://sandbox", headers={"OPEN-SANDBOX-API-KEY": "test"},
                                   transport=httpx.MockTransport(self.handle), trust_env=False)
        self.addCleanup(self.client.close)
        self.items = []
        self.deletes = []

    def handle(self, req):
        if req.method == "DELETE":
            self.deletes.append(req.url.path)
            self.items.clear()
            return httpx.Response(204)
        return httpx.Response(200, json={"items": self.items})

    def test_replay_keeps_request_id_and_body(self):
        op = Operation(self.client, "test", "run")
        self.items = [{"id": "first", "metadata": op.labels}]
        with patch("http.client.HTTPConnection") as constructor, patch("select.select", return_value=([], [], [])):
            conn = constructor.return_value
            conn.getresponse.return_value = io.BytesIO(b'{"id":"second"}')
            conn.getresponse.return_value.status = 202
            self.assertEqual(op.disconnect(), "first")
            conn.close.assert_called_once()
            self.assertEqual(op.create(), "second")
            first, second = conn.request.call_args_list
            self.assertEqual(first, second)
            self.assertEqual(first.args[:2], ("POST", "/sandboxes"))
            self.assertEqual(first.args[3]["X-Request-ID"], op.key)
            self.assertEqual(json.loads(first.args[2])["metadata"], op.labels)

    def test_lookup_waits_for_visibility_but_never_creates(self):
        op = Operation(self.client, "test", "run")
        with patch.object(op, "lookup", side_effect=[[], [{"id": "original"}]]), patch("time.sleep"):
            self.assertEqual(op.resolve(), "original")
        with self.assertRaises(TimeoutError):
            op.resolve(timeout=0)
        self.assertEqual(op.posts, 0)

    def test_ambiguous_and_foreign_matches_are_rejected(self):
        op = Operation(self.client, "test", "run")
        self.items = [{"id": n, "metadata": op.labels} for n in ("a", "b")]
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            op.resolve()
        self.items[1]["metadata"] = {"ail.run": "unrelated"}
        with self.assertRaisesRegex(RuntimeError, "outside"):
            op.cleanup()
        self.assertFalse(self.deletes)

    def test_cleanup_after_body_fails(self):
        with self.assertRaisesRegex(ValueError, "stop"):
            with operation(self.client, "test", "run") as op:
                self.items = [{"id": "owned", "metadata": op.labels}]
                raise ValueError("stop")
        self.assertEqual(self.deletes, ["/sandboxes/owned"])

    def test_reject_disconnect_if_http_reply_already_available(self):
        op = Operation(self.client, "test", "run")
        conn = Mock()
        self.items = [{"id": "first", "metadata": op.labels}]
        with patch.object(op, "send", return_value=conn), patch("select.select", return_value=([conn.sock], [], [])):
            with self.assertRaisesRegex(RuntimeError, "already readable"):
                op.disconnect()
        conn.close.assert_called_once()

    def test_lookup_arm_resolves_again_after_disconnect(self):
        events = []
        with patch("experiments.retry.create.operation") as factory:
            op = factory.return_value.__enter__.return_value
            op.disconnect.return_value = op.resolve.return_value = "first"
            op.create.return_value = "second"
            op.lookup.side_effect = [[{"id": "first"}, {"id": "second"}], [{"id": "first"}]]
            run_creates(self.client, "test", "run", 1, lambda **row: events.append(row))
        op.resolve.assert_called_once()
        op.create.assert_called_once()
        self.assertEqual([row["ready_sandboxes"] for row in events], [2, 1])


class EvidenceTests(unittest.TestCase):
    def test_observations(self):
        d = summarize(read(RECORD))
        self.assertEqual(d["create"]["replay"]["ready"], 8)
        self.assertEqual(d["create"]["lookup"]["reused"], 4)
        for case in ("normal", "before_send"):
            for arm in ("app", "conservative"):
                self.assertEqual(d["command"][case][arm]["writes"], 4)
                self.assertEqual(d["command"][case][arm]["exit_zero"], 4)
        truncated = d["command"]["truncated"]
        self.assertEqual(truncated["app"]["writes"], 8)
        self.assertEqual(truncated["app"]["exit_zero"], 4)
        self.assertEqual(truncated["conservative"]["writes"], 4)
        self.assertEqual(truncated["conservative"]["outcomes"], {"uncertain": 4})

    def test_reject_bad_evidence(self):
        for change in (lambda rows: rows.pop(2), lambda rows: rows[1].update(cut=True),
                       lambda rows: rows[1].update(sends=2), lambda rows: rows[1].update(status="uncertain"),
                       lambda rows: rows[-2].update(remaining=1), lambda rows: rows[-2].update(original_reused=True)):
            rows = read(RECORD)
            change(rows)
            with self.assertRaises(ValueError):
                summarize(rows)
