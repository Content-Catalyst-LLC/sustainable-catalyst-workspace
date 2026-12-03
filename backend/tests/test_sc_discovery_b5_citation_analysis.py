"""SC-DISCOVERY-01 B5: project citation analysis inside Workspace (synthetic and public-shaped fixtures).

The fake Library below implements the B4 contract (``sc-library-corpus-citations/1.0``) with keyset paging and a
corpus fingerprint, and records every URL Workspace requests, so the tests can prove that nothing about the project
is sent. Analysis runs with sockets blocked.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("sc_library_analysis")
from app import citation_analysis as ca  # noqa: E402

ORIGIN = "https://library.sustainablecatalyst.com"
FIXTURE = Path(__file__).parent / "fixtures" / "sc-library-corpus-citations-page.json"


def corpus_item(cid, citing, kind, value, cited=None):
    return {"citation_id": cid, "citation_key": f"{cid:064d}", "relation_type": "cites", "citing_record_id": citing,
            "cited": {"record_id": cited, "external_work": cited is None, "identifier_type": kind,
                      "identifier_value": value, "overlap_identity": None},
            "resolution_status": "unresolved", "provenance": {"extraction_method": "parser"}}


PUBLIC = [  # public publications and what they cite
    ("wordpress:1:post:1", [("doi", "10.1000/a"), ("doi", "10.1000/b"), ("doi", "10.1000/c")]),
    ("wordpress:1:post:2", [("doi", "10.1000/a"), ("doi", "10.1000/b")]),
    ("wordpress:1:post:3", [("url", "https://www.example.org/report"), ("doi", "10.1000/z")]),
    ("wordpress:1:post:4", [("doi", "10.1000/a"), ("url", "https://x.org/q", "wordpress:1:post:9")]),
]


def items():
    out, cid = [], 0
    for citing, refs in PUBLIC:
        for ref in refs:
            cid += 10
            out.append(corpus_item(cid, citing, ref[0], ref[1], ref[2] if len(ref) > 2 else None))
    return out


class FakeLibrary:
    def __init__(self, rows, fingerprints=None):
        self.rows, self.urls, self.fingerprints = rows, [], list(fingerprints or [])

    def __call__(self, url):
        self.urls.append(url)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        after, limit = int(q["after"]), int(q["limit"])
        page = [r for r in self.rows if r["citation_id"] > after][:limit]
        more = bool(page) and page[-1]["citation_id"] < self.rows[-1]["citation_id"]
        fp = self.fingerprints.pop(0) if self.fingerprints else "f" * 64
        return {"schema": "sc-library-corpus-citations/1.0", "corpus": {"citations": len(self.rows), "fingerprint_sha256": fp},
                "page": {"after": after, "limit": limit, "count": len(page), "next_after": page[-1]["citation_id"] if more else None},
                "citing_records": {}, "items": page}


PROJECT_COLLECTION = {"items": [  # a private project's Citation Studio collection
    {"key": "smith2020", "title": "Secret project reference A", "doi": "10.1000/a", "provenance": {}},
    {"key": "jones2021", "title": "Secret project reference B", "doi": "10.1000/b", "provenance": {}},
    {"key": "report2019", "title": "Report", "url": "https://example.org/report", "provenance": {}},
    {"key": "sclib", "title": "A Library publication", "url": "https://x.org/q",
     "provenance": {"libraryRecordId": "wordpress:1:post:9"}},
    {"key": "notes", "title": "Unpublished field notes", "provenance": {}},
]}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN", ORIGIN)
    ca._cache.clear()


@pytest.fixture
def sealed(monkeypatch):
    def no_socket(*a, **k):
        raise AssertionError("network use during analysis")
    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)


def test_only_the_public_corpus_read_leaves_workspace(sealed):
    lib = FakeLibrary(items())
    monkey_limit = ca.PAGE_LIMIT
    ca.PAGE_LIMIT = 3  # force several pages
    try:
        corpus = ca.fetch_public_corpus(loader=lib)
    finally:
        ca.PAGE_LIMIT = monkey_limit
    assert len(corpus["rows"]) == 9 and corpus["pages"] == 3
    for url in lib.urls:
        parts = urlsplit(url)
        assert parts.scheme + "://" + parts.netloc == ORIGIN and parts.path == "/api/library/v1/citations"
        assert set(parse_qs(parts.query)) == {"relation", "after", "limit"}
        for secret in ("smith2020", "Secret", "notes", "project", "10.1000/a"):
            assert secret not in url


def test_coupling_cocitation_and_overlap(sealed):
    corpus = ca.fetch_public_corpus(loader=FakeLibrary(items()))
    out = ca.analyse(PROJECT_COLLECTION, corpus, min_shared=2)
    assert out["coverage"]["by_identifier"] == {"doi": 2, "library-record": 1, "text-only (not comparable)": 1, "url": 1}
    top = out["coupling_with_public_publications"]
    # Salton: posts 2 and 4 share 2 of their 2 references with the project's 4 -> 2/sqrt(8); post 1 -> 2/sqrt(12)
    assert [(p["publication_record_id"], p["salton"]) for p in top] == [
        ("wordpress:1:post:2", 0.7071), ("wordpress:1:post:4", 0.7071), ("wordpress:1:post:1", 0.5774)]
    assert top[0]["shared_project_keys"] == ["jones2021", "smith2020"]
    assert top[1]["shared_project_keys"] == ["sclib", "smith2020"]  # a Library record matches by record id
    # www. and scheme folded (B3 rule): the project URL matches post 3's reference, but one shared reference < 2
    assert "wordpress:1:post:3" not in [p["publication_record_id"] for p in top]
    assert out["cocitation_among_project_references"] == [
        {"a": "smith2020", "b": "jones2021", "co_citing_publications": 2, "publications": ["wordpress:1:post:1", "wordpress:1:post:2"]}
    ]
    overlap = {o["project_key"]: o["public_publications_citing"] for o in out["reference_overlap"]}
    assert overlap == {"smith2020": 3, "jones2021": 2, "report2019": 1, "sclib": 1}
    assert out["guardrails"]["project_context_sent_to_library"] is False
    text = json.dumps(out)
    assert "Secret project reference" not in text and "Unpublished" not in text  # titles never echoed


def test_min_shared_one_includes_single_overlaps(sealed):
    corpus = ca.fetch_public_corpus(loader=FakeLibrary(items()))
    ids = [p["publication_record_id"] for p in ca.analyse(PROJECT_COLLECTION, corpus, min_shared=1)["coupling_with_public_publications"]]
    assert "wordpress:1:post:3" in ids


def test_corpus_change_during_read_restarts_once_then_fails():
    ca.PAGE_LIMIT, old = 4, ca.PAGE_LIMIT
    try:
        ok = ca.fetch_public_corpus(loader=FakeLibrary(items(), fingerprints=["a" * 64, "b" * 64, "b" * 64, "b" * 64, "b" * 64]))
        assert ok["fingerprint_sha256"] == "b" * 64
        ca._cache.clear()
        flapping = FakeLibrary(items(), fingerprints=["a" * 64, "b" * 64, "c" * 64, "d" * 64])
        with pytest.raises(Exception) as exc:
            ca.fetch_public_corpus(loader=flapping)
        assert getattr(exc.value, "status_code", None) == 503
    finally:
        ca.PAGE_LIMIT = old


def test_cache_avoids_refetching_within_the_hour():
    lib = FakeLibrary(items())
    clock = [1000.0]
    ca.fetch_public_corpus(loader=lib, now=lambda: clock[0])
    n = len(lib.urls)
    clock[0] += 10
    ca.fetch_public_corpus(loader=lib, now=lambda: clock[0])
    assert len(lib.urls) == n
    clock[0] += ca.CACHE_SECONDS
    ca.fetch_public_corpus(loader=lib, now=lambda: clock[0])
    assert len(lib.urls) > n


def test_contract_fixture_from_the_library_b4_branch_parses():
    page = json.loads(FIXTURE.read_text())  # produced by the Library B4 route on synthetic records
    ca._cache.clear()
    corpus = ca.fetch_public_corpus(loader=lambda url: page)
    assert corpus["rows"] and all(set(r) == {"citing_record_id", "cited_record_id", "identifier_type", "identifier_value", "relation_type"}
                                  for r in corpus["rows"])


def test_route_disabled_by_default(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.delenv("SC_WORKSPACE_CITATION_ANALYSIS", raising=False)
    app = FastAPI()
    app.include_router(ca.build_router({"subject": lambda r: "u", "project": None, "session": None, "headers": {}}))
    assert TestClient(app).get("/citations/projects/p1/analysis").status_code == 404


def test_core_run_record_carries_fingerprints_not_references(sealed):
    corpus = ca.fetch_public_corpus(loader=FakeLibrary(items()))
    out = ca.analyse(PROJECT_COLLECTION, corpus)
    run = ca.run_record(out, PROJECT_COLLECTION, completed_at="2026-12-03T00:00:00Z")
    assert run["provider_profile"]["execution_host"] == "workspace"
    assert run["analytical_result_provenance"]["boundary"]["human_review_required"] is True
    text = json.dumps(run)
    for secret in ("10.1000/a", "example.org/report", "Secret", "smith2020"):
        assert secret not in text
    again = ca.run_record(out, PROJECT_COLLECTION, completed_at="2026-12-03T00:00:00Z")
    assert again == run  # deterministic for the same bibliography, corpus and time
