"""SC-RI-01 local prototype: Research intelligence in the real Workspace project dashboard.

    python dev/sc-ri-01/serve.py --entries <local extraction entries.jsonl> [--communities <D-J result.json>
        --topics <topic-graph.json>] --library http://localhost:18487 --port 18491

Local development only. Same setup as the R4 prototype (dev/sc-discovery-01-r4/serve.py): the real Reporting Studio
router on a throwaway SQLite database, one synthetic signed-in researcher, no Identity, no production data.

* Library catalogue: the local Library backend's public manifest (R4), with local links mapped to the public URLs.
* Public citation corpus: the Library's B4 contract (``sc-library-corpus-citations/1.0``) served in process from a
  local reference-extraction file (the B1-B3 extractor's output). This adapter approximates the B1-B3 population for
  the prototype; it is not the B4 code and nothing is written to any database. Corpus-derived data stays local.
* Topic communities (optional): a local D-J result, shown as a labelled local evaluation (expert review pending).
  Without ``--communities`` the view shows the RT-6 deferral, as production would.
* Synthetic projects: bibliographies drawn from works the local corpus cites, imported through Citation Studio
  (a CSL-JSON reference file and Library records), plus a text-only note that cannot be compared.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / 'backend'
sys.path.insert(0, str(ROOT))

ap = argparse.ArgumentParser()
ap.add_argument('--entries', required=True)
ap.add_argument('--communities')
ap.add_argument('--topics')
ap.add_argument('--library', default='http://localhost:18487')
ap.add_argument('--local-site', default='http://localhost:18480')
ap.add_argument('--public-site', default='https://sustainablecatalyst.com')
ap.add_argument('--port', type=int, default=18491)
args = ap.parse_args()

work = Path(tempfile.mkdtemp(prefix='sc-ri01-'))
os.environ.update(SC_WORKSPACE_REPORTING_STUDIO_ENABLED='1', SC_WORKSPACE_PROJECT_DISCOVERY='1',
                  SC_WORKSPACE_CITATION_ANALYSIS='1', SC_WORKSPACE_RESEARCH_INTELLIGENCE='1',
                  SC_WORKSPACE_OBJECT_STORAGE_ROOT=str(work / 'objects'),
                  SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN='https://library.sustainablecatalyst.com')

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app import (citation_analysis as ca, db as app_db, library_discovery_v3841 as ld,  # noqa: E402
                 project_discovery as pd, research_intelligence as ri, wxr_private_projects)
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
    raw = urllib.request.urlopen(url, timeout=30).read().decode()
    return json.loads(raw.replace(args.local_site, args.public_site))


# Public catalogue (R4 manifest) and the URL -> Library record map used to resolve cited Library publications.
MANIFEST = library_json(pd.MANIFEST_PATH)
CAT = pd.parse_manifest(MANIFEST)


def norm(url: str) -> str:
    m = re.match(r'^https?://(?:www\.)?([^/?#]+)([^?#]*)', url.strip(), re.I)
    return (m.group(1).lower() + m.group(2).rstrip('/')) if m else url


BY_URL = {norm(p.url): p for p in CAT.publications.values()}

# Public corpus (B4 contract) from the local extraction: one row per (citing publication, cited work).
ROWS, CITED_TEXT, seen = [], {}, set()
for line in open(args.entries, encoding='utf-8'):
    e = json.loads(line)
    if e.get('kind') != 'citation' or e['post_id'] not in CAT.publications:
        continue
    citing = pd.RECORD_PREFIX + str(e['post_id'])
    if e.get('dois'):
        cited = {'record_id': None, 'external_work': True, 'identifier_type': 'doi', 'identifier_value': e['dois'][0].lower()}
    elif e.get('hrefs'):
        pub = BY_URL.get(norm(e['hrefs'][0]))
        cited = {'record_id': pub.record_id if pub else None, 'external_work': pub is None, 'identifier_type': 'url',
                 'identifier_value': pub.url if pub else e['hrefs'][0]}
    else:
        continue
    ident = cited['record_id'] or f"{cited['identifier_type']}:{cited['identifier_value']}"
    if (citing, ident) in seen:
        continue
    seen.add((citing, ident))
    CITED_TEXT.setdefault(ident, e['text'][:300])
    ROWS.append({'citation_id': len(ROWS) + 1, 'citation_key': f'{len(ROWS) + 1:064d}', 'relation_type': 'cites',
                 'citing_record_id': citing, 'cited': {**cited, 'overlap_identity': None},
                 'resolution_status': 'resolved' if cited['record_id'] else 'unresolved',
                 'provenance': {'extraction_method': 'parser', 'source': 'local-extraction'}})
FINGERPRINT = hashlib.sha256(json.dumps([[r['citing_record_id'], r['cited']] for r in ROWS], sort_keys=True).encode()).hexdigest()


def corpus_page(params: dict) -> dict:
    after, limit = int(params['after']), int(params['limit'])
    page = ROWS[after:after + limit]  # citation_id == position + 1
    more = after + limit < len(ROWS)
    return {'schema': ca.CORPUS_SCHEMA, 'corpus': {'citations': len(ROWS), 'fingerprint_sha256': FINGERPRINT},
            'page': {'after': after, 'limit': limit, 'count': len(page), 'next_after': page[-1]['citation_id'] if more else None},
            'citing_records': {}, 'items': page}


def fetch(path, params=None, *, loader=None):  # the Library HTTP boundary
    if path == ca.CORPUS_PATH:
        return corpus_page(params)
    return library_json(path, params)


ld._fetch = fetch
pd._loader = lambda: MANIFEST

# Topic communities (local D-J result), labelled by their most frequent topics among member publications.
if args.communities and args.topics:
    result = json.load(open(args.communities))
    tg = json.load(open(args.topics))
    tcomm = {t: m['community'] for t, m in result['topic_memberships'].items()}
    counts: dict[str, Counter] = defaultdict(Counter)
    for pub, topics in tg['publication_topics'].items():
        for t in topics:
            if t in tcomm:
                counts[tcomm[t]][t] += 1
    labels = {c: ', '.join(tg['topics'][t] for t, _ in cnt.most_common(3)) for c, cnt in counts.items()}
    fixture = {**{k: result[k] for k in ('schema', 'method', 'input_fingerprint_sha256', 'publication_memberships',
                                         'limitations', 'stability_semantics')}, 'labels': labels,
               'review_status': 'pending-expert-review'}
    ri.community_source = lambda: fixture

from app.research_reporting import router  # noqa: E402

app = FastAPI()
app.include_router(router)
client = TestClient(app)
BASE = '/v1/private-research/reporting-studio'


def post(path: str, body: dict) -> dict:
    r = client.post(BASE + path, json=body, headers={'Origin': ORIGIN})
    r.raise_for_status()
    return r.json()


def revision(pid: str) -> int:
    return client.get(f'{BASE}/research-projects/api/projects/{pid}').json()['project']['revision']


# Synthetic projects: each starts from the bibliography of one public publication (a realistic reading list), keeps
# part of it, and adds works cited elsewhere in another field, so relationships and field crossings are visible.
citers_of: dict[str, set] = defaultdict(set)
refs_of: dict[str, list] = defaultdict(list)
for r in ROWS:
    ident = r['cited']['record_id'] or f"{r['cited']['identifier_type']}:{r['cited']['identifier_value']}"
    citers_of[ident].add(r['citing_record_id'])
    refs_of[r['citing_record_id']].append(r['cited'])


def shared_score(rec: str) -> int:
    return sum(1 for c in refs_of[rec] if len(citers_of[c['record_id'] or f"{c['identifier_type']}:{c['identifier_value']}"]) > 1)


def by_field(field: str) -> list[str]:
    recs = [p.record_id for p in CAT.publications.values() if p.field == field and len(refs_of[p.record_id]) >= 8]
    return sorted(recs, key=lambda r: (-shared_score(r), r))


def csl(cited: dict) -> dict | None:
    ident = cited['record_id'] or f"{cited['identifier_type']}:{cited['identifier_value']}"
    title = re.sub(r'\s+', ' ', CITED_TEXT.get(ident, '')).strip()[:240] or cited['identifier_value']
    if cited['identifier_type'] == 'doi':
        return {'type': 'article-journal', 'title': title, 'DOI': cited['identifier_value']}
    return {'type': 'webpage', 'title': title, 'URL': cited['identifier_value']}


fields = Counter(p.field for p in CAT.publications.values() if p.field)
PLAN = []
for main_field, other_field, title, question in (
        (fields.most_common(2)[0][0], fields.most_common(2)[1][0], 'Systems evidence for a regional transition plan',
         'Which evidence base supports a regional sustainability transition plan, and where does it cross disciplines?'),
        (fields.most_common(3)[2][0], fields.most_common(3)[0][0], 'Measurement and indicators review',
         'How are indicators and measurement methods used across the collected literature?')):
    seed, extra = by_field(main_field)[0], by_field(other_field)[0]
    picks = [c for c in refs_of[seed] if len(citers_of[c['record_id'] or f"{c['identifier_type']}:{c['identifier_value']}"]) > 1][:10]
    picks += [c for c in refs_of[extra] if len(citers_of[c['record_id'] or f"{c['identifier_type']}:{c['identifier_value']}"]) > 1][:4]
    PLAN.append((title, question, picks))

ids = []
for n, (title, question, picks) in enumerate(PLAN, 1):
    pid = post('/research-projects/api/projects', {
        'creationKey': f'00000000-0000-4000-8000-00000000010{n}', 'title': title, 'area': {'slug': 'sustainable-development'},
        'researchQuestion': question, 'description': 'Synthetic project for the SC-RI-01 local prototype.',
        'projectType': 'investigation'})['project']['projectId']
    ids.append(pid)
    library = [c['record_id'] for c in picks if c['record_id']]
    external = [x for x in (csl(c) for c in picks if not c['record_id']) if x]
    external.append({'type': 'report', 'title': 'Unpublished stakeholder workshop notes (no identifier)'})
    raw = json.dumps(external, ensure_ascii=False).encode()
    doc = post(f'/research-projects/api/projects/{pid}/documents', {
        'filename': 'reading-list.json', 'role': 'reference', 'contentBase64': base64.b64encode(raw).decode()})
    post(f'/publication/citations/projects/{pid}/import-source',
         {'sourceArtifactId': doc['artifactId'], 'expectedProjectRevision': revision(pid)})
    for rid in dict.fromkeys(library):
        post(f'/publication/citations/projects/{pid}/import-library', {'recordId': rid, 'expectedProjectRevision': revision(pid)})

print(json.dumps({'workspace': f'{ORIGIN}{BASE}/research-projects',
                  'projects': [f'{ORIGIN}{BASE}/research-projects/{p}#intelligence' for p in ids],
                  'corpus': {'citations': len(ROWS), 'fingerprint': FINGERPRINT[:16]},
                  'communities': bool(args.communities), 'data': str(work)}, indent=1), flush=True)

import uvicorn  # noqa: E402

uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning')
