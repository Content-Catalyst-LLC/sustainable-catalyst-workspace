"""SC-019 / SC-CONSOLIDATE-01 X1 gaps G1-G6: contract revision 1.1 and runtime v3.84.0.

The shared research graph runtime is the authoritative network renderer (SC-019). Revision 1.1 adds optional
community, weight, stability and inferred-edge fields; every 1.0 graph normalizes as before (plus the revision
marker) and the v3.82.1 runtime that Workspace loads today is unchanged.
"""
import copy
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import shared_research_graph_runtime as srg
from app.shared_research_graph_renderer import community_renderer_profile, renderer_profile

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
ASSETS = REPO / "standalone" / "assets"
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "shared_graph_community_rev11.json").read_text())
LEGACY_NODE_KEYS = {"id", "kind", "group", "label", "sourceProduct", "authority", "provenanceInspectable"}
LEGACY_EDGE_KEYS = {"source", "target", "relation", "explicit", "traceable"}


@pytest.mark.parametrize("lens", list(srg.LENSES))
def test_legacy_graphs_normalize_exactly_as_in_1_0(lens):
    g = srg.demo_graph(lens)
    assert g["schema"] == "sc-shared-research-graph/1.0" and g["contractRevision"] == "1.1" and g["version"] == "3.82.0"
    for key in srg.OPTIONAL_GRAPH_FIELDS:
        assert key not in g  # nothing optional is invented for a 1.0 graph
    for n in g["nodes"]:
        assert not set(srg.OPTIONAL_NODE_FIELDS) & set(n)
        assert n["group"] == srg.NODE_KIND_GROUPS.get(n["kind"], n["kind"])  # group still derived from kind
        assert LEGACY_NODE_KEYS <= set(n)
    for e in g["edges"]:
        assert not set(srg.OPTIONAL_EDGE_FIELDS) & set(e) and e["explicit"] is True and LEGACY_EDGE_KEYS <= set(e)


def test_revision_1_1_fields_pass_through_and_are_validated():
    g = srg.normalize_graph(FIXTURE, product="library")
    assert g["communities"] == FIXTURE["communities"]
    assert g["semantics"]["uncertainBelow"] == 0.5 and g["guardrails"]["promotedToKnowledgeGraph"] is False
    assert g["limitations"] == FIXTURE["limitations"] and g["analysis"]["inputFingerprintSha256"]
    by_id = {n["id"]: n for n in g["nodes"]}
    assert by_id["t:a2"]["uncertain"] is True and by_id["t:a2"]["membershipStability"] == 0.3
    assert by_id["t:a2"]["group"] == "topic" and by_id["t:a2"]["community"]  # community is separate from group
    pub = next(n for n in g["nodes"] if n.get("secondaryCommunities"))
    assert pub["community"] != pub["secondaryCommunities"][0]["community"]
    co = [e for e in g["edges"] if e["relation"] == "co-occurs-with"]
    assert co and all(e["explicit"] is False and e["directed"] is False and e["weight"] >= 1 for e in co)
    assert g["nodeCount"] == len(FIXTURE["nodes"]) and g["edgeCount"] == len(FIXTURE["edges"])


def test_invalid_optional_values_are_dropped_not_guessed():
    bad = copy.deepcopy(FIXTURE)
    bad["nodes"][1].update(membershipStability=1.7, uncertain="yes", community=7,
                           secondaryCommunities=[{"community": "c", "share": 2}, {"share": 0.5}, "x"])
    bad["edges"][0].update(weight="3", share=-1, directed=0)
    bad["edges"][1].update(weight=True)
    bad["edges"][2].update(weight=float("nan"))
    g = srg.normalize_graph(bad)
    n, e0, e1, e2 = g["nodes"][1], g["edges"][0], g["edges"][1], g["edges"][2]
    assert n["membershipStability"] is None and n["uncertain"] is False and n["community"] == "7"
    assert n["secondaryCommunities"] == [{"community": "c"}]
    assert e0["weight"] is None and e0["share"] is None and e0["directed"] is False
    assert e1["weight"] is None and e2["weight"] is None


def test_profiles_are_additive_and_v3821_profile_is_unchanged():
    p = srg.profile()
    assert p["version"] == "3.82.0" and p["contractRevision"] == "1.1" and p["inferredRelationshipsDistinguished"] is True
    old = renderer_profile()
    assert old["version"] == "3.82.1"
    new = community_renderer_profile()
    assert new["version"] == "3.84.0" and new["backwardCompatibleWith"] == ["3.82.1"]
    for k, v in old.items():
        if k != "version":
            assert new[k] == v  # superset: every v3.82.1 capability is kept
    for k in ("communityColouring", "weightedEdges", "inferredEdgesDistinguished", "membershipUncertainty",
              "secondaryMemberships", "standaloneThemeableStyles"):
        assert new[k] is True
    assert new["derivesScientificValues"] is False and new["automaticTruthDetermination"] is False
    assert (ASSETS / new["asset"]).is_file() and (ASSETS / new["stylesheet"]).is_file()


def test_released_runtime_and_manifest_are_untouched():
    manifest = json.loads((REPO / "standalone" / "asset-manifest-v3830.json").read_text())
    entry = manifest["assets"]["shared.research-graph-runtime"]
    assert entry["file"] == "sc-shared-research-graph-runtime-v3821.js"
    assert hashlib.sha256((ASSETS / entry["file"]).read_bytes()).hexdigest() == entry["sha256"]
    assert "v3840" not in json.dumps(manifest)  # v3.84.0 is not activated by this change


def test_runtime_helpers_with_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    out = subprocess.run([node, "--test", str(BACKEND / "tests/js/shared_research_graph_runtime_v3840.test.mjs")],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
