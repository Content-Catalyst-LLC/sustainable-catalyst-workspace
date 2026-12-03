# SC-DISCOVERY-01 B5: project citation analysis

Status: **branch development, draft, disabled by default** (`SC_WORKSPACE_CITATION_ANALYSIS=1` enables the route).
Nothing is deployed.

## What it does

`GET /api/reporting/citations/projects/{project_id}/analysis?min_shared=2` compares a project's Citation Studio
collection with the public Library corpus. It returns three things:

- **Bibliographic coupling.** Which public publications share references with the project. Measures are Salton,
  Jaccard and IDF-weighted, with the shared project citation keys listed.
- **Co-citation.** Which of the project's references are cited together by public publications.
- **Reference overlap.** How many public publications cite each of the project's references.

It also reports identifier coverage:
- text-only references cannot be compared and are counted as such;
- references cited by more than 50 publications are flagged as foundational and excluded from coupling. This is the
  B3 rule, unchanged.

## Reuse (SC-009, SC-010, SC-011, SC-015)

| Need | Reused |
|---|---|
| Project references | Citation Studio collection (`citation_studio.collection`, SC-CITE-01) |
| Public citations | Library `GET /api/library/v1/citations` (B4, `sc-library-corpus-citations/1.0`) through the existing hardened public client (`library_discovery_v3841._fetch`: certified origin, no redirects, 1 MB cap) |
| Measures and reference identity | `sc_library_analysis.shared_references` at the pinned Library commit (no copy) |
| Run provenance | `sc_library_analysis.core_conformance.provider_run`, host `workspace` (Core computational-provider contract) |

## Privacy boundary

- **Outbound traffic.** The only request is the public corpus read. Its parameters are `relation`, `after` and
  `limit`, and they are identical for every project and user. Tests record every outbound URL and assert this.
- **Project references stay in Workspace.** They enter the computation as one anonymous citing record, in process,
  with sockets blocked in the tests.
- **Nothing is stored.** Results are not persisted.
- **Run record.** It carries content hashes of the bibliography and the corpus, never the references themselves.

## Evidence (local, 2026-12-03)

- **Unit tests:** 8 tests on synthetic fixtures, plus a contract fixture produced by the Library B4 code. No
  regressions against the base branch.
- **End-to-end run.** Workspace was run against the B4 route, served locally over the 26,193 public `cites` citations
  of the local corpus:

| Measure | Result |
|---|---|
| Corpus read | 27 pages, 2.3 s |
| Analysis | 0.4 s |
| Cached re-read | about 0 s |
| Largest page | 774 KB, under the 1 MB client cap |

## Remaining gaps

- **Page size margin.** At 1,000 rows per page the largest page is 77% of the client's 1 MB cap. Unusually long
  identifiers could exceed it. Before release, decide between a smaller page and a raised cap.
- **Cache scope.** The in-process cache is per worker.
- **No user interface.** There is no UI yet; this is the API only.
