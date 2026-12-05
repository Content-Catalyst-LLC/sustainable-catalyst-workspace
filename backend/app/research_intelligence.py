"""SC-RI-01: project research intelligence in the Workspace research-project dashboard.

One integrated view of a project's collected literature: what the project has collected, how those sources relate to
each other and to public Library publications, which sources are shared and influential, where the literature crosses
fields, and the methods, provenance, limitations and uncertainty behind every result. Results can be saved to the
project as reproducible files.

Nothing here is a new engine, store or renderer (SC-009):

| Need | Reused |
|---|---|
| The project's literature | Citation Studio collection (``citation_studio.collection``, ``reference``, ``in_text``) |
| Coupling, co-citation, overlap, run record | B5 ``citation_analysis`` (``fetch_public_corpus``, ``analyse``, ``run_record``) over the pinned ``sc_library_analysis`` package |
| Public publication metadata and fields | R4 ``project_discovery.catalogue()`` (the Library's public recommendation manifest) |
| Topic communities | the Library's ``sc-library-topic-communities/1.0`` result (D-J), read through ``community_source``; deferred (RT-6) |
| Network drawing | the vendored, lock-verified shared research graph runtime v3.84.0 (SC-019) and ``shared_research_graph_contract`` |
| Saving results | the project's immutable artifact store (``object_store.store_artifact``), as the dashboard's own uploads |
| Adding a publication | Citation Studio ``import-library`` (as R4) |

Privacy boundary (unchanged from B5 and R4): the only outbound reads are the Library's public corpus citation pages and
its public manifest, both identical for every project and user. Project references, question and context stay in
Workspace. Analyses are computed on request and are not stored unless the owner saves them to the project.

Disabled unless ``SC_WORKSPACE_RESEARCH_INTELLIGENCE=1`` (the citation analysis also needs B5's flag). While off, the
dashboard is byte-identical and the routes return 404.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

SCHEMA = 'sc-workspace-research-intelligence/1.0'
EXPORT_SCHEMA = 'sc-workspace-research-intelligence-export/1.0'
COMMUNITY_SCHEMA = 'sc-library-topic-communities/1.0'
PROGRAMME = 'SC-RI-01'
GRAPH_PUBLICATIONS = 80      # related publications carried in the network data; the page draws a filtered subset
STATIC = Path(__file__).resolve().parent / 'static' / 'sc-shared-research-graph'
LOCK_SCHEMA = 'sc-shared-research-graph-runtime-lock/1.0'

router = APIRouter(prefix='/research-projects')

# Tests and local development inject these; production leaves them unset.
community_source: Callable[[], dict | None] | None = None  # D-J communities: deferred until RT-6 is authorised


def enabled() -> bool:
    return os.environ.get('SC_WORKSPACE_RESEARCH_INTELLIGENCE', '') == '1'


# Shared renderer (vendored copy, lock-verified; fail closed) ------------------------------------------------------

def renderer_assets(root: Path = STATIC) -> dict | None:
    """The runtime script and stylesheet text when both match the lock; otherwise None (lists only, no network)."""
    try:
        lock = json.loads((root / 'SHARED_GRAPH_RUNTIME_LOCK.json').read_text())
        if lock.get('schema') != LOCK_SCHEMA:
            return None
        out = {'version': lock.get('runtimeVersion'), 'workspaceCommit': lock.get('workspaceCommit')}
        for f in lock['files']:
            if f['role'] in ('runtime', 'styles'):
                raw = (root / Path(f['path']).name).read_bytes()
                if hashlib.sha256(raw).hexdigest() != f['sha256']:
                    return None
                out[f['role']] = raw.decode('utf-8')
        return out if 'runtime' in out and 'styles' in out else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


# The view ----------------------------------------------------------------------------------------------------------

def _authors(item: dict) -> str:
    names = [a.get('family') or a.get('literal') or '' for a in item.get('authors') or []]
    names = [n for n in names if n]
    return ', '.join(names[:3]) + (' et al.' if len(names) > 3 else '')


def _source_links(item: dict, pub: Any | None) -> list[dict]:
    links = []
    if pub is not None:
        links.append({'kind': 'library', 'label': 'Library publication', 'url': pub.url})
    if item.get('doi'):
        links.append({'kind': 'doi', 'label': 'DOI ' + item['doi'], 'url': 'https://doi.org/' + item['doi']})
    if item.get('url') and (pub is None or item['url'] != pub.url):
        links.append({'kind': 'url', 'label': 'Source web page', 'url': item['url']})
    return links


def _pub_view(pub: Any) -> dict:
    return {'recordId': pub.record_id, 'title': pub.title, 'url': pub.url, 'field': pub.field, 'series': pub.series,
            'published': pub.published}


def _community_index(result: dict | None, labels: dict[str, str] | None) -> dict | None:
    if not isinstance(result, dict) or result.get('schema') != COMMUNITY_SCHEMA:
        return None
    return {'memberships': result.get('publication_memberships') or {}, 'labels': labels or {},
            'method': result.get('method') or {}, 'fingerprint': result.get('input_fingerprint_sha256'),
            'limitations': list(result.get('limitations') or []), 'stability': result.get('stability_semantics'),
            'review': result.get('review_status') or 'pending-expert-review'}


MEASURES = [
    {'id': 'coupling', 'name': 'Bibliographic coupling',
     'definition': 'A public publication and this project cite the same sources. Salton = shared / √(refs_a × refs_b); '
                   'Jaccard = shared / union; IDF weights rarer shared sources more.',
     'plain': 'Two works that rely on the same sources are probably about related questions. The more sources they '
              'share, relative to how many each cites, the stronger the link.',
     'example': 'If this project cites 10 sources and a Library article cites 20, and 5 are the same, Salton is '
                '5 / √(10 × 20) ≈ 0.35 and Jaccard is 5 / 25 = 0.20.',
     'limits': ['It shows shared reading, not shared conclusions: two works can cite the same source to disagree.',
                'Long reference lists share more by chance; Salton and Jaccard correct for this only partly.',
                'Very widely cited sources are excluded as foundational, so classic texts do not link everything.']},
    {'id': 'cocitation', 'name': 'Co-citation',
     'definition': 'Two of this project\'s sources are cited together by the same public publications (counted in the '
                   'public corpus only; this project is not counted as a citer).',
     'plain': 'When other authors repeatedly cite two of your sources together, those sources are seen as related by '
              'the field, even if neither cites the other.',
     'example': 'If three Library articles each cite both Holling (1973) and Folke (2006), the pair has a co-citation '
                'count of 3.',
     'limits': ['It reflects how the public corpus uses your sources, which may differ from your own reasons.',
                'Recent sources have had less time to be cited together, so they appear weaker.',
                'Counts are small in a corpus of this size; one publication can change the order.']},
    {'id': 'overlap', 'name': 'Reference overlap',
     'definition': 'How many public publications cite each project source.',
     'plain': 'A simple count of how often each of your sources appears in the Library\'s reference lists.',
     'example': 'A source cited by 12 Library publications is shared more widely than one cited by 2.',
     'limits': ['A high count means widely used here, not more correct or more important in the wider literature.',
                'Sources without a DOI, URL or Library record cannot be matched and always count zero.']},
    {'id': 'influence', 'name': 'Influence ordering',
     'definition': 'Project sources ordered by public citing publications, then by the number of project sources they '
                   'are co-cited with. Descriptive only.',
     'plain': 'Puts first the sources that connect your reading list most to the rest of the Library.',
     'example': 'A source cited by 8 publications and co-cited with 4 of your other sources comes before one cited by 8 '
                'and co-cited with 1.',
     'limits': ['It is an ordering of this collection within this corpus, not a measure of quality or impact.']},
    {'id': 'fields', 'name': 'Interdisciplinary connections',
     'definition': 'Library fields of the publications that cite or couple with project sources. A source cited in two '
                   'or more fields is a bridging source.',
     'plain': 'Shows where in the Library your sources are used, and which of them connect different fields.',
     'example': 'A resilience text cited by articles in Sustainable Systems and in Thinking is a bridging source.',
     'limits': ['Fields are the Library\'s editorial classification; they are broad and each publication has one.',
                'Sources outside the Library have no field of their own.']},
]


def results_sha256(view: dict) -> str:
    """Fingerprint of the analytical results (not of timestamps), to confirm a re-run reproduces them."""
    core = {'parameters': view['parameters'], 'coverage': view['coverage'],
            'related': [{k: p[k] for k in ('publication_record_id', 'shared_references', 'salton', 'jaccard', 'idf',
                                           'shared_project_keys')} for p in view['related']],
            'cocitation': [{k: c[k] for k in ('a', 'b', 'co_citing_publications')} for c in view['cocitation']],
            'overlap': sorted((s['key'], s['publicCiters']) for s in view['sources'])}
    return hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def build(collection: dict, analysis: dict, catalogue: Any | None, corpus_rows: list[dict],
          communities: dict | None = None) -> dict:
    """The research intelligence view: pure, from the collection, B5's result, the public catalogue and corpus rows."""
    from sc_library_analysis.shared_references import reference_identity

    from .citation_analysis import project_rows
    from .citation_studio import in_text, reference

    by_record = {p.record_id: p for p in catalogue.publications.values()} if catalogue else {}
    items = {i['key']: i for i in collection.get('items', [])}
    rows, _ = project_rows(collection)
    ident_of = {r['project_key']: reference_identity(r) for r in rows}
    key_of = {v: k for k, v in ident_of.items() if v}

    # Who cites each project reference in the public corpus, and in which fields.
    citers: dict[str, set[str]] = defaultdict(set)
    for r in corpus_rows:
        ident = reference_identity(r)
        if ident in key_of:
            citers[key_of[ident]].add(r['citing_record_id'])
    foundational = set(analysis['coverage'].get('foundational_project_references') or [])
    cocited: dict[str, Counter] = defaultdict(Counter)
    for c in analysis['cocitation_among_project_references']:
        cocited[c['a']][c['b']] += c['co_citing_publications']
        cocited[c['b']][c['a']] += c['co_citing_publications']
    coupled_by_key: dict[str, list[str]] = defaultdict(list)
    for p in analysis['coupling_with_public_publications']:
        for k in p['shared_project_keys']:
            coupled_by_key[k].append(p['publication_record_id'])
    comm = _community_index(communities, (communities or {}).get('labels') if communities else None)

    def fields_of(record_ids: set[str] | list[str]) -> Counter:
        return Counter(by_record[r].field for r in record_ids if r in by_record and by_record[r].field)

    sources = []
    for key, item in items.items():
        prov = item.get('provenance') or {}
        lib = by_record.get(prov.get('libraryRecordId') or '')
        ident = ident_of.get(key)
        citing_fields = fields_of(citers.get(key, set()))
        sources.append({
            'key': key, 'title': item.get('title', ''), 'year': item.get('year'), 'authors': _authors(item),
            'type': item.get('type'), 'container': item.get('container') or '', 'doi': item.get('doi') or '',
            'url': item.get('url') or '', 'inText': in_text(item), 'reference': reference(item),
            'identifier': ('library-record' if prov.get('libraryRecordId') else 'doi' if item.get('doi')
                           else 'url' if item.get('url') else 'text-only'),
            'comparable': ident is not None, 'identity': ident,
            'publicCiters': len(citers.get(key, ())), 'cocitedWith': [
                {'key': k, 'count': n} for k, n in sorted(cocited[key].items(), key=lambda x: (-x[1], x[0]))],
            'coupledPublications': len(coupled_by_key.get(key, ())),
            'citingFields': [{'field': f, 'publications': n} for f, n in citing_fields.most_common()],
            'foundational': key in foundational,
            'library': _pub_view(lib) if lib else None,
            'provenance': {k: prov[k] for k in ('metadataAuthority', 'libraryRecordId', 'libraryRevision',
                                                'libraryContentSha256', 'metadataVerifiedAt', 'authorStatus')
                           if prov.get(k)},
            'links': _source_links(item, lib),
        })
    sources.sort(key=lambda s: (s['authors'] or s['title']).casefold())

    # Influential sources: shared most widely in the public corpus, then most co-cited within this project.
    influential = []
    for s in sorted((s for s in sources if s['publicCiters']),
                    key=lambda s: (-s['publicCiters'], -len(s['cocitedWith']), s['key'])):
        why = [f"cited by {s['publicCiters']} public publication{'s' if s['publicCiters'] != 1 else ''}"]
        if s['cocitedWith']:
            why.append(f"co-cited with {len(s['cocitedWith'])} other project source{'s' if len(s['cocitedWith']) != 1 else ''}")
        if len(s['citingFields']) > 1:
            why.append(f"cited in {len(s['citingFields'])} fields")
        if s['foundational']:
            why.append('foundational: cited too widely to indicate a specific relationship, so excluded from coupling')
        influential.append({'key': s['key'], 'title': s['title'], 'inText': s['inText'], 'publicCiters': s['publicCiters'],
                            'cocited': len(s['cocitedWith']), 'fields': len(s['citingFields']),
                            'foundational': s['foundational'], 'why': why})

    titles = {s['key']: s['title'] for s in sources}
    related = []
    for p in analysis['coupling_with_public_publications']:
        pub = by_record.get(p['publication_record_id'])
        m = (comm or {}).get('memberships', {}).get(p['publication_record_id']) if comm else None
        related.append({**p, 'publication': _pub_view(pub) if pub else {'recordId': p['publication_record_id'],
                        'title': p['publication_record_id'], 'url': '', 'field': '', 'series': '', 'published': ''},
                        'shared': [{'key': k, 'title': titles.get(k, k)} for k in p['shared_project_keys']],
                        'inProject': any((s.get('library') or {}).get('recordId') == p['publication_record_id'] for s in sources),
                        'community': (m or {}).get('primary'),
                        'communityLabel': comm['labels'].get((m or {}).get('primary'), (m or {}).get('primary')) if comm and m else None})
    cocitation = [{**c, 'aTitle': titles.get(c['a'], c['a']), 'bTitle': titles.get(c['b'], c['b'])}
                  for c in analysis['cocitation_among_project_references']]

    # Interdisciplinary connections: field mix of the related publications and of the project's own Library sources;
    # project sources cited in more than one field; co-citation pairs whose co-citing publications span fields.
    related_fields = fields_of([p['publication_record_id'] for p in analysis['coupling_with_public_publications']])
    own_fields = Counter(s['library']['field'] for s in sources if s['library'] and s['library']['field'])
    all_fields = sorted(set(related_fields) | set(own_fields), key=lambda f: (-(related_fields[f] + own_fields[f]), f))
    bridges = [{'key': s['key'], 'title': s['title'], 'fields': s['citingFields']}
               for s in sources if len(s['citingFields']) > 1]
    bridges.sort(key=lambda b: (-len(b['fields']), b['key']))
    cross_pairs = []
    for c in cocitation:
        f = fields_of(c['publications'])
        if len(f) > 1:
            cross_pairs.append({'a': c['a'], 'b': c['b'], 'aTitle': c['aTitle'], 'bTitle': c['bTitle'],
                                'fields': [{'field': k, 'publications': n} for k, n in f.most_common()]})
    community_view = None
    if comm:
        counts: Counter = Counter()
        for p in related:
            if p['community']:
                counts[p['community']] += 1
        community_view = {
            'status': 'local-evaluation', 'review': comm['review'], 'method': comm['method'],
            'inputFingerprint': comm['fingerprint'], 'limitations': comm['limitations'],
            'communities': [{'id': c, 'label': comm['labels'].get(c, c), 'relatedPublications': n}
                            for c, n in counts.most_common()],
            'spanning': sum(1 for p in related if p['community'] and
                            (comm['memberships'].get(p['publication_record_id']) or {}).get('spans_communities'))}
    interdisciplinary = {
        'fields': [{'field': f, 'relatedPublications': related_fields[f], 'projectSources': own_fields[f]} for f in all_fields],
        'bridgingSources': bridges, 'crossFieldCocitation': cross_pairs,
        'communities': community_view or {'status': 'deferred', 'reason':
            'Topic communities are released under RT-6 after the expert review of the sampled communities and the '
            'production-input evaluation. They are not computed or shown here until then.'}}

    cov = analysis['coverage']
    comparable_share = (cov['comparable'] / cov['items']) if cov['items'] else 0.0
    limitations = [
        'Relationships are shared citations recorded in the public Library corpus. They indicate related literature, '
        'not agreement, quality or causation.',
        f"{cov['items'] - cov['comparable']} of {cov['items']} project sources have no DOI, URL or Library record and "
        'cannot be compared.' if cov['items'] else 'The project has no sources yet.',
        f"Only {cov['found_in_public_corpus']} project source{'s' if cov['found_in_public_corpus'] != 1 else ''} "
        'appear in the public corpus; sources outside it have no measurable relationships here.',
        'Sources cited by more than {} publications (this project included) are treated as foundational and excluded '
        'from coupling (the B3 rule).'.format(analysis['parameters']['max_citers']),
        'Counts are small; a single shared reference can change a ranking. Rankings are orderings, not scores of merit.',
        'Fields are the Library\'s editorial classification of public publications; project sources outside the Library '
        'have no field.',
    ]
    uncertainty = {
        'comparableShare': round(comparable_share, 4),
        'foundInCorpusShare': round(cov['found_in_public_corpus'] / cov['items'], 4) if cov['items'] else 0.0,
        'minShared': analysis['parameters']['min_shared'],
        'note': 'Coverage, not sampling error, is the main source of uncertainty: measures are exact counts over the '
                'public corpus snapshot identified by its fingerprint.'}
    return {
        'schema': SCHEMA, 'state': 'ok' if cov['items'] else 'no-sources',
        'coverage': cov, 'parameters': analysis['parameters'], 'sources': sources, 'influential': influential,
        'related': related, 'cocitation': cocitation, 'interdisciplinary': interdisciplinary,
        'graph': graph(sources, related, cocitation, comm),
        'methods': {
            'measures': MEASURES,
            'interpretation': analysis['interpretation'], 'limitations': limitations, 'uncertainty': uncertainty,
            'guardrails': analysis['guardrails'],
            'provenance': {'corpus': analysis['corpus'], 'catalogue': {'fingerprint': catalogue.fingerprint if catalogue else None,
                           'scoringVersion': catalogue.scoring_version if catalogue else None},
                           'analysisPackage': 'sc_library_analysis.shared_references (pinned Library commit)',
                           'versions': _versions(),
                           'computedIn': 'workspace', 'persisted': False}},
    }


