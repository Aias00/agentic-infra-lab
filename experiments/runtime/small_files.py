"""Measure 256 × 4 KiB file operations as UID 10001, PID 1 in a disposable OCI bundle.

Use an empty, writable /work in the image and mount an empty tmpfs on /ram.
For parents mode only, pre-create /work/base in the image. Each mode emits
one JSON result with timings in nanoseconds. See the experiments README.
"""
import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns as now

COUNT = 256
BLOCK = bytes(range(256)) * 16
DATA = BLOCK * COUNT


def check(ok):
    if not ok:
        raise RuntimeError("file check failed")


def original(root, count=COUNT):
    start = now()
    for i in range(count):
        p = Path(root) / ("probe-" + str(i))
        p.write_bytes(DATA[:4096])
        check(p.read_bytes() == DATA[:4096])
        p.unlink()
    return now() - start


def raw_files(root):
    start = now()
    for i in range(COUNT):
        p = f"{root}/raw-{i}"
        fd = os.open(p, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            check(os.write(fd, BLOCK) == len(BLOCK))
        finally:
            os.close(fd)
        fd = os.open(p, os.O_RDONLY)
        try:
            check(os.read(fd, len(BLOCK) + 1) == BLOCK)
        finally:
            os.close(fd)
        os.unlink(p)
    return now() - start


def one_file(root, chunks):
    p = Path(root) / "packed"
    start = now()
    if chunks:
        with p.open("wb", buffering=0) as f:
            for _ in range(COUNT):
                check(f.write(BLOCK) == len(BLOCK))
        with p.open("rb", buffering=0) as f:
            for _ in range(COUNT):
                check(f.read(len(BLOCK)) == BLOCK)
    else:
        p.write_bytes(DATA)
        check(p.read_bytes() == DATA)
    p.unlink()
    return now() - start


def phases(root):
    # Time whole batches to avoid paying for a timer around each syscall.
    names = [f"{root}/phase-{i}" for i in range(COUNT)]
    t = [now()]
    fds = [os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600) for p in names]
    t.append(now())
    for fd in fds:
        check(os.write(fd, BLOCK) == len(BLOCK))
    t.append(now())
    for fd in fds:
        os.close(fd)
    t.append(now())
    for p in names:
        check(os.stat(p).st_size == len(BLOCK))
    t.append(now())
    fds = [os.open(p, os.O_RDONLY) for p in names]
    t.append(now())
    for fd in fds:
        check(os.read(fd, len(BLOCK)) == BLOCK)
    t.append(now())
    for fd in fds:
        os.close(fd)
    t.append(now())
    for p in names:
        os.unlink(p)
    t.append(now())
    labels = ("create", "write", "close_w", "stat", "open", "read", "close_r", "unlink")
    return {key: end - start for key, start, end in zip(labels, t, t[1:])}


def measure(root):
    return dict(pathlib=original(root), raw=raw_files(root), chunks=one_file(root, True),
                bulk=one_file(root, False), **phases(root))


def main(first, mode):
    check(first in ("work", "ram") and mode in ("full", "sustained", "parents", "trace"))
    check(os.getuid() == 10001 and os.getpid() == 1)
    mounts = {p: fs for _, p, fs, *_ in (line.split() for line in Path("/proc/mounts").read_text().splitlines())
              if p in ("/", "/ram", "/work")}
    check(mounts.get("/ram") == "tmpfs")
    row = dict(kernel=os.uname().release, python=sys.version.split()[0], mounts=mounts)
    if mode == "parents":
        # Both paths have the same depth. Only base exists in the image.
        os.mkdir("/work/live")
        try:
            order = ("base", "live") if first == "work" else ("live", "base")
            for name in order:
                root = "/work/" + name
                check(not os.listdir(root))
                phases(root)
                original(root)
                row[name] = [dict(pathlib=original(root), **phases(root)) for _ in range(4)]
                check(not os.listdir(root))
        finally:
            os.rmdir("/work/live")
    elif mode == "sustained":
        check(not os.listdir("/work"))
        original("/work")
        row["batches"] = [original("/work") for _ in range(20)]
        check(not os.listdir("/work"))
    elif mode == "trace":
        check(not os.listdir("/work"))
        original("/work", 4)
    else:
        for name in (first, "work" if first == "ram" else "ram"):
            root = "/" + name
            check(not os.listdir(root))
            measure(root)
            row[name] = [measure(root) for _ in range(3)]
            check(not os.listdir(root))
    print(json.dumps(row))


if __name__ == "__main__":
    main(*sys.argv[1:])
