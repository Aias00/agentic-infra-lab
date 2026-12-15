#!/usr/bin/env bash
# Offline check of the hack/local scripts: syntax, and that every versions.yaml value they
# read through `ver` exists. Needs no OrbStack and no cluster; runs in CI.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
for f in *.sh ../preshow.sh; do bash -n "$f"; done
# No provider key in a tracked file. The keys live in the git-ignored .env.local; these
# are the shapes of an Alibaba Model Studio key and of an Azure AI services key (84
# letters and digits with a fixed marker inside). File names only are printed, never the match.
if leaked="$(git -C ../.. grep -lIE 'sk-[0-9a-f]{32}|[A-Za-z0-9]{20,}JQQJ99[A-Za-z0-9]{20,}' -- . 2>/dev/null)" && [ -n "$leaked" ]; then
  echo "a tracked file holds what looks like an API key: $leaked" >&2; exit 1
fi
python3 -c 'import ast, sys; [ast.parse(open(f).read(), f) for f in sys.argv[1:]]' deploy.py verify.py
python3 - <<'PY'
import re, sys, pathlib, yaml
versions = yaml.safe_load(pathlib.Path("../../versions.yaml").read_text())
subst = {"$plat": ["darwin-arm64", "darwin-amd64", "linux-arm64", "linux-amd64", "macos-arm64", "macos-x64"],
         "$karch": ["arm64", "amd64"], "$arch": ["aarch64", "x86_64"]}
missing, seen = [], 0
for script in pathlib.Path(".").glob("*.sh"):
    for path in re.findall(r'ver "?([A-Za-z0-9_./$-]+)"?\)', script.read_text()):
        var = next((v for v in subst if v in path), None)
        options = [path.replace(var, o) for o in subst[var]] if var else [path]
        found = 0
        for option in options:
            node = versions
            try:
                for part in option.split("/"):
                    node = node[part]
                found += 1
            except (KeyError, TypeError):
                pass
        seen += 1
        # A platform placeholder must resolve for at least two platforms; a plain path must exist.
        if found < (2 if var else 1):
            missing.append(f"{script.name}: {path}")
if missing or not seen:
    sys.exit("versions.yaml lacks: " + ", ".join(missing) if missing else "no `ver` call found")
print(f"hack/local: {seen} pinned values resolve")
PY
python3 -B -m unittest test_deploy.py