def _versions() -> dict:
    import sc_library_analysis
    assets = renderer_assets()
    return {'workspace': SCHEMA, 'sc_library_analysis': getattr(sc_library_analysis, '__version__', None),
            'sharedRenderer': assets['version'] if assets else None,
            'sharedRendererCommit': assets['workspaceCommit'] if assets else None}


def graph(sources: list[dict], related: list[dict], cocitation: list[dict], comm: dict | None) -> dict:
    """The project's citation network in the shared contract (sc-shared-research-graph/1.0, revision 1.1)."""
    from .shared_research_graph_contract import normalize_graph
    drawn = related[:GRAPH_PUBLICATIONS]
    keys = {k['key'] for p in drawn for k in p['shared']} | {c['a'] for c in cocitation} | {c['b'] for c in cocitation}
    nodes = [{'id': 'project', 'kind': 'project', 'label': 'This project', 'summary': 'The project\'s collected literature',
              'authority': 'workspace-project'}]
    edges = []
    for s in sources:
        if s['key'] not in keys:
            continue
        nodes.append({'id': 'src:' + s['key'], 'kind': 'citation', 'label': s['inText'] or s['title'][:60],
                      'summary': s['reference'], 'authority': 'citation-studio', 'sourceKey': s['key'],
                      'uncertain': s['foundational']})
        edges.append({'id': 'cites:project:' + s['key'], 'source': 'project', 'target': 'src:' + s['key'],
                      'relation': 'cites', 'explicit': True, 'directed': True, 'evidenceStrength': 'project bibliography'})
    for p in drawn:
        pid = 'pub:' + p['publication_record_id']
        node = {'id': pid, 'kind': 'publication', 'label': p['publication']['title'][:70],
                'summary': ' · '.join(x for x in (p['publication']['field'], p['publication']['series']) if x),
                'authority': 'research-library', 'sourceProduct': 'library', 'url': p['publication']['url'],
                'field': p['publication']['field'], 'series': p['publication']['series'],
                'salton': p['salton'], 'sharedReferences': p['shared_references']}
        if comm and p['community']:
            node['community'] = p['community']
        nodes.append(node)
        for k in p['shared']:
            edges.append({'id': f"cites:{p['publication_record_id']}:{k['key']}", 'source': pid, 'target': 'src:' + k['key'],
                          'relation': 'cites', 'explicit': True, 'directed': True,
                          'evidenceStrength': 'public Library corpus'})
        edges.append({'id': 'coupling:' + p['publication_record_id'], 'source': 'project', 'target': pid,
                      'relation': 'bibliographically-coupled', 'explicit': False, 'directed': False,
                      'weight': p['salton'], 'weightBasis': f"Salton over {p['shared_references']} shared sources"})
    for c in cocitation:
        edges.append({'id': f"cocited:{c['a']}:{c['b']}", 'source': 'src:' + c['a'], 'target': 'src:' + c['b'],
                      'relation': 'co-cited-with', 'explicit': False, 'directed': False,
                      'weight': c['co_citing_publications'], 'weightBasis': 'public publications citing both'})
    g: dict[str, Any] = {
        'graphId': 'workspace:research-intelligence', 'lens': 'sources', 'availableLenses': ['sources'],
        'project': {'id': None, 'title': 'Project citation network'}, 'nodes': nodes, 'edges': edges,
        'ownership': 'workspace-user-project', 'visibility': 'private-default',
        'semantics': {'explicit': 'documented citation (project bibliography or public corpus)',
                      'inferred': 'analytical relationship (coupling or co-citation), drawn dashed'},
        'limitations': ['Shared citations indicate related literature, not agreement.'],
        'guardrails': {'agreementInferred': False, 'projectContextSentToLibrary': False}}
    if comm:
        used = sorted({n['community'] for n in nodes if n.get('community')})
        g['communities'] = [{'id': c, 'label': comm['labels'].get(c, c)} for c in used]
    return normalize_graph(g, product='workspace')


