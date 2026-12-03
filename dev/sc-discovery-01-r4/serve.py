"""SC-DISCOVERY-01 R4 local prototype: the real Workspace research-project router on a throwaway SQLite database,
with synthetic research projects, connected to a locally running Library backend (SC-DISCOVERY-01 dev stack).

    python dev/sc-discovery-01-r4/serve.py --library http://localhost:18487 --port 18490

Local development only: one synthetic signed-in researcher, no Identity, no Postgres, no production data. The local
Library catalogue mirrors public production content; its local links are mapped back to the public site URLs so the
Library's own provenance checks (https canonical URLs) pass unchanged.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / 'backend'
sys.path.insert(0, str(ROOT))

ap = argparse.ArgumentParser()
ap.add_argument('--library', default='http://localhost:18487')
ap.add_argument('--local-site', default='http://localhost:18480')
ap.add_argument('--public-site', default='https://sustainablecatalyst.com')
ap.add_argument('--port', type=int, default=18490)
args = ap.parse_args()

work = Path(tempfile.mkdtemp(prefix='sc-r4-'))
os.environ.update(SC_WORKSPACE_REPORTING_STUDIO_ENABLED='1', SC_WORKSPACE_PROJECT_DISCOVERY='1',
                  SC_WORKSPACE_OBJECT_STORAGE_ROOT=str(work / 'objects'))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app import db as app_db, library_discovery_v3841 as ld, project_discovery as pd, wxr_private_projects  # noqa: E402
from app.models import (ArtifactHead, ArtifactRevision, Base, DomainMutationReceipt, NotebookHead,  # noqa: E402
                        ProjectHead, ProjectRevision)


@compiles(JSONB, 'sqlite')
def _jsonb(_type, _compiler, **_kw):
    return 'JSON'


engine = create_engine(f'sqlite:///{work / "workspace.db"}', connect_args={'check_same_thread': False})
Base.metadata.create_all(engine, tables=[t.__table__ for t in (
    ProjectHead, ProjectRevision, DomainMutationReceipt, ArtifactHead, ArtifactRevision, NotebookHead)])
with engine.begin() as conn:
    for ddl in (
        'CREATE TABLE workspace_private_research_projects (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
        'title TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_key, project_id))',
        'CREATE TABLE workspace_private_research_branches (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
        'branch_id TEXT NOT NULL, name TEXT NOT NULL, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, '
        'PRIMARY KEY (user_key, project_id, branch_id))',
        'CREATE TABLE workspace_private_research_artifacts (user_key TEXT NOT NULL, project_id TEXT NOT NULL, '
        'branch_id TEXT NOT NULL, artifact_id TEXT NOT NULL, filename TEXT NOT NULL, media_type TEXT NOT NULL, '
        'sha256 TEXT NOT NULL, byte_count INTEGER NOT NULL, evidence_status TEXT NOT NULL, '
        'created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_key, artifact_id))',
    ):
        conn.execute(text(ddl))
factory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
app_db.get_session_factory = lambda: factory

ORIGIN = f'http://localhost:{args.port}'
wxr_private_projects.ORIGIN = ORIGIN
wxr_private_projects.session_payload_from_request = \
    lambda request: {'sub': request.headers.get('x-dev-sub') or 'synthetic-researcher'}


def library_json(path: str, params: dict | None = None) -> dict:
    url = args.library + path + ('?' + urllib.parse.urlencode(params) if params else '')
    raw = urllib.request.urlopen(url, timeout=20).read().decode()
    return json.loads(raw.replace(args.local_site, args.public_site))


ld._fetch = lambda path, params=None, *, loader=None: library_json(path, params)  # the Library HTTP boundary
pd._loader = lambda: library_json(pd.MANIFEST_PATH)

from app.research_reporting import router  # noqa: E402

app = FastAPI()
app.include_router(router)
client = TestClient(app)
BASE = '/v1/private-research/reporting-studio'

PROJECTS = [  # synthetic research projects; references are real public Library records
    {'key': '00000000-0000-4000-8000-000000000001', 'title': 'Restored salt marsh carbon accounting',
     'area': 'climate-land-carbon', 'type': 'investigation',
     'question': 'How much carbon do restored salt marsh and coastal wetlands store, and how reliably can it be measured?',
     'objectives': ['Compare carbon accumulation in restored and natural wetlands',
                    'Quantify measurement uncertainty in sediment carbon estimates'],
     'refs': ['wordpress:1:post:15670', 'wordpress:1:post:8670'], 'use': [0, 1], 'topics': ['Wetlands', 'Blue carbon']},
    {'key': '00000000-0000-4000-8000-000000000002', 'title': 'Distribution-grid flexibility for rural electrification',
     'area': 'sustainable-development', 'type': 'policy-analysis',
     'question': 'Which grid flexibility measures make rural electrification affordable and reliable?',
     'objectives': ['Assess battery storage and demand response for mini-grids'],
     'refs': ['wordpress:1:post:19162', 'wordpress:1:post:3787'], 'use': [0, 1], 'topics': []},
    {'key': '00000000-0000-4000-8000-000000000003', 'title': 'Measurement uncertainty in field ecology',
     'area': 'climate-land-carbon', 'type': 'data-methods',
     'question': 'How should calibration and measurement noise be reported in long-term ecological monitoring?',
     'objectives': ['Develop a reproducible uncertainty-reporting protocol'],
     'refs': ['wordpress:1:post:7899', 'wordpress:1:post:8017'], 'use': [0], 'topics': ['Reproducibility']},
    {'key': '00000000-0000-4000-8000-000000000004', 'title': 'Algorithmic triage in public health systems',
     'area': 'governance-law-institutions', 'type': 'paper',
     'question': 'What governance safeguards should apply when algorithms triage public health resources?',
     'objectives': [], 'refs': [], 'use': [], 'topics': ['Public health', 'Algorithmic accountability']},
]


def post(path: str, body: dict, who: str | None = None) -> dict:
    headers = {'Origin': ORIGIN, **({'x-dev-sub': who} if who else {})}
    r = client.post(BASE + path, json=body, headers=headers)
    r.raise_for_status()
    return r.json()


def revision(pid: str, who: str | None = None) -> int:
    return client.get(f'{BASE}/research-projects/api/projects/{pid}',
                      headers={'x-dev-sub': who} if who else {}).json()['project']['revision']


ids = []
for p in PROJECTS:
    pid = post('/research-projects/api/projects', {
        'creationKey': p['key'], 'title': p['title'], 'area': {'slug': p['area']}, 'researchQuestion': p['question'],
        'description': 'Synthetic project for the SC-DISCOVERY-01 R4 prototype.', 'projectType': p['type']})['project']['projectId']
    ids.append(pid)
    post(f'/research-projects/api/projects/{pid}/overview', {
        'expectedProjectRevision': revision(pid), 'researchQuestion': p['question'], 'objectives': p['objectives'],
        'status': 'active', 'milestones': []})
    for rid in p['refs']:
        post(f'/publication/citations/projects/{pid}/import-library',
             {'recordId': rid, 'expectedProjectRevision': revision(pid)})
    post(f'/research-projects/api/projects/{pid}/discovery/context', {
        'expectedProjectRevision': revision(pid), 'references': [p['refs'][i] for i in p['use']],
        'useQuestion': True, 'useObjectives': bool(p['objectives']), 'topics': p['topics']})
# A second researcher's project, never visible to the first.
other = post('/research-projects/api/projects', {
    'creationKey': '00000000-0000-4000-8000-000000000009', 'title': 'Another researcher: confidential project',
    'area': {'slug': 'sustainable-development'}, 'researchQuestion': 'Confidential question about grid tariffs.'},
    who='another-researcher')['project']['projectId']

print(json.dumps({'workspace': f'{ORIGIN}{BASE}/research-projects', 'projects': ids, 'otherOwnerProject': other,
                  'data': str(work)}, indent=1), flush=True)

import uvicorn  # noqa: E402

uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning')
