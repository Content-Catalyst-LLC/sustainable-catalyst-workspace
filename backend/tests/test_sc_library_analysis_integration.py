"""SC-DISCOVERY-01 D-D: Workspace runs the Library's shared analysis package in-process (SC-013).

Workspace keeps persistence, permissions, project context and presentation. These tests pin the package version,
check that it works inside the Workspace runtime, and that private project context given to it cannot leave the
process (no network, no file writes). No Workspace feature uses it yet: the evidence-link work (B6) is deferred.
"""
from __future__ import annotations

import builtins
import json
import socket

import pytest

sc = pytest.importorskip("sc_library_analysis")
from sc_library_analysis import evidence_matrix_claim_support_workspace as em  # noqa: E402
from sc_library_analysis import research_gap_novelty as gn  # noqa: E402
from sc_library_analysis import shared_references as sr  # noqa: E402

EXPECTED_VERSION = "1.0.0"  # change together with the pin in backend/requirements.txt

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
