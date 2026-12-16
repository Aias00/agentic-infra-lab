"""Compare resubmission with a bounded metadata lookup after losing a create response."""
from contextlib import contextmanager
import http.client
import json
import secrets
import select
import time
from urllib.parse import urlencode


def wait_for(read, timeout):
    deadline = time.monotonic() + timeout
    while True:
        value = read()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError("Observation deadline reached")
        time.sleep(.2)


def unique(items):
    if len(items) > 1:
        raise RuntimeError("Ambiguous operation: several sandboxes match")
    return items[0]["id"] if items else None


class Operation:
    """One logical operation. The body, request ID and lookup labels never change."""

    def __init__(self, client, image, run):
        self.client = client
        self.key = secrets.token_hex(16)
        self.labels = {"ail.run": run, "ail.op": self.key}
        self.body = json.dumps({
            "image": {"uri": image}, "entrypoint": ["sleep", "900"], "timeout": 900,
            "resourceLimits": {"cpu": "250m", "memory": "256Mi"}, "metadata": self.labels,
        }).encode()
        self.posts = 0

    def send(self):
        # Separate connection so the first reply can be discarded without affecting reads.
        url = self.client.base_url
        conn = http.client.HTTPConnection(url.host, url.port, timeout=330)
        headers = {"Content-Type": "application/json", "X-Request-ID": self.key,
                   "OPEN-SANDBOX-API-KEY": self.client.headers["OPEN-SANDBOX-API-KEY"]}
        self.posts += 1
        try:
            conn.request("POST", "/sandboxes", self.body, headers)
            return conn
        except BaseException:
            conn.close()
            raise

    def create(self):
        conn = self.send()
        try:
            response = conn.getresponse()
            if response.status != 202:
                raise RuntimeError(f"Unexpected create status {response.status}")
            return json.load(response)["id"]
        finally:
            conn.close()

    def lookup(self):
        result = self.client.get("/sandboxes", params={"metadata": urlencode(self.labels)}).raise_for_status().json()
        items = result["items"]
        for item in items:
            if any(item["metadata"].get(k) != v for k, v in self.labels.items()):
                raise RuntimeError("Unexpected sandbox outside the experiment")
        return items

    def resolve(self, timeout=30):
        # A temporary empty list is not proof the server did nothing.
        return wait_for(lambda: unique(self.lookup()), timeout)

    def disconnect(self):
        conn = self.send()
        try:
            original = self.resolve()
            if select.select([conn.sock], [], [], 0)[0]:
                raise RuntimeError("Response already readable before disconnection")
            return original
        finally:
            conn.close()

    def ready(self, sid):
        def ping():
            state = self.client.get(f"/sandboxes/{sid}").raise_for_status().json()["status"]["state"]
            return state == "Running" and self.client.get(f"/sandboxes/{sid}/proxy/44772/ping").status_code == 200
        wait_for(ping, 320)

    def cleanup(self):
        for item in self.lookup():
            response = self.client.delete("/sandboxes/" + item["id"])
            if response.status_code not in (204, 404):
                raise RuntimeError(f"Unexpected delete status {response.status_code}")
        wait_for(lambda: not self.lookup(), 45)


@contextmanager
def operation(client, image, run):
    op = Operation(client, image, run)
    if op.lookup():
        raise RuntimeError("Operation already exists")
    try:
        yield op
    finally:
        op.cleanup()


def run_creates(client, image, run, rounds, emit):
    for index in range(rounds):
        order = ("replay", "lookup") if index % 2 == 0 else ("lookup", "replay")
        for position, arm in enumerate(order):
            with operation(client, image, run) as op:
                original = op.disconnect()
                started = time.monotonic()
                selected = op.create() if arm == "replay" else op.resolve()
                op.ready(selected)
                recovered_ms = round((time.monotonic() - started) * 1000)
                # Independent observations: include the first allocation even if the caller lost it.
                ids = {original, selected}
                for sid in ids - {selected}:
                    op.ready(sid)
                if {item["id"] for item in op.lookup()} != ids:
                    raise RuntimeError("Allocation count did not settle")
            emit(kind="create", index=index, position=position, arm=arm, posts=op.posts,
                 closed_before_response=True, original_reused=selected == original,
                 ready_sandboxes=len(ids), recovered_ms=recovered_ms, remaining=0)
