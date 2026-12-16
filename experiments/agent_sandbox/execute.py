"""Control for stream.py, using the demo's unary adapter in the same test Pod."""
import asyncio
import hashlib
import json


async def main():
    from ail_demo.k8s_sandbox import _execute

    size = 2 * 1024 * 1024
    expected = hashlib.sha256(bytes(size)).hexdigest()
    for index in range(3):
        code, text = await _execute("127.0.0.1", f"head -c {size} /dev/zero", timeout=30)
        output = text.encode()
        digest = hashlib.sha256(output).hexdigest()
        print(json.dumps(dict(
            experiment="demo-execute", index=index, exit_code=code,
            expected_bytes=size, received_bytes=len(output), expected_sha256=expected,
            received_sha256=digest, complete=len(output) == size and digest == expected,
        )), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
