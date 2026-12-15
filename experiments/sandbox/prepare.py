"""Render the temporary fixture and prepare its Linux ARM64 client on the host."""
import hashlib
import ipaddress
from pathlib import Path
import shutil
import subprocess
import sys

import yaml


def prepare(out, address, run):
    config = yaml.safe_load(Path("versions.yaml").read_text())["evaluated"]["agent-sandbox"]
    version = config["version"]
    pins = config["comparison"]
    template = Path(__file__).with_name("fixture.yaml").read_text()
    rendered = template.replace("GATEWAY_IP", str(ipaddress.IPv4Address(address))).replace("SANDBOXD_VERSION", version)
    objects = list(yaml.safe_load_all(rendered))
    for obj in objects:
        obj["metadata"].setdefault("labels", {})["ail.run"] = run
    (out / "fixture.yaml").write_text(yaml.safe_dump_all(objects))

    # Only verified files go into the client. The demo image stays unchanged.
    protoc = shutil.which("protoc")
    if not protoc:
        raise SystemExit("Install protoc 36.2 on the host")
    proto = out / "process.proto"
    url = f"https://raw.githubusercontent.com/kubernetes-sigs/agent-sandbox/{version}/packages/sandboxd/spec/process/v1"
    subprocess.run(["curl", "-fsSL", "--max-time", "60", f"{url}/process.proto", "-o", proto], check=True)
    if hashlib.sha256(proto.read_bytes()).hexdigest() != pins["process_proto_sha256"]:
        raise SystemExit("process.proto checksum mismatch")
    subprocess.run([protoc, "-I.", "-I" + str(Path(protoc).parent.parent / "include"),
                    "--python_out=.", "process.proto"], cwd=out, check=True)
    requirements = []
    for filename, digest in pins["wheels"].items():
        name, release, _ = filename.split("-", 2)
        requirements.append(f"{name}=={release} --hash=sha256:{digest}")
    (out / "requirements.txt").write_text("\n".join(requirements) + "\n")
    subprocess.run([sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "-q",
                    "--no-deps", "--only-binary=:all:", "--platform", "manylinux2014_aarch64",
                    "--abi", "cp312", "--abi", "abi3", "--python-version", "312", "--require-hashes",
                    "-r", "requirements.txt"], cwd=out, check=True)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
