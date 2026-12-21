"""SC-AUTHOR-01 / AUTHOR-02B: workbook range -> dataset revision -> existing notebook runtime -> SC-OUTPUT -> manuscript.

PostgreSQL integration (real notebook plans, jobs, worker execution, compute receipts and run verification), run when
SC_WORKSPACE_DATABASE_URL points at a disposable PostgreSQL database. Synthetic data only. Reference values: rates
2, 4, 6, 8 t/ha give mean 5 and sample standard deviation sqrt(20/3) = 2.581988897...
"""
import base64
import io
import math
import os
import tempfile
import uuid

import pytest

PG = os.getenv('SC_WORKSPACE_DATABASE_URL', '').startswith('postgresql')
pg = pytest.mark.skipif(not PG, reason='needs a disposable PostgreSQL SC_WORKSPACE_DATABASE_URL')

ORIGIN = {'Origin': 'https://workspace.sustainablecatalyst.com'}
S = '/v1/private-research/reporting-studio'
P = S + '/publication'
RATES, REMOVALS = [8, 2, 6, 4], [3.9, 1.1, 3.2, 1.9]


def workbook_bytes(rows):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = 'Trial'
    ws.append(['plot', 'rate', 'removal'])
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def studio(monkeypatch):
    monkeypatch.setenv('SC_WORKSPACE_REPORTING_STUDIO_ENABLED', '1')
    monkeypatch.setenv('SC_WORKSPACE_OBJECT_STORAGE_ROOT', tempfile.mkdtemp(prefix='sc-author02b-'))
    from app.config import get_settings
    get_settings.cache_clear()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import wxr_private_projects
    from app.db import initialize_schema
    initialize_schema()
    monkeypatch.setattr(wxr_private_projects, 'session_payload_from_request',
                        lambda request: {'sub': request.headers['x-test-sub']} if request.headers.get('x-test-sub') else None)
    from app.research_reporting import router
    app = FastAPI()
    app.include_router(router)
    owner = 'author02b-' + uuid.uuid4().hex[:8]
    client = TestClient(app, raise_server_exceptions=False)

    def call(method, path, who=owner, **kw):
        headers = {'x-test-sub': who, **(ORIGIN if method != 'GET' else {})} if who else {}
        return client.request(method, path, headers=headers, **kw)
    r = call('POST', S + '/research-projects/api/projects', json={
        'creationKey': str(uuid.uuid4()), 'title': 'SYNTHETIC biochar trial', 'area': {'slug': 'climate-land-carbon'},
        'researchQuestion': 'Does removal rise with application rate?', 'description': 'Synthetic test project.'})
    assert r.status_code in (200, 201), r.text
    yield call, owner, r.json()['project']['projectId']
    get_settings.cache_clear()


def project_revision(call, pid):
    return call('GET', P + '/workbooks/projects/' + pid).json()['projectRevision']


def run_jobs(owner, plan_id):
    """What the worker does: claim and process each queued step of the plan until it settles."""
    from app import worker
    from app.db import session_scope
    from app.models import JobRecord
    from app.notebook_orchestration import get_plan
    for _ in range(6):
        with session_scope() as db:
            plan = get_plan(db, owner, plan_id)
            pending = [s['jobId'] for s in plan.steps_json if s.get('jobId') and s.get('state') == 'queued']
            status = plan.status
        if not pending:
            return status
        for job_id in pending:
            with session_scope() as db:
                row = db.get(JobRecord, {'user_key': owner, 'job_id': job_id})
                row.status, row.attempt = 'running', row.attempt + 1
                db.commit()
                db.refresh(row)
                db.expunge(row)
            worker.process_job(row)
    return status


def setup_dataset(call, pid, rows):
    wb = call('POST', P + '/workbooks/projects/' + pid + '/import', json={
        'title': 'SYNTHETIC trial sheet', 'filename': 'trial.xlsx', 'contentBase64': base64.b64encode(workbook_bytes(rows)).decode(),
        'expectedProjectRevision': project_revision(call, pid)})
    assert wb.status_code == 201, wb.text
    wid = wb.json()['workbook']['workbookId']
    reg = call('POST', P + f'/workbooks/projects/{pid}/workbooks/{wid}/datasets', json={
        'revision': 1, 'sheet': 'Trial', 'range': f'A1:C{len(rows) + 1}', 'header': True,
        'columns': [{'name': 'plot', 'type': 'string', 'role': 'identifier'},
                    {'name': 'rate', 'type': 'number', 'unit': 't/ha'},
                    {'name': 'removal', 'type': 'number', 'unit': 't CO2/ha'}],
        'name': 'SYNTHETIC removal by rate', 'rights': {'basis': 'synthetic', 'statement': 'Synthetic values for tests.'},
        'expectedProjectRevision': project_revision(call, pid)})
    assert reg.status_code == 201, reg.text
    return wid, reg.json()['dataset']


