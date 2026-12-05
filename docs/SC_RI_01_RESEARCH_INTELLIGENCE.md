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

## Phase 2: integration and usability (2026-12-04)

### Navigation
Every source and related publication opens its record (a dialog listing the Citation Studio source with its links, or
the Library publication with its measures). From a record, a ranked source, a bridging source or a related publication,
**Show in network** draws that item's neighbourhood with the authoritative shared renderer. **Show the whole network**
returns to the full view. Selecting a network node opens its record. Focus returns to the control that opened a dialog.
The renderer package is unchanged: the focused view is a subgraph passed to its public `render()` call.

### Explanations
`MEASURES` in `research_intelligence.py` defines bibliographic coupling, co-citation, reference overlap, influence and
fields. Each entry has a formal definition, a plain-language explanation, a worked example and its limitations. Each
view shows the relevant entry in a collapsible "What does this show?" section; **Methods and limits** lists them all.
The same text is saved in the JSON export, so a saved analysis carries its own explanation.

### Filters
Related publications can be filtered by Library field, publication series, relationship strength (Salton ≥ 0.10, 0.20,
0.30 or 0.50) and minimum shared sources, and ordered by Salton, Jaccard, IDF-weighted or shared count. The network can
draw the filtered set (strongest 15, 30 or 60 first). Selecting a field in Interdisciplinary applies it as a filter.
Literature can be filtered by text and by the field the source is cited in. Filters are presentation only: they never
change the computed or saved results.

### Reproducible exports
The JSON export's `reproduce` block holds the parameters, the corpus fingerprint, the catalogue fingerprint, the
bibliography hash, the package versions (`sc_library_analysis`, renderer version and commit, schema) and
`resultsSha256`, a hash of the computed results. A fresh analysis of the same bibliography, corpus and parameters gives
the same `resultsSha256`; a different parameter gives a different one (tested).

### B5 decision: page size and the 1 MB response cap
Measured on the real Library B4 route (disposable environment, 26,193 `cites` rows from all 2,177 pages):

| limit | pages | largest page | share of 1,000,000-byte cap |
|---|---|---|---|
| 250 | 105 | 206 KB | 0.21 |
| 500 | 53 | 396 KB | 0.40 |
| 1000 | 27 | 780 KB | 0.78 |
| 2000 | 14 | 1.52 MB | over |

Largest single row: 1,407 bytes. Decision:
- `PAGE_LIMIT` is now **500** (was 1000). At 1000 the largest page already used 78% of the cap, and rows grow with
  provenance and titles. 500 leaves 2.5× headroom for one extra second on a full read.
- **Adaptive halving.** If a page still breaks the cap, the same keyset position is requested again with half the rows,
  down to 25. Keyset paging makes this exact: nothing is skipped or read twice. The smaller size is kept for the rest of
  the read. A single row too large for the cap at 25 rows fails closed (502), as before.
- The cap itself (1,000,000 bytes in the hardened public client) is unchanged.
- Boundary tests drive the real HTTP path: exactly 1,000,000 bytes is accepted, 1,000,001 is halved, a 2.6 KB-per-row
  corpus pages at 500 then 250, and an oversized single row fails closed.

### Disposable Library integration environment
`dev/sc-ri-01/library-env/env.sh up|status|down` makes a throwaway PostgreSQL clone of the local Library dev database.
It populates `library_citations` with the Library's own B1–B3 producer (`populate.py`, which calls
`ingest_publication_references` for each published page) and runs the real Library backend, so the prototype reads
the actual B4 route over HTTP (`serve.py --library-citations http://localhost:18497`). The full local run: 2,177 pages,
47,482 rows (26,193 cites and 21,289 recommends), 0 failures, 464 s. This matches the local extraction file's 26,193
citations exactly. It binds only to localhost, refuses non-localhost databases, and `down` removes the container and
its data.

### Demonstration projects
`serve.py` creates three projects, each built around one theme: a title, a research question, objectives and a reading
list. The reading list is the works most cited by that theme's Library series, parsed by Citation Studio's reference
parser and imported through Citation Studio. It also includes two of the theme's Library articles and one text-only note.
- Resilience of coastal social-ecological systems: Resilience Thinking and Risk & Resilience series.
- Sustainable development within planetary boundaries: Planetary Boundaries and Sustainable Development series.
- Accountable AI for decision support: Artificial Intelligence Systems, Decision Science and Behavioral Economics series.

### Viewport testing
`dev/sc-ri-01/viewport_check.py` drives headless Chrome over the DevTools protocol at 1366, 820, 390 and 320 px. It
opens every view, a source record and a focused network, and checks for page overflow, elements wider than the
viewport, unnamed controls, unlabelled fields, tab semantics and dialog fit. Result: no problems at any width.
Screenshots stay local.
