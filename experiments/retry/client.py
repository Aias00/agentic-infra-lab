"""Short-lived, in-cluster experiment client. Emit only aggregate or redacted evidence."""
import asyncio
from importlib.metadata import version
import json
import logging
import os
import time

import httpx
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig

from commands import run_commands
from create import operation, run_creates


def emit(**row):
    print("RESULT " + json.dumps(row), flush=True)


async def commands(sid, domain, key, rounds):
    config = ConnectionConfig(domain=domain, api_key=key, use_server_proxy=True)
    sandbox = await Sandbox.connect(sid, connection_config=config)
    try:
        probe = await sandbox.commands.run("uname -r")
        if probe.exit_code != 0 or not any("gvisor" in m.text for m in probe.logs.stdout):
            raise RuntimeError("Expected gVisor")
        await run_commands(sandbox, rounds, emit)
    finally:
        await sandbox.close()


def main():
    domain = "opensandbox-server.opensandbox-system.svc.cluster.local"
    run, image = os.environ["RUN"], os.environ["IMAGE"]
    key, rounds = os.environ["API_KEY"], int(os.environ["ROUNDS"])
    with httpx.Client(base_url="http://" + domain, headers={"OPEN-SANDBOX-API-KEY": key},
                      trust_env=False, timeout=20) as client:
        # Warm up once. Both command policies use the same service and sandbox.
        with operation(client, image, run) as control:
            start = time.monotonic()
            sid = control.create()
            control.ready(sid)
            if control.resolve() != sid:
                raise RuntimeError("Control lookup returned the wrong sandbox")
            emit(kind="setup", rounds=rounds, sdk=version("opensandbox"), proxy=True,
                 control_ready_ms=round((time.monotonic() - start) * 1000))
            asyncio.run(commands(sid, domain, key, rounds))
        run_creates(client, image, run, rounds, emit)
        emit(kind="end", runtime="gvisor", control_removed=True)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as exc:
        import traceback
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        emit(kind="failure", error=type(exc).__name__, where=frame.name, line=frame.lineno)
        raise SystemExit(1)
