"""One request path per sample from a single Kubernetes client Pod."""
import hashlib
import http.client
import io
import json
import socket
import ssl
import sys
import time
from pathlib import Path
from PIL import Image

CERTS = Path("/run/router-client")
ROUTER = "atenet-router.ate-system.svc"
DATA = bytes(range(256)) * 4096
SHA = hashlib.sha256(DATA).hexdigest()
card = io.BytesIO()
Image.new("RGB", (2048, 1536), (17, 100, 222)).save(card, "JPEG")


def ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def connect(manager, identifier):
    if manager == "open":
        conn = http.client.HTTPConnection("opensandbox-server.opensandbox-system.svc", 80, timeout=30)
        return conn, f"/sandboxes/{identifier}/proxy/8080", {"OPEN-SANDBOX-API-KEY": Path("/run/osb/api-key").read_text()}
    ctx = ssl.create_default_context(cafile=str(CERTS / "router-ca.pem"))
    ctx.load_cert_chain(str(CERTS / "credential-bundle.pem"))
    # The documented router interface is an HTTP CONNECT tunnel over mTLS.
    conn = http.client.HTTPConnection("actor-upstream", 8080, timeout=30)
    conn.set_tunnel("actor-upstream", 8080, headers={"ate-target-actor": "ail-runtime/" + identifier})
    conn.sock = ctx.wrap_socket(socket.create_connection((ROUTER, 8444), timeout=30), server_hostname=ROUTER)
    conn._tunnel()
    return conn, "", {}


def serve(manager, identifier, mode):
    start = time.perf_counter()
    conn, prefix, headers = connect(manager, identifier)

    def call(path, payload=None, *, binary=False):
        began = time.perf_counter()
        conn.request("POST" if payload is not None else "GET", prefix + path, body=payload, headers=headers)
        response = conn.getresponse()
        content = response.read()
        elapsed = ms(began)
        if response.status != 200:
            raise RuntimeError(f"{path} HTTP {response.status}")
        return (content if binary else json.loads(content)), elapsed

    try:
        for attempt in range(60):
            try:
                state, _ = call("/state")
                break
            except RuntimeError as exc:
                if manager != "open" or str(exc) not in ("/state HTTP 502", "/state HTTP 503") or attempt == 59:
                    raise
                time.sleep(.05)
        row = dict(first_http_ms=ms(start), readiness_retries=attempt, **state)
        assert state["uid"] == 10001 and "gvisor" in state["kernel"]
        if mode == "resume":
            assert state["counter"] == 3 and state["sha256"] == SHA, state
            return row
        assert state["counter"] == 1 and state["sha256"] is None, state
        print("first", flush=True)
        row["request_ms"], row["exec_ms"] = [], []
        for _ in range(5):
            result, elapsed = call("/python")
            assert result["uid"] == 10001
            row["request_ms"].append(elapsed)
            row["exec_ms"].append(round(result["exec_ms"], 3))
        result, row["put_ms"] = call("/file", DATA)
        data, row["get_ms"] = call("/file", binary=True)
        assert result["sha256"] == SHA and data == DATA
        photo, row["normalize_ms"] = call("/photo", card.getvalue(), binary=True)
        with Image.open(io.BytesIO(photo)) as img:
            assert img.format == "JPEG" and img.size == (1536, 1152)
            img.verify()
        row["jpeg_sha256"] = hashlib.sha256(photo).hexdigest()
        assert call("/exit")[0]["exit"] == 17
        final, _ = call("/state")
        assert final["counter"] == 2 and final["sha256"] == SHA
        row.update(recovered=True, bytes_verified=len(data))
        return row
    finally:
        conn.close()


if __name__ == "__main__":
    print("ready", flush=True)
    print(json.dumps(serve(sys.argv[1], input().strip(), sys.argv[2])))
