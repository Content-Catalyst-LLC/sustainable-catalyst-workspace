"""SC-RI-01: Research intelligence in the Workspace project dashboard (synthetic projects and a synthetic Library only).

Reuses the R4 harness (real Reporting Studio router on SQLite; the Library replaced at its HTTP boundary) and the B5
corpus contract. Every outbound Library request is recorded so the tests can prove nothing about a project is sent.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip('sc_library_analysis')

from app import citation_analysis as ca, library_discovery_v3841 as ld, research_intelligence as ri  # noqa: E402
from app import research_projects as rp  # noqa: E402
from test_sc_discovery01_r4_project_discovery import (  # noqa: E402,F401  (R4 harness reused, not copied)
    add_reference, call, dash, env, manifest, project, research_object)

FLAG = 'SC_WORKSPACE_RESEARCH_INTELLIGENCE'
REC = 'wordpress:1:post:'
CORPUS = [  # citing post -> cited Library posts (R4's synthetic catalogue: 11-14,16,17 Natural Science; 15 Sustainable Systems)
    (12, [11, 13]), (14, [11, 13]), (15, [11, 13]), (16, [13]), (17, [11]),
]


def corpus_items():
    out, cid = [], 0
    for citing, cited in CORPUS:
        for c in cited:
            cid += 1
            out.append({'citation_id': cid, 'citation_key': f'{cid:064d}', 'relation_type': 'cites',
                        'citing_record_id': REC + str(citing),
                        'cited': {'record_id': REC + str(c), 'external_work': False, 'identifier_type': 'url',
                                  'identifier_value': f'https://example.test/p{c}/', 'overlap_identity': None},
                        'resolution_status': 'resolved', 'provenance': {'extraction_method': 'parser'}})
    return out


@pytest.fixture()
def ri_env(env):
    rows, seen = corpus_items(), []

    def fetch(path, params=None, *, loader=None):  # the Library's public HTTP boundary (B4 corpus + B1 objects)
        seen.append((path, dict(params or {})))
        if path == ca.CORPUS_PATH:
            after, limit = int(params['after']), int(params['limit'])
            page = [r for r in rows if r['citation_id'] > after][:limit]
            more = bool(page) and page[-1]['citation_id'] < rows[-1]['citation_id']
            return {'schema': ca.CORPUS_SCHEMA, 'corpus': {'citations': len(rows), 'fingerprint_sha256': 'c' * 64},
                    'page': {'after': after, 'limit': limit, 'count': len(page),
                             'next_after': page[-1]['citation_id'] if more else None}, 'citing_records': {}, 'items': page}
        return research_object(path.rsplit('/', 1)[1].replace('%3A', ':'))
    env['mp'].setattr(ld, '_fetch', fetch)
    env['mp'].setenv('SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN', 'https://library.example.test')
    env['mp'].setenv('SC_WORKSPACE_CITATION_ANALYSIS', '1')
    env['mp'].setenv(FLAG, '1')
    env['mp'].setattr(ri, 'community_source', None)
    ca._cache.clear()
    env['seen'] = seen
    yield env
    ca._cache.clear()


def with_refs(env, who='owner'):
    pid = project(env, who)
    for post in (11, 13):
        add_reference(env, pid, post, who)
    return pid


def intelligence(env, pid, who='owner', **q):
    return call(env, 'GET', f'/research-projects/api/projects/{pid}/intelligence', who, params=q or None)


# Flags -------------------------------------------------------------------------------------------------------------

def test_flag_off_routes_absent_and_page_unchanged(env):
    pid = project(env)
    assert intelligence(env, pid).status_code == 404
    assert call(env, 'POST', f'/research-projects/api/projects/{pid}/intelligence/export',
                json={'expectedProjectRevision': 1}).status_code == 404
    page = call(env, 'GET', f'/research-projects/{pid}')
    assert page.content == rp._app_page('Research project', rp.DASH_HTML, rp.DASH_JS).body
    assert 'intelligence' not in page.text


def test_needs_citation_analysis(ri_env):
    ri_env['mp'].delenv('SC_WORKSPACE_CITATION_ANALYSIS')
    assert intelligence(ri_env, project(ri_env)).status_code == 503


def test_page_adds_tab_panel_and_verified_renderer_under_the_same_csp(ri_env):
    pid = project(ri_env)
    page = call(ri_env, 'GET', f'/research-projects/{pid}')
    html = page.text
    assert html.index('id="tab-analysis"') < html.index('id="tab-intelligence"') < html.index('id="tab-figures"')
    assert html.index('id="analysis"') < html.index('id="intelligence"') < html.index('id="figures"')
    assert "'analysis','intelligence','figures'" in html and 'SCSharedResearchGraphRuntime' in html
    script = re.search(r'<script>(.*)</script>', html, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    csp = page.headers['content-security-policy']
    assert f"script-src 'sha256-{digest}'" in csp and "connect-src 'self'" in csp and 'http' not in csp.split('img-src')[0]


def test_renderer_fails_closed_when_the_vendored_copy_changes(tmp_path):
    assert ri.renderer_assets()['version'] == '3.84.0'
    copy = tmp_path / 'r'
    shutil.copytree(ri.STATIC, copy)
    (copy / 'sc-shared-research-graph-runtime.js').write_text('/* modified */', encoding='utf-8')
    assert ri.renderer_assets(copy) is None


# Results ----------------------------------------------------------------------------------------------------------

def test_relationships_influence_and_interdisciplinary_connections(ri_env):
    pid = with_refs(ri_env)
    r = intelligence(ri_env, pid)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v['schema'] == ri.SCHEMA and v['state'] == 'ok' and v['renderer'] is True
    assert v['coverage']['items'] == 2 and v['coverage']['found_in_public_corpus'] == 2
    keys = {s['title']: s['key'] for s in v['sources']}
    k11, k13 = keys['Blue carbon in coastal wetlands'], keys['Soil organic carbon measurement']
    # Coupling: 12, 14 and 15 share both project sources; 16 and 17 share one (below min_shared=2).
    assert sorted(p['publication_record_id'] for p in v['related']) == [REC + '12', REC + '14', REC + '15']
    p15 = next(p for p in v['related'] if p['publication_record_id'] == REC + '15')
    assert p15['publication']['field'] == 'Sustainable Systems' and p15['publication']['url'].startswith('https://')
    assert {s['key'] for s in p15['shared']} == {k11, k13} and p15['salton'] > 0
    # Co-citation of the two project sources by three public publications.
    assert v['cocitation'] == [dict(v['cocitation'][0], co_citing_publications=3)]
    # Influence: both cited by four public publications, each co-cited with the other.
    assert [x['publicCiters'] for x in v['influential']] == [4, 4] and all(x['cocited'] == 1 for x in v['influential'])
    # Interdisciplinary: both sources are cited from two fields; the co-cited pair crosses fields.
    inter = v['interdisciplinary']
    assert {b['key'] for b in inter['bridgingSources']} == {k11, k13}
    assert inter['crossFieldCocitation'][0]['fields'] == [{'field': 'Natural Science', 'publications': 2},
                                                          {'field': 'Sustainable Systems', 'publications': 1}]
    assert {f['field'] for f in inter['fields']} == {'Natural Science', 'Sustainable Systems'}
    assert inter['communities']['status'] == 'deferred'
    # Source records: formatted reference, provenance and links back to the original records.
    s11 = next(s for s in v['sources'] if s['key'] == k11)
    assert s11['reference'] and s11['provenance']['libraryRecordId'] == REC + '11'
    assert s11['links'][0] == {'kind': 'library', 'label': 'Library publication', 'url': 'https://example.test/p11/'}
    # Methods, limitations, uncertainty and the Core run record.
    m = v['methods']
    assert {x['name'] for x in m['measures']} >= {'Bibliographic coupling', 'Co-citation', 'Reference overlap'}
    assert m['uncertainty']['comparableShare'] == 1.0 and len(m['limitations']) >= 5
    assert m['provenance']['corpus']['fingerprint_sha256'] == 'c' * 64 and m['provenance']['persisted'] is False
    assert v['coreRun']['result']['result_id']
    # Stricter threshold: nothing shares three sources.
    assert intelligence(ri_env, pid, min_shared=3).json()['related'] == []
    assert intelligence(ri_env, pid, min_shared=4).status_code == 422


def test_network_uses_the_shared_contract_and_distinguishes_inferred_relationships(ri_env):
    g = intelligence(ri_env, with_refs(ri_env)).json()['graph']
    assert g['schema'] == 'sc-shared-research-graph/1.0' and g['contractRevision'] == '1.1'
    kinds = {n['kind'] for n in g['nodes']}
    assert kinds == {'project', 'citation', 'publication'}
    by_rel = {}
    for e in g['edges']:
        by_rel.setdefault(e['relation'], set()).add(e['explicit'])
    assert by_rel == {'cites': {True}, 'bibliographically-coupled': {False}, 'co-cited-with': {False}}
    assert g['boundaries']['inferredRelationshipsDistinguished'] is True and g['visibility'] == 'private-default'
    jsonschema = pytest.importorskip('jsonschema')
    schema = json.loads((ri.STATIC / 'sc-shared-research-graph-1.1.schema.json').read_text())
    jsonschema.validate(g, schema)


def test_local_community_fixture_is_labelled_and_never_the_default(ri_env):
    pid = with_refs(ri_env)
    ri_env['mp'].setattr(ri, 'community_source', lambda: {
        'schema': ri.COMMUNITY_SCHEMA, 'method': {'used': 'connected-components'}, 'input_fingerprint_sha256': 'd' * 64,
        'publication_memberships': {REC + '12': {'primary': 'community:1', 'spans_communities': False},
                                    REC + '15': {'primary': 'community:2', 'spans_communities': True}},
        'limitations': ['Synthetic.'], 'labels': {'community:1': 'wetlands, carbon', 'community:2': 'grids'}})
    v = intelligence(ri_env, pid).json()
    c = v['interdisciplinary']['communities']
    assert c['status'] == 'local-evaluation' and c['review'] == 'pending-expert-review' and c['spanning'] == 1
    assert {x['label'] for x in c['communities']} == {'wetlands, carbon', 'grids'}
    assert {n.get('community') for n in v['graph']['nodes'] if n['kind'] == 'publication'} >= {'community:1', 'community:2'}
    assert {x['id'] for x in v['graph']['communities']} == {'community:1', 'community:2'}


def test_text_only_and_foundational_sources_are_disclosed():
    from sc_library_analysis.shared_references import reference_identity  # noqa: F401  (package present)
    from app.citation_studio import make_item
    collection = {'items': [  # real Citation Studio items, as an import would create them
        make_item({'title': 'Source A', 'doi': '10.1000/a', 'authors': [{'family': 'Ames'}], 'year': 2020}, {}),
        make_item({'title': 'Source B', 'doi': '10.1000/b', 'year': 2021}, {}),
        make_item({'title': 'Field notes'}, {})]}
    for item, key in zip(collection['items'], ('a2020', 'b2021', 'notes')):
        item['key'] = key
    rows = [{'citing_record_id': f'p{i}', 'cited_record_id': None, 'identifier_type': 'doi', 'identifier_value': d,
             'relation_type': 'cites'} for i in range(4) for d in (['10.1000/a', '10.1000/b'] if i < 2 else ['10.1000/a'])]
    corpus = {'rows': rows, 'fingerprint_sha256': 'e' * 64, 'citations': len(rows)}
    analysis = ca.analyse(collection, corpus, min_shared=2, max_citers=3)
    v = ri.build(collection, analysis, None, rows)
    by = {s['key']: s for s in v['sources']}
    assert by['notes']['comparable'] is False and by['notes']['identifier'] == 'text-only'
    assert by['a2020']['foundational'] is True and by['b2021']['foundational'] is False
    assert any('foundational' in w for x in v['influential'] if x['key'] == 'a2020' for w in x['why'])
    assert any('1 of 3 project sources' in l for l in v['methods']['limitations'])


# Privacy and ownership ------------------------------------------------------------------------------------------

def test_nothing_about_the_project_leaves_workspace(ri_env):
    pid = with_refs(ri_env)
    before = len(ri_env['seen'])
    assert intelligence(ri_env, pid).status_code == 200
    outbound = ri_env['seen'][before:]
    assert outbound and {p for p, _ in outbound} == {ca.CORPUS_PATH}
    assert all(set(q) == {'relation', 'after', 'limit'} for _, q in outbound)
    assert pid not in json.dumps(outbound) and 'wetland' not in json.dumps(outbound).lower()
    assert ri_env['calls']['manifest'] >= 1  # the public, parameterless manifest (R4 catalogue)


def test_other_researchers_cannot_read_or_export(ri_env):
    pid = with_refs(ri_env)
    assert intelligence(ri_env, pid, who='someone-else').status_code == 404
    assert call(ri_env, 'POST', f'/research-projects/api/projects/{pid}/intelligence/export', 'someone-else',
                json={'expectedProjectRevision': 1}).status_code == 404


# Export ------------------------------------------------------------------------------------------------------------

def test_save_to_project_is_reproducible_and_uses_the_project_store(ri_env):
    pid = with_refs(ri_env)
    rev = dash(ri_env, pid)['project']['revision']
    r = call(ri_env, 'POST', f'/research-projects/api/projects/{pid}/intelligence/export',
             json={'expectedProjectRevision': rev, 'minShared': 2})
    assert r.status_code == 201, r.text
    files = r.json()['files']
    assert [f['filename'].rsplit('.', 1)[1] for f in files] == ['json', 'csv'] and {f['role'] for f in files} == {'data'}
    d = dash(ri_env, pid)
    assert {f['artifactId'] for f in files} <= {f['artifactId'] for f in d['analysis']['datasets']}
    raw = call(ri_env, 'GET', f"/research-projects/{pid}/files/{files[0]['artifactId']}/content").content
    bundle = json.loads(raw)
    assert bundle['schema'] == ri.EXPORT_SCHEMA and bundle['reproduce']['parameters']['min_shared'] == 2
    assert bundle['reproduce']['corpusFingerprint']['fingerprint_sha256'] == 'c' * 64
    assert re.fullmatch(r'[0-9a-f]{64}', bundle['reproduce']['bibliographyHash'])
    assert bundle['coreRun']['result']['result_id'] and len(bundle['related']) == 3
    csv_text = call(ri_env, 'GET', f"/research-projects/{pid}/files/{files[1]['artifactId']}/content").text
    assert csv_text.splitlines()[0].startswith('publication_record_id,title,field') and len(csv_text.splitlines()) == 4
    # A stale project revision is refused.
    assert call(ri_env, 'POST', f'/research-projects/api/projects/{pid}/intelligence/export',
                json={'expectedProjectRevision': rev + 7}).status_code == 409


# B5 paging against the public client's 1 MB cap (the real HTTP path, not the test loader) ------------------------

class _Response:
    def __init__(self, raw: bytes):
        self.raw, self.status, self.headers = raw, 200, {'Content-Length': str(len(raw))}

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self, n=-1):
        return self.raw if n < 0 else self.raw[:n]


def _sized_library(monkeypatch, total, row_bytes, *, pad_to=None):
    """A B4 endpoint whose pages are ``row_bytes`` per row (JSON), recording the limit of every request."""
    from urllib.parse import parse_qs, urlsplit
    limits = []

    class Opener:
        def open(self, request, timeout=None):
            q = {k: v[0] for k, v in parse_qs(urlsplit(request.full_url).query).items()}
            after, limit = int(q['after']), int(q['limit'])
            limits.append(limit)
            ids = list(range(after + 1, min(total, after + limit) + 1))
            items = [{'citation_id': i, 'relation_type': 'cites', 'citing_record_id': f'p{i % 7}',
                      'cited': {'record_id': None, 'identifier_type': 'doi', 'identifier_value': f'10.1000/{i}',
                                'pad': 'x' * row_bytes}} for i in ids]
            body = {'schema': ca.CORPUS_SCHEMA, 'corpus': {'citations': total, 'fingerprint_sha256': 'f' * 64},
                    'page': {'after': after, 'limit': limit, 'count': len(items),
                             'next_after': ids[-1] if ids and ids[-1] < total else None}, 'items': items}
            raw = json.dumps(body).encode()
            if pad_to is not None and len(raw) < pad_to(limit):
                raw = raw[:-1] + b',"z":"' + b'y' * (pad_to(limit) - len(raw) - 7) + b'"}'
            return _Response(raw)
    monkeypatch.setattr(ld, 'build_opener', lambda *_a: Opener())
    monkeypatch.setenv('SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN', 'https://' + ld.HOST)
    ca._cache.clear()
    return limits


def test_paging_uses_500_rows_and_reads_every_row_once(monkeypatch):
    limits = _sized_library(monkeypatch, total=1203, row_bytes=200)
    corpus = ca.fetch_public_corpus()
    assert len(corpus['rows']) == 1203 and len({r['identifier_value'] for r in corpus['rows']}) == 1203
    assert limits == [500, 500, 500]


def test_oversized_page_is_halved_at_the_same_position(monkeypatch):
    limits = _sized_library(monkeypatch, total=900, row_bytes=2600)  # 500 rows ≈ 1.4 MB, 250 rows ≈ 0.7 MB
    corpus = ca.fetch_public_corpus()
    assert len(corpus['rows']) == 900 and len({r['identifier_value'] for r in corpus['rows']}) == 900
    assert limits[:2] == [500, 250] and set(limits[1:]) == {250}


@pytest.mark.parametrize('size,halved', [(1_000_000, False), (1_000_001, True)])
def test_cap_boundary_is_exactly_one_million_bytes(monkeypatch, size, halved):
    limits = _sized_library(monkeypatch, total=10, row_bytes=10, pad_to=lambda limit: size if limit == 500 else 2000)
    assert len(ca.fetch_public_corpus()['rows']) == 10
    assert limits == ([500, 250] if halved else [500])


def test_a_single_oversized_row_fails_closed(monkeypatch):
    from fastapi import HTTPException
    limits = _sized_library(monkeypatch, total=3, row_bytes=1_200_000)
    with pytest.raises(HTTPException) as err:
        ca.fetch_public_corpus()
    assert err.value.status_code == 502 and limits[-1] == ca.MIN_PAGE_LIMIT


# Reproducibility of saved results ----------------------------------------------------------------------------------

def test_saved_results_carry_methods_versions_and_reproduce_exactly(ri_env):
    pid = with_refs(ri_env)
    rev = dash(ri_env, pid)['project']['revision']
    r = call(ri_env, 'POST', f'/research-projects/api/projects/{pid}/intelligence/export',
             json={'expectedProjectRevision': rev, 'minShared': 2}).json()
    bundle = json.loads(call(ri_env, 'GET', f"/research-projects/{pid}/files/{r['files'][0]['artifactId']}/content").content)
    rep = bundle['reproduce']
    assert rep['resultsSha256'] == r['resultsSha256']
    assert rep['versions']['sc_library_analysis'] and rep['versions']['sharedRenderer'] == '3.84.0'
    assert {m['id'] for m in bundle['methods']['measures']} == {'coupling', 'cocitation', 'overlap', 'influence', 'fields'}
    assert all(m['plain'] and m['example'] and m['limits'] for m in bundle['methods']['measures'])
    assert bundle['coreRun']['request'] and bundle['methods']['provenance']['corpus']['fingerprint_sha256'] == 'c' * 64
    # A fresh analysis of the same bibliography, corpus and parameters gives the same results fingerprint.
    ca._cache.clear()
    again = intelligence(ri_env, pid).json()
    assert ri.results_sha256(again) == rep['resultsSha256']
    # A different parameter gives a different fingerprint.
    assert ri.results_sha256(intelligence(ri_env, pid, min_shared=1).json()) != rep['resultsSha256']
