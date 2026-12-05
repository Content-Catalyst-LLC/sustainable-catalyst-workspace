"""SC-DISCOVERY-01 B5: project citation analysis in Workspace (SC-010, SC-011, SC-015).

Bibliographic coupling, co-citation and reference overlap between a project's Citation Studio collection and the
public Library corpus, computed **inside Workspace** with the Library's pinned ``sc_library_analysis`` package.

Privacy boundary
- The only outbound request is the Library's public corpus citation read (``GET /api/library/v1/citations``), whose
  sole parameters are ``relation``, ``after`` and ``limit``. It is identical for every project and user, so nothing
  about a project (identifier, references, question or interests) leaves Workspace. It goes through the existing
  hardened public Library client (certified origin, no redirects, size cap).
- The project's references enter the computation as one anonymous citing record (``PROJECT``) in this process.
  Results are returned to the caller and are not persisted or sent anywhere.

Reuse: Citation Studio's collection (``citation_studio.collection``) is the source of the project's references; the
measures are ``shared_references.shared_reference_measures`` and ``reference_identity`` (the B3 rules, unchanged);
Core-conformant run records come from ``core_conformance`` (host ``workspace``). Disabled unless
``SC_WORKSPACE_CITATION_ANALYSIS=1``.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import threading
from datetime import datetime, timezone
import time
from collections import Counter
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

SCHEMA = "sc-workspace-citation-analysis/1.0"
CORPUS_SCHEMA = "sc-library-corpus-citations/1.0"
CORPUS_PATH = "/api/library/v1/citations"
PROJECT = "sc-workspace:project-bibliography"  # never the project id
PAGE_LIMIT = 500    # SC-RI-01 decision: largest measured 500-row page is about half the client's 1 MB cap
MIN_PAGE_LIMIT = 25  # adaptive floor: a page this small that still exceeds the cap is a Library defect, not paging
MAX_PAGES = 400
CACHE_SECONDS = 3600  # matches the Library's Cache-Control
_cache: dict[str, Any] = {}
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get("SC_WORKSPACE_CITATION_ANALYSIS", "") == "1"


def fetch_public_corpus(*, loader: Callable | None = None, relation: str = "cites", now: Callable = time.time) -> dict:
    """All public corpus citation rows, paged, with a consistent corpus fingerprint. Cached in process for an hour."""
    with _lock:
        hit = _cache.get(relation)
        if hit and now() - hit["fetched_at"] < CACHE_SECONDS:
            return hit
    for _attempt in range(2):  # restart once if the corpus changes while paging
        rows, after, fingerprint, pages, limit = [], 0, None, 0, PAGE_LIMIT
        while True:
            page, limit = _page(after, relation, loader, limit)
            if page.get("schema") != CORPUS_SCHEMA:
                raise HTTPException(502, detail="Unexpected Library corpus citation contract")
            fp = page["corpus"]["fingerprint_sha256"]
            if fingerprint is None:
                fingerprint = fp
            elif fp != fingerprint:
                break  # corpus changed mid-read
            for item in page["items"]:
                cited = item["cited"]
                rows.append({"citing_record_id": item["citing_record_id"], "cited_record_id": cited["record_id"],
                             "identifier_type": cited["identifier_type"], "identifier_value": cited["identifier_value"],
                             "relation_type": item["relation_type"]})
            pages += 1
            nxt = page["page"]["next_after"]
            if nxt is None:
                result = {"rows": rows, "fingerprint_sha256": fingerprint, "pages": pages,
                          "citations": page["corpus"]["citations"], "fetched_at": now()}
                if len(rows) != page["corpus"]["citations"]:
                    raise HTTPException(502, detail="Library corpus read incomplete")
                with _lock:
                    _cache[relation] = result
                return result
            if pages >= MAX_PAGES:
                raise HTTPException(502, detail="Library corpus larger than the configured read limit")
            after = nxt
    raise HTTPException(503, detail="Library corpus changed during the read; retry")


def _oversized(exc: HTTPException) -> bool:
    cause = exc.__cause__
    return isinstance(cause, ValueError) and str(cause) == "Oversized response"


def _page(after: int, relation: str, loader: Callable | None, limit: int) -> tuple[dict, int]:
    """One keyset page and the page size that worked. If a page breaks the public client's 1 MB cap, retry the same
    position with half the rows (keyset paging makes a smaller page from the same ``after`` exact, so nothing is
    skipped or read twice); the smaller size is kept for the rest of the read."""
    from .library_discovery_v3841 import _fetch
    while True:
        try:
            return _fetch(CORPUS_PATH, {"relation": relation, "after": after, "limit": limit}, loader=loader), limit
        except HTTPException as exc:
            if not _oversized(exc) or limit <= MIN_PAGE_LIMIT:
                raise
            limit = max(MIN_PAGE_LIMIT, limit // 2)


def project_rows(collection: dict) -> tuple[list[dict], dict]:
    """Citation Studio items as citation rows of the anonymous project record, with identifier coverage."""
    rows, kinds = [], Counter()
    for item in collection.get("items", []):
        prov = item.get("provenance") or {}
        if prov.get("libraryRecordId"):
            row = {"cited_record_id": prov["libraryRecordId"], "identifier_type": "url", "identifier_value": item.get("url") or ""}
            kinds["library-record"] += 1
        elif item.get("doi"):
            row = {"cited_record_id": None, "identifier_type": "doi", "identifier_value": item["doi"]}
            kinds["doi"] += 1
        elif item.get("url"):
            row = {"cited_record_id": None, "identifier_type": "url", "identifier_value": item["url"]}
            kinds["url"] += 1
        else:
            kinds["text-only (not comparable)"] += 1
            continue
        rows.append({"citing_record_id": PROJECT, "relation_type": "cites", "project_key": item.get("key"), **row})
    return rows, {"items": len(collection.get("items", [])), "by_identifier": dict(sorted(kinds.items())),
                  "comparable": len(rows)}


def analyse(collection: dict, corpus: dict, *, min_shared: int = 2, max_citers: int = 50) -> dict:
    """Coupling of the project with public publications, co-citation among its references, and reference overlap."""
    from sc_library_analysis.shared_references import reference_identity, shared_reference_measures
    proj, coverage = project_rows(collection)
    key_of = {reference_identity(r): r["project_key"] for r in proj if reference_identity(r)}
    corpus_rows = corpus["rows"]
    # Coupling: the project is one more citing record; only pairs that include it are reported.
    coupling = shared_reference_measures(corpus_rows + proj, min_shared=min_shared, max_citers=max_citers, limit=10**9)
    project_pairs = []
    for x in coupling["coupling"]["items"]:
        if PROJECT in (x["a"], x["b"]):
            other = x["b"] if x["a"] == PROJECT else x["a"]
            project_pairs.append({"publication_record_id": other, "shared_references": x["shared"],
                                  "salton": x["salton"], "jaccard": x["jaccard"], "idf": x["idf"],
                                  "shared_project_keys": sorted(key_of.get(e, e) for e in x["evidence"])})
    project_pairs.sort(key=lambda p: (-p["salton"], -p["shared_references"], p["publication_record_id"]))
    # Co-citation among the project's own references, counted in the public corpus only (the project is not a citer).
    cocit = shared_reference_measures(corpus_rows, min_shared=min_shared, max_citers=max_citers, limit=10**9)
    project_ids = set(key_of)
    co = [{"a": key_of[x["a"]], "b": key_of[x["b"]], "co_citing_publications": x["count"], "publications": x["evidence"]}
          for x in cocit["cocitation"]["items"] if x["a"] in project_ids and x["b"] in project_ids]
    # Reference overlap: how many public publications cite each project reference.
    citers: dict[str, set] = {}
    for r in corpus_rows:
        ident = reference_identity(r)
        if ident in project_ids:
            citers.setdefault(ident, set()).add(r["citing_record_id"])
    overlap = sorted(({"project_key": key_of[i], "public_publications_citing": len(c)} for i, c in citers.items()),
                     key=lambda o: (-o["public_publications_citing"], o["project_key"]))
    hubs = {h for h in coupling.get("hubs", [])}
    return {
        "schema": SCHEMA,
        "coverage": {**coverage, "found_in_public_corpus": len(overlap),
                     "foundational_project_references": sorted(key_of[h] for h in hubs if h in key_of)},
        "parameters": {"min_shared": min_shared, "max_citers": max_citers, "relation": "cites"},
        "coupling_with_public_publications": project_pairs,
        "cocitation_among_project_references": sorted(co, key=lambda c: (-c["co_citing_publications"], c["a"], c["b"])),
        "reference_overlap": overlap,
        "corpus": {"fingerprint_sha256": corpus["fingerprint_sha256"], "citations": corpus["citations"]},
        "interpretation": coupling["interpretation"],
        "guardrails": {"project_context_sent_to_library": False, "results_persisted": False,
                       "agreement_inferred": False, "external_works_presented_as_library_works": False},
    }


def run_record(result: dict, collection: dict, *, completed_at: str | None = None) -> dict:
    """Core computational-provider run record (host ``workspace``) for one analysis; fingerprints only, no references."""
    from sc_library_analysis import core_conformance as cc
    proj, _ = project_rows(collection)
    from sc_library_analysis.shared_references import reference_identity
    bib = hashlib.sha256(json.dumps(sorted(filter(None, (reference_identity(r) for r in proj)))).encode()).hexdigest()
    return cc.provider_run(
        "shared-reference-measures", result, host="workspace",
        inputs=[{"input_id": "in:corpus", "object_ref": "sc-library:corpus-citations:cites", "role": "public-corpus",
                 "content_hash": result["corpus"]["fingerprint_sha256"]},
                {"input_id": "in:bibliography", "object_ref": PROJECT, "role": "project-bibliography", "content_hash": bib}],
        runtime_version="CPython " + platform.python_version(), library_commit=os.environ.get("SC_LIBRARY_ANALYSIS_COMMIT", "pinned"),
        completed_at=completed_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        parameters=result["parameters"], requested_by_product="sustainable-catalyst-workspace")


def build_router(deps: dict[str, Callable]) -> APIRouter:
    """``deps``: subject, project, session, headers (as Citation Studio); optional ``library_loader`` for tests."""
    from .citation_studio import collection
    router = APIRouter(prefix="/citations", tags=["Citation analysis"])

    @router.get("/projects/{project_id}/analysis")
    def project_citation_analysis(project_id: str, request: Request, min_shared: int = 2):
        if not enabled():
            raise HTTPException(404, detail="Not found")
        if min_shared not in (1, 2, 3):
            raise HTTPException(422, detail="min_shared must be 1, 2 or 3")
        owner = deps["subject"](request)
        with deps["session"]() as db:
            current = collection(deps["project"](db, owner, project_id).package)
        corpus = fetch_public_corpus(loader=deps.get("library_loader"))
        result = analyse(current, corpus, min_shared=min_shared)
        return JSONResponse({**result, "core_run": run_record(result, current)}, headers=deps["headers"])

    return router
