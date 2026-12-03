"""SC-DISCOVERY-01 R4: "Suggested for this project" (synthetic projects and a synthetic Library manifest only).

Runs the real Reporting Studio router (research projects, Citation Studio import, the discovery routes) on an
isolated SQLite database. The Library is replaced at its HTTP boundary only.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import db as app_db, library_discovery_v3841 as ld, project_discovery as pd, wxr_private_projects
from app import research_projects as rp
from app.config import get_settings
from app.models import (ArtifactHead, ArtifactRevision, Base, DomainMutationReceipt, NotebookHead, ProjectHead,
                        ProjectRevision)

ORIGIN = {'Origin': 'https://workspace.sustainablecatalyst.com'}
KEY = '0b7c6a52-6f0e-4c51-9a55-1f1f8a3e2c11'
BASE = '/v1/private-research/reporting-studio'


@compiles(JSONB, 'sqlite')
def _jsonb(_type, _compiler, **_kw):
    return 'JSON'


STORE_DDL = (
    'CREATE TABLE workspace_private_research_projects (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
    'title TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_key, project_id))',
    'CREATE TABLE workspace_private_research_branches (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
    'branch_id TEXT NOT NULL, name TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, '
    'PRIMARY KEY (user_key, project_id, branch_id))',
    'CREATE TABLE workspace_private_research_artifacts (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
    'branch_id TEXT NOT NULL, artifact_id TEXT NOT NULL, filename TEXT NOT NULL, media_type TEXT NOT NULL, '
    'sha256 TEXT NOT NULL, byte_count INTEGER NOT NULL, evidence_status TEXT NOT NULL, '
    'created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_key, artifact_id))',
)

FIELDS = ['Natural Science', 'Sustainable Systems']
SERIES = ['Carbon Cycle', 'Coastal Systems', 'Energy Systems']
PUBS = [  # post id, title, field, series, tags
    (11, 'Blue carbon in coastal wetlands', 0, 1, ['Wetlands', 'Carbon']),
    (12, 'Salt marsh restoration and sediment accretion', 0, 1, ['Wetlands', 'Restoration']),
    (13, 'Soil organic carbon measurement', 0, 0, ['Soil', 'Carbon', 'Measurement']),
    (14, 'Mangrove forests and storm protection', 0, 1, ['Mangroves', 'Coasts']),
    (15, 'Grid flexibility and battery storage', 1, 2, ['Electricity', 'Storage']),
    (16, 'Peatland carbon and drainage', 0, 0, ['Peat', 'Carbon']),
    (17, 'Seagrass meadows as carbon sinks', 0, 1, ['Seagrass', 'Carbon']),
]
RELATED = {  # seed -> [(target, score, reason code indexes)]
    '11': [[12, 0.42, [1, 0]], [17, 0.40, [1, 0]], [14, 0.31, [1]], [13, 0.22, [0]]],
    '13': [[16, 0.45, [1, 0]], [11, 0.20, [0]]],
}


def manifest(**over):
    data = {'schema': pd.MANIFEST_SCHEMA, 'scoring_version': 'r1-test', 'catalogue_fingerprint': 'fp-test',
            'personalized': False, 'visitor_data_used': False, 'columns': pd.MANIFEST_COLUMNS, 'fields': FIELDS,
            'series': SERIES, 'reason_codes': pd.REASON_CODES,
            'publications': [[i, t, f'https://example.test/p{i}/', f, s, tags, '2026-01-01'] for i, t, f, s, tags in PUBS],
            'related': {k: v for k, v in RELATED.items()}}
    data.update(over)
    return data


def research_object(record_id):
    pid = int(record_id.rsplit(':', 1)[1])
    title = next(t for i, t, *_ in PUBS if i == pid)
    return {'schema': 'sc-library-research-object/1.0',
            'identity': {'record_id': record_id, 'revision': 1, 'content_hash': 'h' * 64},
            'descriptive': {'title': title},
            'publication': {'status': 'published', 'visibility': 'public', 'published_at': '2026-01-01'},
            'source': {'canonical_url': f'https://example.test/p{pid}/', 'source_key': 'wordpress-main'}}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    event.listen(engine, 'connect', lambda conn, _r: conn.execute('PRAGMA foreign_keys=ON'))
    Base.metadata.create_all(engine, tables=[t.__table__ for t in (
        ProjectHead, ProjectRevision, DomainMutationReceipt, ArtifactHead, ArtifactRevision, NotebookHead)])
    with engine.begin() as conn:
        for ddl in STORE_DDL:
            conn.execute(text(ddl))
    factory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
    monkeypatch.setattr(app_db, 'get_session_factory', lambda: factory)
    monkeypatch.setenv('SC_WORKSPACE_OBJECT_STORAGE_ROOT', str(tmp_path / 'objects'))
    monkeypatch.setenv('SC_WORKSPACE_REPORTING_STUDIO_ENABLED', '1')
    monkeypatch.delenv(pd.FLAG, raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr(wxr_private_projects, 'session_payload_from_request',
                        lambda request: {'sub': request.headers['x-test-sub']} if request.headers.get('x-test-sub') else None)
    calls = {'manifest': 0, 'library': []}

    def library_fetch(path, params=None, *, loader=None):  # the Library's public HTTP boundary
        calls['library'].append(path)
        return research_object(path.rsplit('/', 1)[1].replace('%3A', ':'))
    monkeypatch.setattr(ld, '_fetch', library_fetch)

    def load():
        calls['manifest'] += 1
        return calls.get('manifest_data') or manifest()
    monkeypatch.setattr(pd, '_loader', load)
    pd._cache.update(at=0.0, catalogue=None)
    from app.research_reporting import router
    app = FastAPI()
    app.include_router(router)
    yield {'client': TestClient(app, raise_server_exceptions=False), 'calls': calls, 'mp': monkeypatch}
    pd._cache.update(at=0.0, catalogue=None)
    get_settings.cache_clear()


def call(env, method, path, who='owner', write=True, **kw):
    headers = {'x-test-sub': who} if who else {}
    if write and method != 'GET':
        headers.update(ORIGIN)
    return env['client'].request(method, BASE + path, headers=headers, **kw)


def project(env, who='owner', key=KEY, objectives=('Quantify blue carbon stocks',)):
    pid = call(env, 'POST', '/research-projects/api/projects', who, json={
        'creationKey': key, 'title': 'Coastal wetland carbon', 'area': {'slug': 'climate-land-carbon'},
        'researchQuestion': 'How much carbon do restored salt marsh wetlands store?',
        'description': 'Synthetic test project.'}).json()['project']['projectId']
    if objectives:
        rev = dash(env, pid, who)['project']['revision']
        assert call(env, 'POST', f'/research-projects/api/projects/{pid}/overview', who, json={
            'expectedProjectRevision': rev, 'researchQuestion': 'How much carbon do restored salt marsh wetlands store?',
            'objectives': list(objectives), 'status': 'active', 'milestones': []}).status_code == 200
    return pid


def dash(env, pid, who='owner'):
    return call(env, 'GET', f'/research-projects/api/projects/{pid}', who).json()


def add_reference(env, pid, post_id, who='owner'):
    rev = dash(env, pid, who)['project']['revision']
    r = call(env, 'POST', f'/publication/citations/projects/{pid}/import-library', who,
             json={'recordId': f'wordpress:1:post:{post_id}', 'expectedProjectRevision': rev})
    assert r.status_code in (200, 201), r.text


def save_context(env, pid, who='owner', **ctx):
    rev = dash(env, pid, who)['project']['revision']
    return call(env, 'POST', f'/research-projects/api/projects/{pid}/discovery/context', who,
                json={'expectedProjectRevision': rev, **ctx})


def discovery(env, pid, who='owner'):
    return call(env, 'GET', f'/research-projects/api/projects/{pid}/discovery', who)


def test_flag_off_routes_absent_and_dashboard_page_unchanged(env):
    pid = project(env)
    assert discovery(env, pid).status_code == 404
    assert call(env, 'POST', f'/research-projects/api/projects/{pid}/discovery/context',
                json={'expectedProjectRevision': 1}).status_code == 404
    page = call(env, 'GET', f'/research-projects/{pid}')
    assert page.status_code == 200
    expected = rp._app_page('Research project', rp.DASH_HTML, rp.DASH_JS)
    assert page.content == expected.body and page.headers['content-security-policy'] == \
        expected.headers['content-security-policy']
    assert env['calls']['manifest'] == 0


def test_flag_on_page_adds_the_panel_in_the_library_tab(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    html = call(env, 'GET', f'/research-projects/{pid}').text
    assert html.count('id="disc"') == 1 and html.index('id="library"') < html.index('id="disc"') < html.index('id="analysis"')
    assert 'Suggested for this project' in html and 'nothing about this project is sent to the Library' in html


def test_no_context_means_no_suggestions_and_no_library_request(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    d = discovery(env, pid).json()
    assert d['state'] == 'no-context' and d['results'] == [] and env['calls']['manifest'] == 0
    assert d['available'] == {'references': [], 'question': True, 'objectives': 1}


def test_references_seed_suggestions_with_explained_classified_evidence(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    add_reference(env, pid, 11)
    assert save_context(env, pid, references=['wordpress:1:post:11']).status_code == 200
    d = discovery(env, pid).json()
    assert d['state'] == 'ok'
    ids = [r['recordId'] for r in d['results']]
    assert ids[:2] == ['wordpress:1:post:12', 'wordpress:1:post:17']
    assert 'wordpress:1:post:11' not in ids  # already in the project
    first = d['results'][0]
    assert first['documented'] is False and first['evidence'] == ['classification', 'inferred']
    assert first['url'] == 'https://example.test/p12/'  # catalogue URL, never constructed
    basis = first['reasons'][0]['basis']
    assert basis == {'kind': 'reference', 'recordId': 'wordpress:1:post:11', 'title': 'Blue carbon in coastal wetlands'}
    assert {'code': 'same_series', 'evidence': 'classification', 'series': 'Coastal Systems'} in first['reasons'][0]['codes']
    assert {'code': 'shared_tags', 'evidence': 'inferred', 'tags': ['Wetlands']} in first['reasons'][0]['codes']


def test_question_objectives_and_topics_are_matched_inside_workspace(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    assert save_context(env, pid, useQuestion=True, useObjectives=True, topics=['Peat', 'Energy Systems']).status_code == 200
    d = discovery(env, pid).json()
    assert d['state'] == 'ok'
    by_id = {r['recordId']: r for r in d['results']}
    marsh = by_id['wordpress:1:post:12']['reasons']
    assert any(r['basis'] == {'kind': 'question', 'label': 'your research question'} and
               {'salt', 'marsh'} <= set(r['codes'][0]['terms']) for r in marsh)
    assert any(c['code'] == 'topic_series' for r in by_id['wordpress:1:post:15']['reasons'] for c in r['codes'])
    assert any(r['basis']['kind'] == 'topics' for r in by_id['wordpress:1:post:16']['reasons'])
    # The only Library input is the public manifest; it is requested without any argument or project data.
    assert env['calls']['manifest'] == 1 and not any('discovery' in p or 'manifest' in p for p in env['calls']['library'])


def test_manifest_request_is_the_same_public_url_for_everyone(env, monkeypatch):
    seen = []
    monkeypatch.setattr(pd, '_loader', None)
    monkeypatch.setattr(ld, '_url', lambda path, params=None: seen.append((path, params)) or 'https://library.test/m')

    class Fake:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b'{"schema": "x"}'
    monkeypatch.setattr(pd, 'build_opener', lambda *_: type('O', (), {'open': lambda self, req, timeout: Fake()})())
    assert pd._fetch_manifest() == {'schema': 'x'}
    assert seen == [(pd.MANIFEST_PATH, None)]


def test_adding_a_suggestion_uses_the_existing_verified_import_and_removes_it_from_suggestions(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    add_reference(env, pid, 11)
    save_context(env, pid, references=['wordpress:1:post:11'])
    add_reference(env, pid, 12)  # what the panel's "Add to project" button calls
    assert any('wordpress%3A1%3Apost%3A12' in p or 'wordpress:1:post:12' in p for p in env['calls']['library'])
    ids = [r['recordId'] for r in discovery(env, pid).json()['results']]
    assert 'wordpress:1:post:12' not in ids and ids[0] == 'wordpress:1:post:17'
    assert any(i['provenance'].get('libraryRecordId') == 'wordpress:1:post:12' for i in
               __import__('app.citation_studio', fromlist=['x']).collection(
                   _package(env, pid))['items'])


def _package(env, pid, who='owner'):
    from app import repository
    with app_db.get_session_factory()() as db:
        return repository.get_project(db, who, pid).package


def test_only_the_projects_own_library_references_can_be_selected(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    r = save_context(env, pid, references=['wordpress:1:post:13'])
    assert r.status_code == 422


def test_owner_isolation_write_origin_and_revision_checks(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    assert discovery(env, pid, who='someone-else').status_code == 404
    assert discovery(env, pid, who=None).status_code == 401
    assert call(env, 'POST', f'/research-projects/api/projects/{pid}/discovery/context', write=False,
                json={'expectedProjectRevision': dash(env, pid)['project']['revision']}).status_code == 403
    assert call(env, 'POST', f'/research-projects/api/projects/{pid}/discovery/context',
                json={'expectedProjectRevision': 1}).status_code == 409
    other = project(env, who='someone-else', key='1b7c6a52-6f0e-4c51-9a55-1f1f8a3e2c11')
    assert save_context(env, other, who='someone-else', useQuestion=True).status_code == 200
    assert discovery(env, pid).json()['state'] == 'no-context'  # one owner's context never affects another


def test_library_unavailable_is_a_calm_state_not_an_error(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    save_context(env, pid, useQuestion=True)

    def down():
        raise OSError('unreachable')
    env['mp'].setattr(pd, '_loader', down)
    r = discovery(env, pid)
    assert r.status_code == 200 and r.json()['state'] == 'library-unavailable' and r.json()['results'] == []


def test_unknown_or_personalized_manifests_are_rejected(env):
    with pytest.raises(ValueError):
        pd.parse_manifest(manifest(schema='other'))
    with pytest.raises(ValueError):
        pd.parse_manifest(manifest(personalized=True))
    with pytest.raises(ValueError):
        pd.parse_manifest(manifest(columns=['x']))
    cat = pd.parse_manifest(manifest(publications=[[1, 'x', 'javascript:alert(1)', 0, 0, [], '']]))
    assert cat.publications == {}


def test_saved_context_is_revisioned_and_private_to_the_project(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    before = dash(env, pid)['project']['revision']
    save_context(env, pid, topics=['Wetlands', 'Wetlands', 'Carbon'])
    assert dash(env, pid)['project']['revision'] == before + 1
    ctx = pd.context_of(_package(env, pid))
    assert ctx['topics'] == ['Wetlands', 'Carbon'] and ctx['schema'] == pd.CONTEXT_SCHEMA
    assert rp.profile_of(_package(env, pid))['researchQuestion']  # the research profile is untouched


def _pkg(question, refs=()):
    items = [{'key': f'k{i}', 'title': f'p{i}', 'url': f'https://example.test/p{i}/',
              'provenance': {'libraryRecordId': f'{pd.RECORD_PREFIX}{i}'}} for i in refs]
    return {'project': {'objects': [
        {'id': 'citation-collection', 'type': 'citation-collection',
         'collection': {'schema': 'sc-citation-collection/1.0', 'items': items}},
        {'id': 'research-project-profile', 'type': 'research-project-profile',
         'profile': {'schema': 'sc-research-project-profile/1.0', 'researchQuestion': question, 'objectives': []}}]}}


def test_strong_text_match_anchors_the_engines_related_list_with_a_named_explanation():
    cat = pd.parse_manifest(manifest())
    out = pd.suggest(cat, _pkg('How reliable is soil organic carbon measurement?', refs=[11]), {'useQuestion': True})
    by_id = {r['recordId']: r for r in out['results']}
    anchor = f'{pd.RECORD_PREFIX}13'
    assert anchor in by_id  # the direct text match itself
    peat = by_id[f'{pd.RECORD_PREFIX}16']  # shares only "carbon" with the question: reachable only through the anchor
    via = [r for r in peat['reasons'] if r['basis'].get('via')]
    assert via and via[0]['basis'] == {'kind': 'question', 'label': 'your research question',
                                       'via': {'recordId': anchor, 'title': 'Soil organic carbon measurement'}}
    assert {c['code'] for c in via[0]['codes']} == {'same_series', 'shared_tags'}
    assert via[0]['codes'][1]['tags'] == ['Carbon'] or via[0]['codes'][0]['tags'] == ['Carbon']
    assert f'{pd.RECORD_PREFIX}11' not in by_id  # already in the project: never suggested back through an anchor


def test_anchors_need_a_strong_match():
    cat = pd.parse_manifest(manifest())
    out = pd.suggest(cat, _pkg('Peat carbon'), {'useQuestion': True})  # two terms, weak: no anchor expansion
    assert not any(r['basis'].get('via') for res in out['results'] for r in res['reasons'])


# --- relevance: question vocabulary and field coherence (ranking only) --------------------------------------------

def test_generic_question_words_are_ignored_and_field_coherence_only_reorders(monkeypatch):
    cat = pd.parse_manifest(manifest())
    assert 'drive' not in [t for t in pd.terms('What drives carbon storage?') if t not in pd._QUESTION_STOP]
    pkg, ctx = _pkg('How do coastal wetlands and seagrass meadows store blue carbon?'), {'useQuestion': True}
    monkeypatch.setattr(pd, 'FIELD_COHERENCE', 0.0)
    flat = {r['recordId']: r['reasons'] for r in pd.suggest(cat, pkg, ctx)['results']}
    monkeypatch.setattr(pd, 'FIELD_COHERENCE', 1.0)
    out = pd.suggest(cat, pkg, ctx)['results']
    assert {r['recordId']: r['reasons'] for r in out} == flat  # same suggestions, same explanations
    assert all(r['field'] == 'Natural Science' for r in out[:2])


# --- privacy, permissions and project-context isolation ------------------------------------------------------------

def test_manifest_request_carries_no_credentials_cookies_or_project_data(monkeypatch):
    sent = []
    monkeypatch.setattr(pd, '_loader', None)
    monkeypatch.setattr(ld, '_url', lambda path, params=None: 'https://library.test' + path)

    class Fake:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b'{}'
    monkeypatch.setattr(pd, 'build_opener', lambda *_: type('O', (), {
        'open': lambda self, req, timeout: sent.append(req) or Fake()})())
    pd._fetch_manifest()
    req = sent[0]
    assert req.get_method() == 'GET' and req.data is None and req.full_url == 'https://library.test' + pd.MANIFEST_PATH
    assert {k.lower() for k, _ in req.header_items()} == {'accept', 'user-agent'}


def test_project_text_never_reaches_logs(env, caplog):
    import logging
    env['mp'].setenv(pd.FLAG, '1')
    caplog.set_level(logging.DEBUG)
    pid = project(env, objectives=('CONFIDENTIAL-OBJECTIVE-7f3a',))
    rev = dash(env, pid)['project']['revision']
    call(env, 'POST', f'/research-projects/api/projects/{pid}/overview', json={
        'expectedProjectRevision': rev, 'researchQuestion': 'CONFIDENTIAL-QUESTION-9c1e wetland carbon storage',
        'objectives': ['CONFIDENTIAL-OBJECTIVE-7f3a'], 'status': 'active', 'milestones': []})
    caplog.clear()  # only discovery activity is under test
    assert save_context(env, pid, useQuestion=True, useObjectives=True, topics=['CONFIDENTIAL-TOPIC-22b0']).status_code == 200
    assert discovery(env, pid).status_code == 200
    assert 'CONFIDENTIAL' not in caplog.text


def test_one_owners_projects_are_isolated_from_each_other(env):
    env['mp'].setenv(pd.FLAG, '1')
    a = project(env)
    b = project(env, key='5d0e9c1b-3a2f-4e6d-8b7c-9a1f2e3d4c5b')
    add_reference(env, b, 13)
    assert save_context(env, a, references=['wordpress:1:post:13']).status_code == 422  # B's reference, not A's
    assert save_context(env, b, references=['wordpress:1:post:13']).status_code == 200
    view_a = discovery(env, a).json()
    assert view_a['state'] == 'no-context' and view_a['available']['references'] == []
    assert [r['recordId'] for r in discovery(env, b).json()['results']][0] == 'wordpress:1:post:16'


def test_signed_out_and_cross_owner_writes_are_refused(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    rev = dash(env, pid)['project']['revision']
    path = f'/research-projects/api/projects/{pid}/discovery/context'
    assert call(env, 'POST', path, who=None, json={'expectedProjectRevision': rev, 'useQuestion': True}).status_code == 401
    assert call(env, 'POST', path, who='someone-else', json={'expectedProjectRevision': rev, 'useQuestion': True}).status_code == 404
    assert dash(env, pid)['project']['revision'] == rev


# --- Citation Studio integration ("Add to project") ----------------------------------------------------------------

def test_add_to_project_rejects_stale_revision_and_unverifiable_records_without_changing_the_project(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    rev = dash(env, pid)['project']['revision']
    imp = f'/publication/citations/projects/{pid}/import-library'
    assert call(env, 'POST', imp, json={'recordId': 'wordpress:1:post:12', 'expectedProjectRevision': rev - 1}).status_code == 409

    def withdrawn(path, params=None, *, loader=None):  # the Library now reports the record as not public
        obj = research_object(path.rsplit('/', 1)[1].replace('%3A', ':'))
        obj['publication'] = {**obj['publication'], 'status': 'draft'}
        return obj
    env['mp'].setattr(ld, '_fetch', withdrawn)
    r = call(env, 'POST', imp, json={'recordId': 'wordpress:1:post:12', 'expectedProjectRevision': rev})
    assert r.status_code == 404
    assert dash(env, pid)['project']['revision'] == rev


def test_add_to_project_twice_keeps_a_single_reference(env):
    env['mp'].setenv(pd.FLAG, '1')
    pid = project(env)
    add_reference(env, pid, 12)
    rev = dash(env, pid)['project']['revision']
    r = call(env, 'POST', f'/publication/citations/projects/{pid}/import-library',
             json={'recordId': 'wordpress:1:post:12', 'expectedProjectRevision': rev})
    items = __import__('app.citation_studio', fromlist=['x']).collection(_package(env, pid))['items']
    assert sum(i['provenance'].get('libraryRecordId') == 'wordpress:1:post:12' for i in items) == 1, r.status_code
