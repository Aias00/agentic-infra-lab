"""Track OpenSandbox creates across all exec sessions in one comparison client."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import secrets
import sys

RUN = os.environ["COMPARISON_RUN"]
ROOT = Path("/tmp") / RUN


@contextmanager
def locked():
    # Hold the lock for local file operations only, never across the SDK call.
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def creating():
    marker = ROOT / "pending" / secrets.token_hex(16)
    with locked():
        # Only run.sh creates this directory. After freeze no new call can start.
        marker.touch(exist_ok=False)
    yield {"ail.owner": RUN, "ail.request": marker.name}
    # Exceptions (including cancellation) leave the outcome unknown.
    with locked():
        marker.unlink(missing_ok=True)  # Freeze may already have moved it.


def freeze():
    with locked():
        pending, frozen = ROOT / "pending", ROOT / "frozen"
        if pending.exists():
            pending.rename(frozen)
        return sorted(p.name for p in frozen.iterdir())


if __name__ == "__main__":
    if sys.argv[1] != RUN:
        sys.exit("Wrong comparison client")
    print(*freeze(), "END")
