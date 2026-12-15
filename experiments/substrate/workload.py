"""A fixed synthetic workload. No shell, supplied paths, uploaded code or network destinations."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path("/work")
PAYLOAD = ROOT / "payload"
counter = 0


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def reply(self, obj):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "application/octet-stream" if isinstance(obj, bytes) else "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        global counter
        if self.path == "/readyz":
            return self.reply({"ok": True})
        if self.path == "/state":
            counter += 1
            return self.reply({"counter": counter, "uid": os.getuid(), "kernel": os.uname().release,
                               "sha256": hashlib.sha256(PAYLOAD.read_bytes()).hexdigest() if PAYLOAD.exists() else None})
        if self.path == "/python":
            started = time.perf_counter_ns()
            raw = subprocess.check_output([sys.executable, "-c", "import os;print(os.getuid())"], timeout=10)
            return self.reply({"uid": int(raw), "exec_ms": (time.perf_counter_ns() - started) / 1e6})
        if self.path == "/exit":
            return self.reply({"exit": subprocess.run([sys.executable, "-c", "raise SystemExit(17)"], timeout=10).returncode})
        if self.path == "/file" and PAYLOAD.exists():
            return self.reply(PAYLOAD.read_bytes())
        self.send_error(404)

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= 8 * 1024 * 1024:
            return self.send_error(400)
        data = self.rfile.read(size)
        if self.path == "/file":
            PAYLOAD.write_bytes(data)
            return self.reply({"sha256": hashlib.sha256(data).hexdigest()})
        if self.path == "/photo":
            (ROOT / "in.jpg").write_bytes(data)
            subprocess.run([sys.executable, "/opt/ail/normalize.py"], check=True, timeout=20,
                           stdout=subprocess.DEVNULL)
            return self.reply((ROOT / "normalized.jpg").read_bytes())
        self.send_error(404)


if __name__ == "__main__":
    os.chdir(ROOT)
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