# Export (reproducible, saved to the project with the dashboard's own artifact store) --------------------------------

def _find_input(node: Any, role: str) -> str | None:
    """The content hash bound to ``role`` anywhere in a Core run record."""
    if isinstance(node, dict):
        if node.get('role') == role and node.get('content_hash'):
            return node['content_hash']
        node = list(node.values())
    if isinstance(node, list):
        for x in node:
            found = _find_input(x, role)
            if found:
                return found
    return None


def run_id(core_run: dict) -> str | None:
    return (core_run.get('result') or {}).get('result_id')


def export_files(view: dict, core_run: dict, generated_at: str) -> tuple[bytes, bytes]:
    bundle = {'schema': EXPORT_SCHEMA, 'generatedAt': generated_at, 'programme': PROGRAMME,
              'reproduce': {'parameters': view['parameters'], 'corpusFingerprint': view['methods']['provenance']['corpus'],
                            'resultsSha256': results_sha256(view),
                            'versions': view['methods']['provenance']['versions'],
                            'catalogue': view['methods']['provenance']['catalogue'],
                            'bibliographyHash': _find_input(core_run, 'project-bibliography'),
                            'note': 'Re-running with the same bibliography, corpus fingerprint and parameters gives '
                                    'the same results.'},
              'coreRun': core_run, 'methods': view['methods'], 'coverage': view['coverage'],
              'influential': view['influential'], 'related': view['related'], 'cocitation': view['cocitation'],
              'interdisciplinary': view['interdisciplinary'],
              'sources': [{k: s[k] for k in ('key', 'title', 'year', 'doi', 'url', 'identifier', 'publicCiters',
                                             'coupledPublications', 'foundational')} for s in view['sources']],
              'graph': view['graph']}
    raw_json = json.dumps(bundle, indent=1, ensure_ascii=False, sort_keys=True).encode('utf-8')
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['publication_record_id', 'title', 'field', 'series', 'url', 'shared_sources', 'salton', 'jaccard', 'idf',
                'shared_project_keys'])
    for p in view['related']:
        w.writerow([p['publication_record_id'], p['publication']['title'], p['publication']['field'],
                    p['publication']['series'], p['publication']['url'], p['shared_references'], p['salton'],
                    p['jaccard'], p['idf'], ' '.join(p['shared_project_keys'])])
    return raw_json, buf.getvalue().encode('utf-8')