FIGURE = {'figureId': 'removal-by-rate', 'title': 'SYNTHETIC removal by application rate', 'rowsPath': 'result.rows',
          'mark': 'point', 'x': {'field': 'rate', 'label': 'Application rate', 'unit': 't/ha'},
          'y': {'field': 'removal', 'label': 'CO2 removal', 'unit': 't CO2/ha'}, 'evidenceClass': 'hypothetical',
          'caption': 'SYNTHETIC CO2 removal by biochar application rate', 'altText': 'Scatter of synthetic removal against rate.',
          'interpretation': 'Removal rises with rate in this synthetic set.', 'limitations': ['Synthetic values; four plots.']}


@pg
def test_dataset_analysis_runs_through_the_existing_runtime_and_registers_an_output(studio):
    call, owner, pid = studio
    wid, ds = setup_dataset(call, pid, [(f'P{i:02d}', r, m) for i, (r, m) in enumerate(zip(RATES, REMOVALS), 1)])
    body = {'datasetId': ds['datasetId'], 'datasetRevision': ds['datasetRevision'], 'x': {'name': 'rate'},
            'y': {'name': 'removal'}, 'title': 'SYNTHETIC removal by rate analysis'}
    assert call('POST', P + '/analyses/projects/' + pid, json={**body, 'x': {'name': 'plot'},
                'expectedProjectRevision': project_revision(call, pid)}).status_code == 422  # identifiers are not numeric
    r = call('POST', P + '/analyses/projects/' + pid, json={**body, 'expectedProjectRevision': project_revision(call, pid)})
    assert r.status_code == 201, r.text
    a = r.json()['analysis']
    assert a['planStatus'] == 'running' and a['ready'] is False and a['notebookId'].startswith('nb-analysis-')
    assert run_jobs(owner, a['planId']) == 'succeeded'
    again = call('POST', P + '/analyses/projects/' + pid, json={**body, 'expectedProjectRevision': project_revision(call, pid)})
    assert again.status_code == 200 and again.json()['replayed'] is True                        # no second run
    a = call('GET', P + '/analyses/projects/' + pid).json()['analyses'][0]
    assert a['ready'] and a['stale'] == [] and a['figureRows'] == 4
    rate = a['statistics']['rate']
    assert rate['unit'] == 't/ha' and rate['count'] == 4 and rate['mean'] == 5
    assert math.isclose(rate['std'], math.sqrt(20 / 3), rel_tol=1e-12) and rate['median'] == 5
    assert a['summaryRun']['integrity'] == 'verified' and a['summaryRun']['inputLineage'] == 'artifact-bound-verified'
    reg = call('POST', P + '/scientific-outputs/projects/' + pid + '/register', json={
        'notebookId': a['notebookId'], 'revision': a['notebookRevision'], 'cellId': 'figure', 'figure': FIGURE,
        'table': {'caption': 'SYNTHETIC removal by application rate, per plot', 'significantFigures': 3},
        'rights': {'status': 'owner-declared', 'license': 'CC-BY-4.0', 'rightsHolder': 'Synthetic Author',
                   'statement': 'Synthetic computation written for this test; no third-party material.'},
        'citation': 'Synthetic Author (2026) SYNTHETIC biochar trial analysis.',
        'expectedProjectRevision': project_revision(call, pid)})
    assert reg.status_code == 201, reg.text
    out = reg.json()['output']
    source = f"workspace-dataset:{ds['datasetId']}@r{ds['datasetRevision']}"
    assert out['insertable'] is False and source in out['blockers'][0]       # each input needs its own licence
    assert call('GET', P + f'/scientific-outputs/projects/{pid}/outputs/removal-by-rate/versions/1/insertion').status_code == 409
    upd = call('POST', P + f'/scientific-outputs/projects/{pid}/outputs/removal-by-rate/versions/1/rights', json={
        'rights': {'status': 'owner-declared', 'license': 'CC-BY-4.0', 'rightsHolder': 'Synthetic Author',
                   'statement': 'Synthetic computation written for this test; no third-party material.',
                   'sourceLicences': {source: 'CC0-1.0'}}, 'expectedProjectRevision': project_revision(call, pid)})
    assert upd.status_code in (200, 201), upd.text
    ins = call('GET', P + f'/scientific-outputs/projects/{pid}/outputs/removal-by-rate/versions/1/insertion')
    assert ins.status_code == 200 and ins.json()['integrity'] and set(ins.json()['integrity'].values()) == {'verified'}
    assert 'removal-by-rate' in ins.json()['markdown']
    v = call('GET', P + f'/scientific-outputs/projects/{pid}/outputs/removal-by-rate/versions/1').json()
    assert v['dataset'][0]['sourceId'] == f"workspace-dataset:{ds['datasetId']}@r{ds['datasetRevision']}"
    assert v['table']['rows'] == [['2', '1.10'], ['4', '1.90'], ['6', '3.20'], ['8', '3.90']]   # sorted by rate, 3 s.f.
    assert v['table']['headers'] == ['Application rate (t/ha)', 'CO2 removal (t CO2/ha)']
    # a later workbook edit marks the analysis stale; nothing is re-run or replaced
    assert call('POST', P + f'/workbooks/projects/{pid}/workbooks/{wid}/edits', json={
        'edits': [{'sheet': 'Trial', 'cell': 'C2', 'type': 'number', 'value': 4.1}],
        'expectedProjectRevision': project_revision(call, pid), 'expectedWorkbookRevision': 1}).status_code == 201
    a2 = call('GET', P + '/analyses/projects/' + pid).json()['analyses'][0]
    assert a2['stale'] and 'Workbook' in a2['stale'][0] and a2['statistics'] == a['statistics']
    assert call('GET', P + f'/scientific-outputs/projects/{pid}/outputs/removal-by-rate/versions/1').json()['version'] == 1


