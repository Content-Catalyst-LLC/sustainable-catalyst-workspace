"""SC-019: the shared research graph runtime prepared for reuse outside Workspace.

The package's dist files are the canonical runtime (Workspace ships byte-identical release copies), the contract
module has no Workspace dependencies, the JSON Schema accepts every graph the contract produces, and the vendor tool
records and verifies byte-identical copies for other applications.
"""
import ast
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import shared_research_graph_contract as contract
from app import shared_research_graph_runtime as srg
from app.shared_research_graph_renderer import community_renderer_profile

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "packages" / "sc-shared-research-graph"
ASSETS = REPO / "standalone" / "assets"
SCHEMA = json.loads((REPO / "schemas" / "sc-shared-research-graph-1.1.schema.json").read_text())
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "shared_graph_community_rev11.json").read_text())
META = json.loads((PKG / "package.json").read_text())


def test_dist_is_the_release_copy_and_versions_agree():
    for ext in ("js", "css"):
        assert (PKG / "dist" / f"sc-shared-research-graph-runtime.{ext}").read_bytes() == \
            (ASSETS / f"sc-shared-research-graph-runtime-v3840.{ext}").read_bytes()
    js = (PKG / "dist" / "sc-shared-research-graph-runtime.js").read_text()
    assert re.search(r"const VERSION='([^']+)'", js).group(1) == META["version"] == community_renderer_profile()["version"]
    assert META["scContract"] == contract.GRAPH_SCHEMA and META["scContractRevision"] == contract.CONTRACT_REVISION
    assert META["dependencies"] == {}


def test_contract_module_is_standard_library_only_and_reexported():
    tree = ast.parse((REPO / "backend" / "app" / "shared_research_graph_contract.py").read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "math", "collections", "typing"}
    for name in ("normalize_graph", "demo_graph", "profile", "GRAPH_SCHEMA", "CONTRACT_REVISION", "LENSES"):
        assert getattr(srg, name) is getattr(contract, name)  # existing imports keep working, one implementation


def test_schema_accepts_contract_output_and_rejects_invalid_optional_values():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(SCHEMA)
    graphs = [FIXTURE, contract.normalize_graph(FIXTURE, product="library")] + [contract.demo_graph(l) for l in contract.LENSES]
    for g in graphs:
        assert not list(validator.iter_errors(g)), g.get("graphId")
    bad = copy.deepcopy(FIXTURE)
    bad["nodes"][1]["membershipStability"] = 1.5
    bad["edges"][0]["weight"] = -1
    assert len(list(validator.iter_errors(bad))) == 2


def test_vendor_tool_copies_and_verifies(tmp_path):
    tool = PKG / "tools" / "vendor_runtime.py"
    out = subprocess.run([sys.executable, "-I", str(tool), "vendor", str(tmp_path), "--commit", "abcdef1"], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    lock = json.loads((tmp_path / "SHARED_GRAPH_RUNTIME_LOCK.json").read_text())
    assert lock["runtimeVersion"] == META["version"] and lock["decision"] == "SC-019" and lock["workspaceCommit"] == "abcdef1"
    assert {f["role"] for f in lock["files"]} == {"runtime", "styles", "contract-schema"}
    assert subprocess.run([sys.executable, "-I", str(tool), "verify", str(tmp_path)]).returncode == 0
    (tmp_path / "sc-shared-research-graph-runtime.js").write_text("tampered")
    assert subprocess.run([sys.executable, "-I", str(tool), "verify", str(tmp_path)], capture_output=True).returncode == 1


def test_runtime_has_no_workspace_specific_dependencies():
    js = (PKG / "dist" / "sc-shared-research-graph-runtime.js").read_text()
    for forbidden in ("fetch(", "XMLHttpRequest", "workspace-api", "sustainablecatalyst.com", "localStorage", "import "):
        assert forbidden not in js, forbidden