# Routes ------------------------------------------------------------------------------------------------------------

class ExportIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expectedProjectRevision: int = Field(ge=1)
    minShared: int = Field(2, ge=1, le=3)


def _require() -> None:
    from . import citation_analysis
    if not enabled():
        raise HTTPException(404, 'Not found')
    if not citation_analysis.enabled():
        raise HTTPException(503, 'Citation analysis is not enabled in this Workspace.')


def compute(package: dict, min_shared: int) -> tuple[dict, dict, dict]:
    from . import citation_analysis, project_discovery
    from .citation_studio import collection
    current = collection(package)
    corpus = citation_analysis.fetch_public_corpus()
    analysis = citation_analysis.analyse(current, corpus, min_shared=min_shared)
    try:
        cat = project_discovery.catalogue()
    except Exception:  # noqa: BLE001 - metadata is optional; measures do not depend on it
        cat = None
    communities = community_source() if community_source else None
    view = build(current, analysis, cat, corpus['rows'], communities)
    return view, citation_analysis.run_record(analysis, current), current


@router.get('/api/projects/{project_id}/intelligence')
def api_intelligence(project_id: str, request: Request, min_shared: int = 2):
    from .wxr_private_projects import HEADERS, _project, _subject
    from .db import session_scope
    _require()
    if min_shared not in (1, 2, 3):
        raise HTTPException(422, 'min_shared must be 1, 2 or 3')
    owner = _subject(request)
    with session_scope() as db:
        package = _project(db, owner, project_id).package
    view, run, _ = compute(package, min_shared)
    return JSONResponse({**view, 'coreRun': run, 'renderer': bool(renderer_assets())}, headers=HEADERS)


