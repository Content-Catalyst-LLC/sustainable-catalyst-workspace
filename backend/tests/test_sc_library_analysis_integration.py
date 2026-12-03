"""SC-DISCOVERY-01: Workspace runs the Library's specialist analysis package in-process (SC-013, SC-015).

Platform Core governs through its existing contracts; the package maps its results to Core objects and Workspace is
Core execution host ``workspace``. Workspace keeps persistence, permissions, project context, review and presentation
(SC-011, SC-014, SC-016). These tests pin the package version, check that it works inside the Workspace runtime, that
private project context given to it cannot leave the process (no network, no file writes), and that Workspace's own
evidence-relation vocabulary is fully mapped to Core v4.14 (SC-017). No Workspace feature uses it yet: evidence-link
work (B6) and gap promotion (B8/B9) are deferred.
"""
from __future__ import annotations

import ast
import builtins
import importlib.util
import json
import socket
from pathlib import Path

import pytest

sc = pytest.importorskip("sc_library_analysis")
from sc_library_analysis import core_conformance as cc  # noqa: E402
from sc_library_analysis import evidence_matrix_claim_support_workspace as em  # noqa: E402
from sc_library_analysis import research_gap_novelty as gn  # noqa: E402
from sc_library_analysis import shared_references as sr  # noqa: E402

EXPECTED_VERSION = "2.0.0"  # change together with the pin in backend/requirements.txt

PRIVATE = {  # shaped like a private investigative project; values are synthetic
    "title": "Private project: soil carbon",
    "research_question": "Does the intervention change measured soil carbon?",
    "claims": [{"claim_id": "s1", "text": "Intervention increases soil organic carbon."}],
    "evidence": [
        {"evidence_id": "ev1", "title": "Private field log", "kind": "dataset", "source_id": "private-log",
         "independence_group": "site-1", "provenance_state": "complete"},
        {"evidence_id": "ev2", "title": "Published trial", "kind": "publication", "source_id": "trial",
         "independence_group": "site-2", "provenance_state": "complete", "record_id": "wordpress:1:post:409"}],
    "links": [
        {"claim_id": "s1", "evidence_id": "ev1", "relationship": "supports", "directness": "direct", "rationale": "log"},
        {"claim_id": "s1", "evidence_id": "ev2", "relationship": "qualifies", "directness": "indirect", "rationale": "context"}],
}


def test_pinned_version():
    from importlib.metadata import version
    assert sc.__version__ == EXPECTED_VERSION == version("sc-library-analysis")


@pytest.fixture
def sealed(monkeypatch):
    """Fail loudly if analysis tries to open a socket or write a file while holding private context."""
    def no_socket(*a, **k):
        raise AssertionError("network use from sc_library_analysis")
    real_open = builtins.open

    def read_only_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            raise AssertionError("file write from sc_library_analysis")
        return real_open(file, mode, *a, **k)
    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(builtins, "open", read_only_open)


def test_private_context_stays_in_process_and_results_are_deterministic(sealed):
    a = em.claim_evidence_matrix(PRIVATE)
    b = em.claim_evidence_matrix(json.loads(json.dumps(PRIVATE)))
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    row = a["rows"][0]
    assert row["verdict"] is None and row["relationship_counts"]["supports"] == 1
    assert em.guardrails()["workspace_is_new_truth_authority"] is False


def test_gap_candidates_remain_candidates(sealed):
    records = [{"record_id": "r1", "title": "A", "publication_year": 2025, "topics": ["Soil carbon"], "metadata": {}}]
    d = gn.build_research_gap_novelty(records, nodes=[], edges=[], methodology_intelligence={"profiles": []})
    assert all(g["candidate_only"] and g["requires_external_verification"] for g in d["gap_candidates"])


def test_shared_reference_measures_never_infer_agreement(sealed):
    rows = [{"citing_record_id": p, "cited_record_id": None, "identifier_type": "doi", "identifier_value": d,
             "relation_type": "cites"} for p in ("a", "b") for d in ("10.1000/x", "10.1000/y")]
    r = sr.shared_reference_measures(rows)
    assert r["coupling"]["pairs"] == 1 and r["guardrails"]["agreement_inferred"] is False


def _workspace_evidence_relations() -> tuple[str, ...]:
    """Workspace's EVIDENCE_RELATIONS, read from source so this test needs no database or app settings."""
    src = (Path(__file__).resolve().parents[1] / "app" / "investigative_research_workspace.py").read_text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "EVIDENCE_RELATIONS" for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("EVIDENCE_RELATIONS not found")


def test_research_synthesis_is_not_imported_from_the_library():
    """SC-014/SC-015: Workspace keeps its own working syntheses; cross-product synthesis uses Core's contracts."""
    assert importlib.util.find_spec("sc_library_analysis.research_synthesis_workspace") is None
    assert "research_synthesis_workspace" not in sc.MODULES


def test_workspace_relations_map_to_core_without_strengthening():
    relations = _workspace_evidence_relations()
    assert set(cc.RELATION_MAPS["workspace-evidence-link"]) == set(relations)  # no Workspace value left unmapped
    for value in relations:
        m = cc.map_relation(value, "workspace-evidence-link")
        assert m["original_relation"] == value and m["core_relation"] in cc.CORE_RELATION_KINDS
        assert m["implies_support"] == (value == "supports")


def test_workspace_run_is_recorded_for_core_without_leaving_the_process(sealed):
    matrix_input = em.normalize_workspace(PRIVATE)
    export = cc.evidence_context_export(matrix_input, source_snapshot_ref="sc-workspace:snapshot:test")
    assert {a["upstream_stance"] for a in export["evidence_anchors"]} == {"supports", "qualifies"}
    assert export["evidence_context_links"] == []  # no fit score without a human review
    run = cc.provider_run("evidence-matrix", em.claim_evidence_matrix(PRIVATE), host="workspace",
                          inputs=[{"input_id": "in:matrix", "object_ref": matrix_input["workspace_input_id"], "role": "matrix-input",
                                   "content_hash": matrix_input["workspace_input_fingerprint_sha256"]}],
                          runtime_version="CPython 3.12", library_commit="test", completed_at="2026-12-03T00:00:00Z")
    assert run["provider_profile"]["execution_host"] == "workspace"
    assert run["analytical_result_provenance"]["boundary"]["human_review_required"] is True
    assert run["result"]["result_auto_promotes_evidence"] is False
    # the record carries fingerprints and references, never the private text
    assert "soil" not in json.dumps(run).lower()


def test_gap_promotion_needs_an_accepting_reviewer(sealed):
    records = [{"record_id": "r1", "title": "A", "publication_year": 2025, "topics": ["Soil carbon"], "metadata": {}}]
    d = gn.build_research_gap_novelty(records, nodes=[{"id": "claim-1", "kind": "claim", "label": "C", "record_id": "r1"}],
                                      edges=[], methodology_intelligence={"profiles": []})
    cand = d["gap_candidates"][0]
    with pytest.raises(ValueError):
        cc.gap_promotion_payload(cand, reviewer_ref="", decision="accepted")
    with pytest.raises(ValueError):
        cc.gap_promotion_payload(cand, reviewer_ref="reviewer", decision="deferred")
    payload = cc.gap_promotion_payload(cand, reviewer_ref="reviewer", decision="accepted")
    assert payload["status"] == "open" and payload["provenance"]["decision_record"] == "SC-016"
