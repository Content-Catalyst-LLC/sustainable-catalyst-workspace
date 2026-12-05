# SC-RI-01: Research intelligence in the project dashboard

Status: **branch development, draft, disabled by default.** Nothing is deployed.

To enable it, set `SC_WORKSPACE_RESEARCH_INTELLIGENCE=1`. The analysis also needs B5's `SC_WORKSPACE_CITATION_ANALYSIS=1`.

While the flag is off:
- the dashboard is byte-identical to before;
- the routes return 404.

This is the user interface for R5.2a (project citation analysis), which was missing. It is built on B5, R4 and the
shared renderer (SC-019).

## What a researcher can do

The new **Research intelligence** tab on a research project has seven views.

| View | What it shows |
|---|---|
| Literature | Every collected source with its identifier, public citers, co-citations, related publications and the fields that cite it. Filterable. |
| Shared and influential | Sources ranked by public citing publications, then by co-citation within the project. Each has a plain-language reason. |
| Relationships | Bibliographic coupling with public Library publications (Salton, Jaccard and IDF), and co-citation pairs among the project's sources. Any related publication can be added to the project through Citation Studio. |
| Interdisciplinary | Field mix, bridging sources (cited in two or more fields) and cross-field co-citation. Topic communities appear here only when released under RT-6. |
| Network | The project citation network drawn by the shared renderer. Documented citations are solid lines; analytical relationships are dashed. Selecting a node opens its record. |
| Methods and limits | Measures, parameters, coverage and uncertainty, limitations, provenance fingerprints, guardrails and the Core run record. |
| Save and export | Saves the analysis to the project as a JSON file (results, parameters, fingerprints and the Core run, enough to reproduce it) and a CSV of related publications. Both files are immutable project files. |

**Source records.** Every source opens its Citation Studio record, with:
- the formatted reference;
- its provenance;
- links to the Library publication, the DOI or the source page;
- a link to the project library.

## Reuse (SC-009)

No new engine, store, renderer or application was added.

| Need | Reused |
|---|---|
| The project's literature | Citation Studio collection, `reference`, `in_text` and `import-library` |
| The measures | B5 `citation_analysis` (`fetch_public_corpus`, `analyse`, `run_record`) over the pinned `sc_library_analysis` |
| Public titles, fields and series | R4 `project_discovery.catalogue()`, built from the Library's public manifest |
| The network | Vendored runtime v3.84.0 in `backend/app/static/sc-shared-research-graph/`, plus `shared_research_graph_contract.normalize_graph` |
| Saving results | The dashboard's own artifact store (`object_store.store_artifact`) |
| Topic communities | The Library's `sc-library-topic-communities/1.0` result, through `research_intelligence.community_source` |

**Shared renderer.** The vendored copy is byte-identical to the package and is checked against its lock with
`vendor_runtime.py verify`. When a copy differs from the lock, the page draws no network and lists the relationships
instead.

**Topic communities.** These are deferred until RT-6 is authorized. In production, `community_source` stays unset.

## Privacy and authority

These are unchanged from B5 and R4.

- **Outbound traffic.** The only outbound reads are the public corpus pages and the public manifest. Both are identical
  for every project and user. The tests record every outbound request.
- **Project data stays in Workspace.** This covers the project's references, question and context.
- **Results are not stored by default.** They are computed on request and saved only when the owner saves them, and
  then privately in the project.
- **Authorities stay where they are.** Citation Studio holds the project's sources; the Library holds publications and
  citations. Workspace computes in process and records nothing back to the Library.

## Base branch

This branch is B5 (#94) with R4 (#92) and the shared runtime package (#96) merged in. Those three merge cleanly pairwise.

It can merge only after them, in the roadmap order:
1. RT-3 #34;
2. #93 (re-pinned);
3. #94, #92, #95 and #96;
4. this branch.

## Evidence

- `backend/tests/test_sc_ri01_research_intelligence.py`: 11 tests on synthetic projects and a synthetic Library.
- **Full suite:** the same 217 failures as `main` (pre-existing); no new failures.
- **Local prototype:** `dev/sc-ri-01/serve.py` runs the real router on SQLite, using a local reference extraction
  served through the B4 contract and an optional local D-J community result. Corpus-derived data stays local and is
  never committed.