@router.post('/api/projects/{project_id}/intelligence/export', status_code=201)
def api_export(project_id: str, body: ExportIn, request: Request):
    """Save this analysis to the project as two immutable files (JSON with full provenance, CSV of related
    publications), with the same artifact store, metadata and rules as the dashboard's own uploads."""
    from . import object_store
    from .db import session_scope
    from .research_projects import _file_view
    from .schemas import ArtifactStoreRequest
    from .wxr_private_projects import HEADERS, _locked_project, _subject, _write
    _require()
    owner = _subject(request)
    _write(request)
    with session_scope() as db:
        row = _locked_project(db, owner, project_id)
        if row.revision != body.expectedProjectRevision:
            raise HTTPException(409, 'Workspace project changed. Reload before saving.')
        view, run, _ = compute(row.package, body.minShared)
        if view['state'] != 'ok':
            raise HTTPException(409, 'There is nothing to save: the project has no sources.')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        raw_json, raw_csv = export_files(view, run, stamp)
        files = []
        for name, media, raw in ((f'research-intelligence-{stamp}.json', 'application/json', raw_json),
                                 (f'research-intelligence-{stamp}-related.csv', 'text/csv', raw_csv)):
            payload = ArtifactStoreRequest.model_validate({
                'schema': 'sc-workspace-artifact-store/1.0', 'artifactId': 'research-file-' + uuid4().hex,
                'projectId': project_id, 'filename': name, 'mediaType': media,
                'contentBase64': base64.b64encode(raw).decode(), 'expectedRevision': 0,
                'metadata': {'source': 'private-research', 'researchProjectId': project_id, 'documentRole': 'data',
                             'addedVia': PROGRAMME, 'analysisSchema': SCHEMA, 'runId': run_id(run)}})
            files.append(_file_view(project_id, object_store.artifact_metadata(object_store.store_artifact(db, owner, payload))))
        return JSONResponse({'files': files, 'coreRun': {'resultId': run_id(run)}, 'resultsSha256': results_sha256(view)},
                            status_code=201, headers=HEADERS)


