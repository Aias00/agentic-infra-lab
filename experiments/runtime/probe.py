"""Run the two in-sandbox measurements with a fixed synthetic payload."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def measure(directory):
    # The lab uploaded these bytes before timing. Keep setup outside both timers.
    with TemporaryDirectory(dir=directory) as tmp:
        payload = Path(tmp) / "payload"
        payload.write_bytes(bytes(range(256)) * (8 * 1024 * 1024 // 256))
        data = payload.read_bytes()
        start = perf_counter_ns()
        for _ in range(32):
            digest = hashlib.sha256(data).hexdigest()
        hash_ms = (perf_counter_ns() - start) / 1e6

        start = perf_counter_ns()
        for i in range(256):
            path = Path(tmp) / ("probe-" + str(i))
            path.write_bytes(data[:4096])
            if path.read_bytes() != data[:4096]:
                raise ValueError("File contents changed")
            path.unlink()
        small_files_ms = (perf_counter_ns() - start) / 1e6
    return {"hash_ms": hash_ms, "small_files_ms": small_files_ms, "digest": digest}


if __name__ == "__main__":
    print(json.dumps(measure(Path.cwd())))
