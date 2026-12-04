"""Copy the shared research graph runtime into another application and record a lock (SC-019).

Consumers (Research Library, Research Hub, Lab Graph Studio, ...) keep byte-identical copies of ``dist/`` plus
``SHARED_GRAPH_RUNTIME_LOCK.json`` (SHA-256 and SRI hashes), the same pattern as the Graph Studio figure renderer lock.
They never edit the copies: changes are made here, in the authoritative package, and re-vendored.

    python vendor_runtime.py vendor DEST --commit <workspace commit>   # copy dist/ and write the lock
    python vendor_runtime.py verify DEST                              # exit 1 if a copy differs from its lock

Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[1]
LOCK = "SHARED_GRAPH_RUNTIME_LOCK.json"
LOCK_SCHEMA = "sc-shared-research-graph-runtime-lock/1.0"
FILES = (("runtime", "script", "sc-shared-research-graph-runtime.js", "packages/sc-shared-research-graph/dist"),
         ("styles", "stylesheet", "sc-shared-research-graph-runtime.css", "packages/sc-shared-research-graph/dist"),
         ("contract-schema", "schema", "sc-shared-research-graph-1.1.schema.json", "schemas"))


def _meta() -> dict:
    return json.loads((PACKAGE / "package.json").read_text(encoding="utf-8"))


def _entry(role: str, kind: str, name: str, source: str, data: bytes) -> dict:
    return {"role": role, "kind": kind, "path": name, "workspacePath": f"{source}/{name}",
            "sha256": hashlib.sha256(data).hexdigest(),
            "integrity": "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode(), "bytes": len(data)}


def vendor(dest: Path, commit: str) -> dict:
    if not commit or len(commit) < 7:
        raise SystemExit("--commit <workspace commit> is required")
    meta = _meta()
    dest.mkdir(parents=True, exist_ok=True)
    entries = []
    for role, kind, name, source in FILES:
        src = REPO / source / name
        shutil.copyfile(src, dest / name)
        entries.append(_entry(role, kind, name, source, src.read_bytes()))
    lock = {"schema": LOCK_SCHEMA, "package": meta["name"], "runtimeVersion": meta["version"],
            "contract": meta["scContract"], "contractRevision": meta["scContractRevision"],
            "decision": "SC-019", "workspaceRepository": "Content-Catalyst-LLC/sustainable-catalyst-workspace",
            "workspaceCommit": commit, "packagePath": "packages/sc-shared-research-graph",
            "note": "Byte-identical copies of the authoritative shared research graph runtime; update only with this tool.",
            "files": entries}
    (dest / LOCK).write_text(json.dumps(lock, indent=1) + "\n", encoding="utf-8")
    return lock


def verify(dest: Path) -> list[str]:
    lock = json.loads((dest / LOCK).read_text(encoding="utf-8"))
    problems = [] if lock.get("schema") == LOCK_SCHEMA else [f"unexpected lock schema {lock.get('schema')!r}"]
    for f in lock.get("files", []):
        p = dest / f["path"]
        if not p.is_file():
            problems.append(f"missing {f['path']}")
        elif hashlib.sha256(p.read_bytes()).hexdigest() != f["sha256"]:
            problems.append(f"modified {f['path']}")
    return problems


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "vendor":
        commit = sys.argv[sys.argv.index("--commit") + 1] if "--commit" in sys.argv else ""
        print(json.dumps(vendor(Path(sys.argv[2]), commit)["files"], indent=1))
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        issues = verify(Path(sys.argv[2]))
        print("\n".join(issues) or "ok")
        raise SystemExit(1 if issues else 0)
    else:
        raise SystemExit(__doc__)