# Dashboard additions (only while the flag is on; the page is byte-identical otherwise) ---------------------------

TAB_ANCHOR = '<a id="tab-analysis" href="#analysis">Analysis</a>'
PANEL_ANCHOR = '<section class="panel" id="figures" hidden>'
TABS_OLD = "const TABS=['overview','documents','library','analysis','figures','publications']"
TABS_NEW = "const TABS=['overview','documents','library','analysis','intelligence','figures','publications']"

PANEL_HTML = (Path(__file__).resolve().parent / 'static' / 'research-intelligence' / 'panel.html')
PANEL_CSS = (Path(__file__).resolve().parent / 'static' / 'research-intelligence' / 'panel.css')
PANEL_JS = (Path(__file__).resolve().parent / 'static' / 'research-intelligence' / 'panel.js')


def page(html: str, script: str, style: str) -> tuple[str, str, str]:
    """Add the Research intelligence tab; unchanged while the flag is off or the dashboard no longer matches."""
    if not enabled() or TAB_ANCHOR not in html or PANEL_ANCHOR not in html or TABS_OLD not in script:
        return html, script, style
    assets = renderer_assets()
    html = html.replace(TAB_ANCHOR, TAB_ANCHOR + '<a id="tab-intelligence" href="#intelligence">Research intelligence</a>', 1)
    html = html.replace(PANEL_ANCHOR, PANEL_HTML.read_text() + PANEL_ANCHOR, 1)
    script = script.replace(TABS_OLD, TABS_NEW, 1)
    runtime = assets['runtime'] if assets else ''
    script = script + '\n' + runtime + '\n' + PANEL_JS.read_text()
    style = style + PANEL_CSS.read_text() + (assets['styles'] if assets else '')
    return html, script, style
