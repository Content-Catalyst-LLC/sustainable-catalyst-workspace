"""SC-RI-01 local prototype: Research intelligence in the real Workspace project dashboard.

    python dev/sc-ri-01/serve.py --entries <local extraction entries.jsonl> \
        [--library-citations http://localhost:18497]   # the real B4 API (dev/sc-ri-01/library-env) instead of the file
        [--communities <D-J result.json> --topics <topic-graph.json>] --library http://localhost:18487 --port 18491

Local development only. Same setup as the R4 prototype (dev/sc-discovery-01-r4/serve.py): the real Reporting Studio
router on a throwaway SQLite database, one synthetic signed-in researcher, no Identity, no production data.

* Library catalogue: the local Library backend's public manifest (R4), with local links mapped to the public URLs.
* Public citation corpus: with ``--library-citations``, the actual Library B4 route
  (``GET /api/library/v1/citations``) of a disposable local Library backend whose ``library_citations`` were written by
  the Library's own B1-B3 producer (see ``library-env/``). Without it, the same contract is served in process from the
  local extraction file (an approximation). Corpus-derived data stays local.
* Topic communities (optional): a local D-J result, shown as a labelled local evaluation (expert review pending).
  Without ``--communities`` the view shows the RT-6 deferral, as production would.
* Demonstration projects: three coherent projects (title, question, objectives and reading list on one theme). Each
  reading list is the works most cited by the Library series on that theme, parsed by Citation Studio's own reference
  parser and imported through Citation Studio (a CSL-JSON reference file and Library records), plus one text-only note.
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
ap.add_argument('--library-citations')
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

def ident_of(kind: str, value: str, record_id: str | None = None) -> str:
    if record_id:
        return 'record:' + record_id
    return ('doi:' + value.lower()) if kind == 'doi' else ('url:' + norm(value)) if kind == 'url' else f'{kind}:{value}'


# Reference texts (titles for the reading lists) from the local extraction, by identity.
CITED_TEXT: dict[str, str] = {}
FILE_ROWS, seen = [], set()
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
    for key in {ident_of(cited['identifier_type'], cited['identifier_value'], cited['record_id']),
                ident_of(cited['identifier_type'], cited['identifier_value'])}:
        CITED_TEXT.setdefault(key, re.sub(r'\s+', ' ', e['text']).strip()[:400])
    key = ident_of(cited['identifier_type'], cited['identifier_value'], cited['record_id'])
    if (citing, key) in seen:
        continue
    seen.add((citing, key))
    FILE_ROWS.append({'citation_id': len(FILE_ROWS) + 1, 'citation_key': f'{len(FILE_ROWS) + 1:064d}',
                      'relation_type': 'cites', 'citing_record_id': citing, 'cited': {**cited, 'overlap_identity': None},
                      'resolution_status': 'resolved' if cited['record_id'] else 'unresolved',
                      'provenance': {'extraction_method': 'parser', 'source': 'local-extraction'}})
FINGERPRINT = hashlib.sha256(json.dumps([[r['citing_record_id'], r['cited']] for r in FILE_ROWS], sort_keys=True).encode()).hexdigest()


def corpus_page(params: dict) -> dict:
    if args.library_citations:  # the actual Library B4 route (disposable local Library)
        url = args.library_citations + ca.CORPUS_PATH + '?' + urllib.parse.urlencode(params)
        raw = urllib.request.urlopen(url, timeout=30).read()
        if len(raw) > 1_000_000:  # the same cap as the hardened public client
            raise ValueError('Oversized response')
        return json.loads(raw.decode().replace(args.local_site, args.public_site))
    after, limit = int(params['after']), int(params['limit'])
    page = FILE_ROWS[after:after + limit]  # citation_id == position + 1
    more = after + limit < len(FILE_ROWS)
    return {'schema': ca.CORPUS_SCHEMA, 'corpus': {'citations': len(FILE_ROWS), 'fingerprint_sha256': FINGERPRINT},
            'page': {'after': after, 'limit': limit, 'count': len(page), 'next_after': page[-1]['citation_id'] if more else None},
            'citing_records': {}, 'items': page}


def fetch(path, params=None, *, loader=None):  # the Library HTTP boundary
    if path == ca.CORPUS_PATH:
        try:
            return corpus_page(params)
        except ValueError as exc:  # same signal as the hardened client, so B5's adaptive paging applies
            from fastapi import HTTPException
            raise HTTPException(502, 'Library public API unavailable') from exc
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


# Demonstration projects: one theme each; the reading list is what the Library series on that theme cite most.
ROWS = ca.fetch_public_corpus()['rows']
DEMOS = [
    {'title': 'Resilience of coastal social-ecological systems', 'area': 'climate-land-carbon', 'type': 'investigation',
     'series': ['Resilience Thinking', 'Risk & Resilience'],
     'question': 'How do resilience concepts (adaptability, transformability, panarchy) inform disaster-risk planning '
                 'for coastal communities under climate change?',
     'objectives': ['Trace how social-ecological resilience theory is used in climate adaptation guidance',
                    'Compare ecological and engineering definitions of resilience in risk frameworks',
                    'Identify where resilience thinking connects to sustainability and futures literature'],
     'note': 'Coastal council workshop notes on adaptation pathways (unpublished; no identifier)'},
    {'title': 'Sustainable development within planetary boundaries', 'area': 'sustainable-development', 'type': 'policy-analysis',
     'series': ['Planetary Boundaries', 'Sustainable Development'],
     'question': 'How can the Sustainable Development Goals be pursued within the planetary boundaries framework, and '
                 'where do social and ecological targets conflict?',
     'objectives': ['Map the evidence base on transgressed planetary boundaries',
                    'Relate SDG progress reporting to Earth-system limits',
                    'Identify literature that bridges development and Earth-system science'],
     'note': 'Draft national SDG indicator mapping prepared by the project team (internal; no identifier)'},
    {'title': 'Accountable AI for decision support', 'area': 'governance-law-institutions', 'type': 'paper',
     'series': ['Artificial Intelligence Systems', 'Decision Science', 'Behavioral Economics'],
     'question': 'How should AI decision-support systems account for human judgement biases and decision-analytic '
                 'principles, and what risk-management practices apply?',
     'objectives': ['Connect heuristics-and-biases research to the design of AI decision support',
                    'Review decision-analysis foundations relevant to AI-assisted choices',
                    'Relate AI risk-management frameworks to decision science'],
     'note': 'Interview notes with procurement officers on AI tools (confidential; no identifier)'},
]
series_of = {p.record_id: p.series for p in CAT.publications.values()}


def reading_list(series: list[str], n: int = 14) -> tuple[list[dict], list[str]]:
    group = {rid for rid, s in series_of.items() if s in series}
    counts, cited = Counter(), {}
    for r in ROWS:
        if r['citing_record_id'] in group:
            c = {'record_id': r['cited_record_id'], 'identifier_type': r['identifier_type'],
                 'identifier_value': r['identifier_value']}
            k = ident_of(c['identifier_type'], c['identifier_value'], c['record_id'])
            counts[k] += 1
            cited[k] = c
    external, library = [], []
    for k, _ in counts.most_common():
        c = cited[k]
        if c['record_id']:
            if len(library) < 2:
                library.append(c['record_id'])
            continue
        text = CITED_TEXT.get(k) or CITED_TEXT.get(ident_of(c['identifier_type'], c['identifier_value']))
        if not text or len(external) >= n:
            continue
        f = parse_reference_text(text)['fields']
        item = {'type': f.get('type') or 'article-journal', 'title': f.get('title') or text[:200],
                'author': f.get('authors') or [], 'issued': f.get('year'), 'container-title': f.get('container') or None,
                'publisher': f.get('publisher') or None, 'volume': f.get('volume') or None, 'issue': f.get('issue') or None,
                'page': f.get('pages') or None}
        item['DOI' if c['identifier_type'] == 'doi' else 'URL'] = c['identifier_value']
        external.append({k2: v for k2, v in item.items() if v not in (None, '', [])})
    if len(library) < 2:  # otherwise the theme's Library articles with the longest reference lists
        own = Counter(r['cited_record_id'] for r in ROWS if r['cited_record_id'] in group)
        refs = Counter(r['citing_record_id'] for r in ROWS if r['citing_record_id'] in group)
        ranked = [rid for rid, _ in own.most_common()] + [rid for rid, _ in refs.most_common()]
        library += [rid for rid in dict.fromkeys(ranked) if rid not in library][:2 - len(library)]
    return external, library


from app.citation_studio import parse_reference_text  # noqa: E402

ids = []
for n, demo in enumerate(DEMOS, 1):
    pid = post('/research-projects/api/projects', {
        'creationKey': f'00000000-0000-4000-8000-00000000020{n}', 'title': demo['title'], 'area': {'slug': demo['area']},
        'researchQuestion': demo['question'], 'projectType': demo['type'],
        'description': 'Demonstration project for SC-RI-01 (local prototype). Reading list: the works most cited by the '
                       'Library series ' + ', '.join(demo['series']) + '.'})['project']['projectId']
    post(f'/research-projects/api/projects/{pid}/overview', {
        'expectedProjectRevision': revision(pid), 'researchQuestion': demo['question'], 'objectives': demo['objectives'],
        'status': 'active', 'milestones': []})
    ids.append(pid)
    external, library = reading_list(demo['series'])
    external.append({'type': 'report', 'title': demo['note']})
    raw = json.dumps(external, ensure_ascii=False).encode()
    doc = post(f'/research-projects/api/projects/{pid}/documents', {
        'filename': 'reading-list.json', 'role': 'reference', 'contentBase64': base64.b64encode(raw).decode()})
    post(f'/publication/citations/projects/{pid}/import-source',
         {'sourceArtifactId': doc['artifactId'], 'expectedProjectRevision': revision(pid)})
    for rid in dict.fromkeys(library):
        post(f'/publication/citations/projects/{pid}/import-library', {'recordId': rid, 'expectedProjectRevision': revision(pid)})

print(json.dumps({'workspace': f'{ORIGIN}{BASE}/research-projects',
                  'projects': [f'{ORIGIN}{BASE}/research-projects/{p}#intelligence' for p in ids],
                  'corpus': {'source': args.library_citations or 'local extraction file', 'citations': len(ROWS)},
                  'communities': bool(args.communities), 'data': str(work)}, indent=1), flush=True)

import uvicorn  # noqa: E402

uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning')
