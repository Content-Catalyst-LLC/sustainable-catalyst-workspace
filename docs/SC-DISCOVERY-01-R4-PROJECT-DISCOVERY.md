# SC-DISCOVERY-01 · R4: Workspace research discovery ("Suggested for this project")

Status: **local prototype on a feature branch; not deployed; off by default** (`SC_WORKSPACE_PROJECT_DISCOVERY`).
Builds on the Library's SC-DISCOVERY-01 R1–R3 engine. It adds no new application, recommendation engine,
knowledge graph or resource catalogue.

## 1. Existing capabilities and dependencies

| Capability | What exists in Workspace today | Used by R4 | Notes / gaps |
|---|---|---|---|
| Research project metadata | `research_projects.py`: revisioned project registry; profile `sc-research-project-profile/1.0` (title, research area, project type, status, milestones). Owner-scoped (`user_key`) | Yes: the project the panel belongs to; owner checks | Research area is coarse (4 institutional areas or a custom one) |
| Research questions and objectives | Profile `researchQuestion`, `objectives[]` (Overview tab, revisioned) | Yes, **only when the researcher ticks them** | Private text; matched only inside Workspace |
| Saved publications and references | Citation Studio collection `sc-citation-collection` in the project package. Library imports carry `provenance.libraryRecordId` (= Library catalogue id), revision and content hash | Yes: the strongest signal (selected references seed the engine's own related lists) | References from RIS/JSON/DOI files have no Library id. They can be matched only by text, so they are not used yet |
| Citation Studio integration | `POST …/citations/projects/{id}/import-library` (owner, revision-checked; the record is re-verified as published and public with the Library) | Yes: **"Add to project" is this existing import** | No new write path |
| Research topics and disciplines | No structured field. Only the research area and project type | Yes, as explicitly typed **topics** matched against the Library's fields, series and tags | Gap: a controlled vocabulary picker (Library fields and series) is phase R4.2 |
| Research methodologies | No structured field. `projectType` = `data-methods` is coarse | Not yet | Methods become recommendable when knowledge-base research protocols qualify (R3 `method` type; 0 qualify today) |
| Datasets and data sources | Project files with role `data`; scientific objects of kind `dataset`; Notebook Desk datasets | Not used | Filenames and dataset metadata are private and weak signals. Considered only if datasets gain descriptive metadata (R4.4) |
| Computational tools and applications | Notebook Desk (R/Julia/Python runtimes), Workbench outputs, Reporting/Publication Studio | Not used | No public catalogue of tools exists to recommend from. Out of scope until one does |
| Evidence and analytical workflows | Unified research context, investigation workspaces, execution provenance, study packages | Not used | Rich but private. Using it would mean analysing private material; not proposed |
| Institutional and collaborative permissions | Single-owner projects (`user_key` primary key); session auth (Identity); strict write Origin; handoffs are explicit packets. No shared-project or tenant model in the project registry | Yes: every route is owner-scoped like the dashboard | When shared projects exist, discovery must follow their read permission (acceptance criterion S2) |

**Library dependency:** the public manifest `GET /api/library/v1/recommendations/manifest`
(`sc-library-recommendation-manifest/1.0`, Library PR #28). It is not in production yet; R4 cannot go live before
the Library R1 backend is released. The Workspace reaches the Library only through the existing certified-origin
client (`library_discovery_v3841`: https, fixed host, no redirects). It is disabled until that origin is configured.

## 2. Architecture

```
Project dashboard → Library tab → "Suggested for this project"   (flag SC_WORKSPACE_PROJECT_DISCOVERY; page byte-identical when off)
   researcher ticks context: Library references in the project · research question · objectives · typed topics
        │ POST …/research-projects/api/projects/{id}/discovery/context   (owner, write Origin, revision check)
        │   → stored as a "research-discovery-context" object in the project package (a new project revision)
        │ GET  …/research-projects/api/projects/{id}/discovery            (owner only)
        ▼
Workspace backend: app/project_discovery.py
   Library manifest  ← one public GET, identical for every caller, no parameters; cached 15 min in process
   selected references → the engine's own related list for each reference (scores, reason codes)
   question / objectives / topics → matched in Workspace against titles + tags (TF-IDF, ≥ 2 shared terms),
                                    and exact topic = field / series / tag
   fuse (sum), drop items already in the project (id or URL), series diversity, top 8
   every result: catalogue URL, field, series, reasons (basis = which context item) and evidence class
        ▼
"Add to project" → existing Citation Studio import-library (re-verifies the record with the Library)
```

**Evidence classes:** `classification` (same series or field; topic named as a field or series) and `inferred` (shared
tags, similar wording, matched terms). Every result is shown as **Suggested**. The manifest carries no recorded
relationships, so nothing is presented as an established relationship. The list ends with that statement.

## 3. Privacy and security model

| Requirement | How it is met |
|---|---|
| Respect Workspace permissions and tenant boundaries | Same owner scoping as the dashboard (`_subject`, `_project`). Another owner's project is 404. Writes need the strict Origin and the current project revision. Selected references must already be in the project |
| Private activity never influences public recommendations | The Library is only ever read (the public manifest). Nothing is written to, logged at, or sent to the Library. Public rankings are computed by the Library from public content alone |
| No exposure of unpublished research or confidential metadata | The question, objectives, topics and references stay in Workspace. The Library request has no parameters. Results are public Library records only |
| Public device-local personalization stays separate | R2 (Library pages, device-only) and R4 (Workspace, signed-in, project-based) share no storage, identifiers or code paths. Nothing is imported from R2 |
| No external AI services or paid infrastructure | Pure Python on the existing Workspace process. No embeddings, no new service or store |

## 4. Prototype and evaluation (local, synthetic)

`dev/sc-discovery-01-r4/serve.py` runs the real Workspace router on a throwaway SQLite database. It has four
synthetic research projects and a second researcher, and is connected to the local SC-DISCOVERY-01 Library stack.
`dev/sc-discovery-01-r4/evaluate.py` builds synthetic projects from Library series: two references, with the rest of
the series held out.

| Measure (46 synthetic projects) | R4, two selected references | Baseline: one reference, engine list |
|---|---|---|
| Results per list | 7.54 | 6.28 |
| Held-out series members found per list | **4.24** | 2.85 |
| Results connected to the references (same series or shared tag) | **88.5 %** | 77.9 % |
| Cross-field results | 15.6 % | 13.8 % |
| Distinct series per list | 3.78 | 3.52 |
| Distinct records reachable | 329 | 274 |
| Duplicates / references suggested back / empty lists | 0 / 0 / 0 | 0 / 0 / 0 |
| Explanations re-checked against the catalogue | **956 / 956 true** | |
| Ranking time p50 / p95 | 0.36 / 1.68 ms | |

**Question only** (no references; a series member's title is used as the question, and that article is removed
from the catalogue first, leave-one-out, 46 projects):

| | Text match only | With anchors (R4.0b) |
|---|---|---|
| Results per list | 7.28 | 7.41 |
| Same-series results per list | 2.22 | **2.39** |
| Same field | 53.7 % | **58.7 %** |
| Shares a tag with the article | 49.6 % | 51.3 % |
| Empty lists | 1 | 1 |
| Explanations verified | 335 / 335 | 1,075 / 1,075 |

Anchors: the strongest text matches (at least 3 shared terms, or cosine ≥ 0.30; up to 3) contribute their Library
related lists at weight 0.8 × cosine. Those lists are built by the Library from full public article text, so a short
question reaches past titles and tags. Each such suggestion names its anchor ("Related to X, which matches your
research question"). Anchors are not used for reference-seeded lists, which are unchanged. Parameters were chosen by
a small sweep (weights 0.35–3.0, thresholds 0.20–0.30, 3–5 anchors). Gains beyond this setting were flat. The gain is
modest. Question-only matching stays weaker than reference-seeded matching while the manifest carries no abstracts
(decision R4.4).

**Realistic research questions** (`dev/sc-discovery-01-r4/questions.json`):
- 30 hand-written questions across 9 fields;
- each was labelled with its intended field and acceptable series before any results were seen;
- `evaluate_questions.py` runs the set and writes an owner review sheet (criterion Q2).

| 30 questions, question only | Start of 2026-12-03 | + question stopwords | + field coherence 1.0 (current) |
|---|---|---|---|
| Field precision P@3 | 0.747 | 0.759 | **0.816** |
| Field precision P@8 | 0.639 | 0.651 | **0.737** |
| Series precision P@8 | 0.483 | 0.491 | **0.547** |
| On-series result in top 3 | 0.933 | 0.933 | 0.933 |
| MRR of first on-series result | 0.834 | 0.851 | **0.884** |
| Empty lists | 1 | 1 | 1 |
| Explanations verified | 733/733 | 759/759 | 785/785 |

The leave-one-out title test above also improves with these changes: same-series hits per list 2.39 → 2.50, same field
58.7 → 62.3 %. Reference-seeded lists are unchanged.

- **Question stopwords:** generic research-question vocabulary ("drive", "affect", "make", "role", …) is ignored, in the
  question and objectives only. Article vectors are unchanged.
- **Field coherence:** a ranking-only factor, `score × (1 + 1.0 × share of the context's direct text-match weight in
  the item's field)`. It reorders; it never adds or removes a suggestion or changes an explanation (tested).
  - The cost to interdisciplinary questions was measured on 6 cross-field questions: distinct fields per list fall from 3.33 to 2.67 at weight 1.0 (2.50 at 2.0).
  - Both named fields still appear in each list, which is why 1.0 was chosen over 2.0, even though 2.0 scores slightly higher.
- **Tried and rejected:**
  - tag-phrase matching from the question: it lowered field precision and filled honest empty lists with weak matches;
  - two-letter terms ("pH", "AI"): no gain.
- **The one empty list is correct.** The antibiotic-resistance question has no coverage in the Library (no article
  title or tag mentions antibiotics or bacteria). The panel says "No suggestions for this context" rather than forcing a weak match.

**Research workflow loop** (simulated):
- Start from the question. Each round the researcher adds the highest-ranked on-series suggestion through
  "Add to project", then selects every added reference plus the question.
- Over 5 rounds, 29 of 30 questions collect 5 on-series references; the one that stalls is the uncovered question.
- The accepted item is first in the list 83 % of the time (mean rank 1.21).
- End to end through the prototype's real routes and the real Citation Studio import:
  - first request about 250 ms (manifest load), then 2 ms per request;
  - imports take 9–13 ms;
  - added references are never suggested back.
- Finding: accepting suggestions blindly drifts, because each accepted item becomes context. For the ocean-pH question, an
  off-target first pick (a climate-model article) pulled the next rounds toward modelling. Good first results therefore
  matter more than per-list metrics suggest, and the explanation line is what lets a researcher reject a weak first pick.

**R4.4 evidence (simulated offline, local stack only):**
- Method: each article's 12/25/50 most distinctive full-text terms were added to the catalogue, standing in for a public abstract-terms column.
- Gains are small:
  - series P@8 +0.005;
  - on-series in top 3: 0.933 → 0.967;
  - the ocean-pH question's target moves from rank 5 to 2.
- The remaining question-only errors are vocabulary gaps (for example "seawater", "dioxide", "pH" appear in no title or tag) and topic breadth, more than ranking.
- Recommendation: **defer R4.4.** Don't change the public manifest for this. Revisit after the owner reviews real projects (Q2).

End to end through the dashboard API: about 15 ms warm. The first request after a cache expiry fetches and parses
the manifest: about 0.4 s locally, 0.9 MB.

Tests: `backend/tests/test_sc_discovery01_r4_project_discovery.py` (21). They cover:
- flag off: routes 404 and the page is byte-identical;
- the panel's placement;
- no context means no Library request;
- reference-seeded and question/topic suggestions, with evidence;
- the manifest URL is the same and parameterless for everyone;
- "Add to project" through the real import;
- only the project's own references can be selected;
- owner isolation, write Origin and revision checks;
- the Library being unavailable;
- manifest validation;
- the saved context is revisioned and leaves the research profile untouched;
- anchor expansion names its anchor and never suggests project items back;
- field coherence only reorders;
- privacy:
  - the manifest request is a bodiless GET with only `Accept` and `User-Agent`, and no cookies, credentials or project data;
  - no question, objective or topic text appears in any log record (P2);
- isolation:
  - a reference from one of an owner's projects can't be selected in another of their projects;
  - one project's context never appears in another's;
  - signed-out writes get 401, another owner's writes get 404, and the revision is unchanged;
- Citation Studio:
  - a stale revision gets 409;
  - a record the Library no longer reports as public gets 404, and the project is unchanged;
  - adding the same record twice keeps one reference.

Regression suites pass: research projects, Citation Studio, Library discovery and the Reporting Studio routes (100 tests).

| Desktop | Mobile 375 px |
|---|---|
| ![desktop](sc-discovery-01-r4/r4-desktop.jpg) | ![mobile](sc-discovery-01-r4/r4-mobile-375.png) |

Browser checks:
- contrast is 6.58:1 or better for all panel text;
- checkboxes are wrapped in labels;
- the result list is labelled by the panel heading;
- every "Add to project" button names its record;
- the first reason is shown and the rest sit in a native "N more reasons" disclosure (keyboard and screen-reader
  operable). This is the mobile length fix from R4.1;
- title links announce "(opens in a new tab)";
- after "Add to project", focus returns to the panel heading and the status names the added record;
- no horizontal overflow at 375 px;
- no console errors.

"Add to project" was verified in the browser. The record is imported and verified, leaves the suggestions, and appears
as an unticked context option.

## 5. Acceptance criteria (before any production activation)

**Security and permissions**
- S1: owner-only access on every route. Another owner gets 404; signed out gets 401 (pages redirect to sign-in).
- S2: if shared projects are introduced, discovery follows the project's read permission and never broadens it.
- S3: writes need the strict Origin and the current revision. Only the project's own Library references can be selected.
- S4: the Library client keeps the certified origin, no redirects and a size cap (8 MB).
- S5: no new secrets, services or stores.

**Privacy**
- P1: the only Library request is the parameterless public manifest, verified by a test and by an access-log check at release.
- P2: no project data in logs.
- P3: nothing is written outside the project package.
- P4: no R2 data is read.
- P5: the panel states what is used and that nothing is sent.

**Accessibility**
- A1: WCAG 2.2 AA contrast.
- A2: labelled controls, list semantics, named buttons.
- A3: status messages in a live region.
- A4: keyboard-only flow and visible focus.
- A5: VoiceOver pass on the production build.
- A6: no horizontal scroll at 320 and 375 px.

**Performance**
- F1: warm request p95 ≤ 150 ms; manifest refresh ≤ 2 s.
- F2: the dashboard's other tabs are unaffected when the Library is slow or down. The panel shows a calm "unavailable" state, never a 5xx.
- F3: memory for the cached catalogue ≤ 50 MB per process.

**Quality**
- Q1: explanation accuracy 100 % (re-verified against the catalogue).
- Q2: owner review of 4 real projects. At least 80 % of suggestions are rated relevant and none are rated misleading.
- Q3: no duplicates; nothing already in the project is suggested.

**Rollback**
- R1: unset the flag. The panel and routes disappear and the dashboard is byte-identical.
- R2: saved contexts stay as inert project objects. They can be ignored or removed in a later revision.

## 6. Roadmap

| Phase | Scope | Depends on |
|---|---|---|
| R4.0 (this branch) | Panel, explicit context (references, question, objectives, topics), manifest-based matching, existing import | Library R1 backend + manifest in production; certified origin configured |
| R4.1 | Workspace staging; owner review on real projects; VoiceOver (shorter explanations on mobile: done on this branch) | R4.0 |
| R4.2 | Topic picker from the Library's own fields and series (controlled vocabulary) instead of free text | R4.1 |
| R4.3 | Research resources (foundation documents, knowledge-base protocols as methods, Hub articles) once the Library R3 types are live. Needs a resource section in the manifest | Library R3 release; KB guides qualifying |
| R4.4 (optional, decision) | Richer text matching: an abstract-terms column in the public manifest (Library change, public data only) | Owner decision |

## 7. Open decisions

1. Should the Library manifest gain public abstract terms to strengthen question-based matching (R4.4)?
2. Should references from non-Library sources (DOI, RIS) participate by title text? This is private text, matched only in Workspace.
3. Placement beyond the project Library tab, for example a project overview card.