@pg
def test_analysis_refusals(studio):
    call, owner, pid = studio
    _, ds = setup_dataset(call, pid, [('P01', 2, 1.0), ('P02', 4, 2.0)])
    body = {'datasetId': ds['datasetId'], 'datasetRevision': ds['datasetRevision'], 'x': {'name': 'rate'},
            'y': {'name': 'removal'}, 'title': 'SYNTHETIC refusal checks'}
    assert call('POST', P + '/analyses/projects/' + pid, json={**body, 'datasetRevision': 9,
                'expectedProjectRevision': project_revision(call, pid)}).status_code == 404
    assert call('POST', P + '/analyses/projects/' + pid, json={**body, 'y': {'name': 'rate'},
                'expectedProjectRevision': project_revision(call, pid)}).status_code == 422
    assert call('POST', P + '/analyses/projects/' + pid, json={**body, 'expectedProjectRevision': 1}).status_code == 409
    assert call('POST', P + '/analyses/projects/' + pid, who='someone-else', json={
        **body, 'expectedProjectRevision': project_revision(call, pid)}).status_code == 404
    assert call('GET', P + '/analyses/projects/' + pid, who=None).status_code == 401


@pg
def test_missing_values_follow_the_declared_policy(studio):
    """A blank rate is null in the dataset (declared policy), excluded from the statistics and counted as missing."""
    call, owner, pid = studio
    _, ds = setup_dataset(call, pid, [('P01', 2, 1.1), ('P02', 4, 1.9), ('P03', None, 2.5), ('P04', 6, 3.2), ('P05', 8, 3.9)])
    r = call('POST', P + '/analyses/projects/' + pid, json={'datasetId': ds['datasetId'], 'datasetRevision': ds['datasetRevision'],
             'x': {'name': 'rate'}, 'y': {'name': 'removal'}, 'title': 'SYNTHETIC null policy check',
             'expectedProjectRevision': project_revision(call, pid)})
    assert run_jobs(owner, r.json()['analysis']['planId']) == 'succeeded'
    rate = call('GET', P + '/analyses/projects/' + pid).json()['analyses'][0]['statistics']['rate']
    assert (rate['count'], rate['missing'], rate['mean']) == (4, 1, 5)


@pg
def test_a_failed_run_is_never_shown_as_a_result(studio, monkeypatch):
    from app import compute

    def broken(payload, cb):
        raise RuntimeError('synthetic runtime failure')
    monkeypatch.setitem(compute._EXECUTORS, 'workspace.compute.describe', broken)
    call, owner, pid = studio
    _, ds = setup_dataset(call, pid, [('P01', 2, 1.0), ('P02', 4, 2.0)])
    r = call('POST', P + '/analyses/projects/' + pid, json={'datasetId': ds['datasetId'], 'datasetRevision': ds['datasetRevision'],
             'x': {'name': 'rate'}, 'y': {'name': 'removal'}, 'title': 'SYNTHETIC failure check',
             'expectedProjectRevision': project_revision(call, pid)})
    run_jobs(owner, r.json()['analysis']['planId'])
    a = call('GET', P + '/analyses/projects/' + pid).json()['analyses'][0]
    assert a['planStatus'] != 'succeeded' and a['ready'] is False and a['statistics'] is None
