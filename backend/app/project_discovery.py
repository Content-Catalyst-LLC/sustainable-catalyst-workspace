"""SC-DISCOVERY-01 R4: "Suggested for this project", research discovery from explicitly selected project context.

The researcher chooses what describes the project: Library references already in the project's Citation Studio
collection, the research question, the objectives, and topics they type. Suggestions come from the existing
SC-DISCOVERY-01 engine through its public recommendation manifest:

* the Workspace fetches the manifest from the certified Library origin. The request is identical for every caller
  (no user, project, reference or query is sent) and is cached in the process for 15 minutes;
* the ranking for selected references is the Library engine's own related list for each reference; question,
  objectives and topics are matched here, on the Workspace server, against the manifest's titles, tags, fields
  and series. Private project context never leaves the Workspace and never influences public recommendations;
* every result carries its reasons and an evidence class. The manifest holds no recorded relationships, so every
  suggestion is "classification" (same series or field) or "inferred" (shared topics, similar wording), and is
  presented as a suggestion, never as an established relationship;
* adding a suggestion uses the existing Citation Studio import, which re-verifies the record with the Library.

Nothing new is indexed, stored outside the project, or tracked. Off unless SC_WORKSPACE_PROJECT_DISCOVERY is set.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import unicodedata
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable
from urllib.request import Request as UrlRequest, build_opener
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import repository
from .citation_studio import collection
from .db import session_scope
from .wxr_private_projects import HEADERS, _locked_project, _project, _subject, _write

FLAG = 'SC_WORKSPACE_PROJECT_DISCOVERY'
CONTEXT_TYPE = 'research-discovery-context'
CONTEXT_ID = 'research-discovery-context'
CONTEXT_SCHEMA = 'sc-research-discovery-context/1.0'
RESULT_SCHEMA = 'sc-research-project-discovery/1.0'
MANIFEST_SCHEMA = 'sc-library-recommendation-manifest/1.0'
MANIFEST_PATH = '/api/library/v1/recommendations/manifest'
MANIFEST_COLUMNS = ['wordpress_post_id', 'title', 'url', 'field', 'series', 'tags', 'published']
REASON_CODES = ['shared_tags', 'same_series', 'same_field', 'similar_text']
EVIDENCE = {'shared_tags': 'inferred', 'similar_text': 'inferred', 'context_terms': 'inferred', 'topic_tag': 'inferred',

            'same_series': 'classification', 'same_field': 'classification',
            'topic_field': 'classification', 'topic_series': 'classification'}
RECORD_PREFIX = 'wordpress:1:post:'  # Library catalogue identity of a main-site publication; re-verified on import
RECORD_ID = re.compile(r'^wordpress:1:post:(\d{1,12})$')
MAX_MANIFEST_BYTES = 8_000_000
CACHE_SECONDS = 900
LIMIT = 8
MAX_SEEDS = 12
MIN_TEXT = 0.12
MIN_SHARED_TERMS = 2  # a question, objective or topic text match needs two distinctive shared terms
TEXT_WEIGHT = 0.6
# Text-only context reaches past titles and tags through the Library's own related lists (built from full public
# article text): the strongest text matches act as anchors. An anchor needs >= 3 shared terms or cosine >= ANCHOR_COS.
ANCHOR_COS = 0.30
ANCHOR_MAX = 3
ANCHOR_WEIGHT = 0.8
# Question text: generic research-question vocabulary is ignored in the question only (article vectors unchanged).
USE_QUESTION_STOP = True
# Ranking-only factor: favour the field where the context's direct text matches concentrate (reasons unchanged).
FIELD_COHERENCE = 1.0
NOTE = ('Suggestions are computed from the project context you selected. They are not established research '
        'relationships, and nothing about this project is sent to the Library.')

router = APIRouter(prefix='/research-projects')
Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]
RecordId = Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_.:-]{1,160}$')]


def enabled() -> bool:
    return os.environ.get(FLAG, '').strip().lower() in ('1', 'true', 'yes', 'on')


# Manifest: the one public input ------------------------------------------------------------------------------------

_loader: Callable[[], dict] | None = None  # tests and local development inject the manifest source
_cache: dict[str, Any] = {'at': 0.0, 'catalogue': None}
_lock = threading.Lock()


def _fetch_manifest() -> dict:
    if _loader is not None:
        return _loader()
    from .library_discovery_v3841 import _NoRedirect, _url  # same certified origin and no-redirect rule
    request = UrlRequest(_url(MANIFEST_PATH), headers={'Accept': 'application/json', 'User-Agent': 'SC-Workspace'})
    with build_opener(_NoRedirect).open(request, timeout=4) as response:
        if int(response.status) != 200:
            raise ValueError('Library manifest unavailable')
        raw = response.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('Oversized Library manifest')
    return json.loads(raw)


_STOP = set('''a about above after again against all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have having he her here
hers herself him himself his how i if in into is it its itself just me more most my myself no nor not now of off on
once only or other our ours ourselves out over own same she should so some such than that the their theirs them
themselves then there these they this those through to too under until up very was we were what when where which while
who whom why will with would you your yours yourself yourselves how what whether within across among using use used
study studies research project projects question questions objective objectives analysis analyse analyze understand
understanding explore exploring examine examining assess assessing evaluate evaluating role effect effects impact
impacts new approach approaches based towards toward between case cases'''.split())
_QUESTION_STOP = set('''able affect affects better change changes close control controls create creates current
currently develop develops different do drive drives effective effectiveness factor factors find found good help
helps how improve improves increase influence influences keep keeps key make makes matter mean means might much
need needs play plays possible practice predict predicts provide provides reliable reveal reveals shape shapes
should way ways whether why work works'''.split())
_POSSESSIVE = re.compile(r"(?<=[^\W\d_])['’ʼ]s\b", re.IGNORECASE)
_APOSTROPHE = re.compile(r"(?<=[^\W\d_])['’ʼ](?=[^\W\d_])")


def fold(text: str) -> str:
    text = _APOSTROPHE.sub('', _POSSESSIVE.sub('', text or ''))
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c)).casefold()


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith('ies'):
        return word[:-3] + 'y'
    if len(word) > 4 and word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
        return word[:-1]
    return word


def terms(text: str) -> list[str]:
    return [_singular(w) for w in re.findall(r'[^\W_]+(?:-[^\W_]+)*', fold(text)) if len(w) > 2 and w not in _STOP
            and not w.isdigit()]


@dataclass
class Publication:
    post_id: int
    record_id: str
    title: str
    url: str
    field: str
    series: str
    tags: list[str]
    published: str
    vector: dict[str, float] = field(default_factory=dict)
    folded: tuple[str, str, tuple[str, ...]] = ('', '', ())  # field, series, tags, folded once for topic matching


@dataclass
class Catalogue:
    fingerprint: str
    scoring_version: str
    publications: dict[int, Publication]
    related: dict[int, list[tuple[int, float, list[str]]]]
    idf: dict[str, float]
    postings: dict[str, list[int]]
    fields: list[str]
    series: list[str]


def parse_manifest(data: dict) -> Catalogue:
    if not isinstance(data, dict) or data.get('schema') != MANIFEST_SCHEMA or data.get('columns') != MANIFEST_COLUMNS \
            or data.get('reason_codes') != REASON_CODES or data.get('personalized') is not False:
        raise ValueError('Unknown Library manifest')
    fields, series = list(data.get('fields') or []), list(data.get('series') or [])
    pubs: dict[int, Publication] = {}
    for row in data.get('publications') or []:
        if not (isinstance(row, list) and len(row) == 7 and isinstance(row[0], int) and isinstance(row[1], str)
                and isinstance(row[2], str) and row[2].startswith(('https://', 'http://'))):
            continue
        f = fields[row[3]] if isinstance(row[3], int) and 0 <= row[3] < len(fields) else ''
        s = series[row[4]] if isinstance(row[4], int) and 0 <= row[4] < len(series) else ''
        tags = [t for t in (row[5] or []) if isinstance(t, str)][:6]
        pubs[row[0]] = Publication(row[0], RECORD_PREFIX + str(row[0]), row[1][:300], row[2], f, s, tags,
                                   str(row[6] or '')[:10], folded=(fold(f), fold(s), tuple(fold(t) for t in tags)))
    df: dict[str, int] = {}
    bags = {}
    for p in pubs.values():
        bag: dict[str, float] = {}
        for t in terms(p.title):
            bag[t] = bag.get(t, 0) + 1.0
        for tag in p.tags:
            for t in terms(tag):
                bag[t] = bag.get(t, 0) + 1.5
        bags[p.post_id] = bag
        for t in bag:
            df[t] = df.get(t, 0) + 1
    n = max(1, len(pubs))
    idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
    postings: dict[str, list[int]] = {}
    for pid, bag in bags.items():
        vec = {t: (1 + math.log(w)) * idf[t] for t, w in bag.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        pubs[pid].vector = {t: v / norm for t, v in vec.items()}
        for t in bag:
            postings.setdefault(t, []).append(pid)
    related: dict[int, list[tuple[int, float, list[str]]]] = {}
    for key, rows in (data.get('related') or {}).items():
        if not str(key).isdigit() or int(key) not in pubs:
            continue
        clean = []
        for r in rows or []:
            if isinstance(r, list) and len(r) == 3 and r[0] in pubs and isinstance(r[1], (int, float)):
                clean.append((r[0], float(r[1]), [REASON_CODES[c] for c in r[2] if isinstance(c, int)
                                                  and 0 <= c < len(REASON_CODES)]))
        related[int(key)] = clean
    return Catalogue(str(data.get('catalogue_fingerprint') or ''), str(data.get('scoring_version') or ''),
                     pubs, related, idf, postings, fields, series)


def catalogue() -> Catalogue:
    with _lock:
        if _cache['catalogue'] is not None and time.monotonic() - _cache['at'] < CACHE_SECONDS:
            return _cache['catalogue']
    data = _fetch_manifest()
    parsed = parse_manifest(data)
    with _lock:
        _cache.update(at=time.monotonic(), catalogue=parsed)
    return parsed


# Project context ---------------------------------------------------------------------------------------------------

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ContextIn(Strict):
    expectedProjectRevision: int = Field(ge=1)
    references: list[RecordId] = Field(default_factory=list, max_length=MAX_SEEDS)
    useQuestion: bool = False
    useObjectives: bool = False
    topics: list[Topic] = Field(default_factory=list, max_length=12)


def context_of(package: dict | None) -> dict | None:
    for obj in ((package or {}).get('project') or {}).get('objects') or []:
        if isinstance(obj, dict) and obj.get('type') == CONTEXT_TYPE and \
                (obj.get('context') or {}).get('schema') == CONTEXT_SCHEMA:
            return obj['context']
    return None


def _with_context(project: dict, context: dict) -> dict:
    project = deepcopy(project)
    objects = [o for o in project.get('objects') or [] if not (isinstance(o, dict) and o.get('type') == CONTEXT_TYPE)]
    project['objects'] = [*objects, {'id': CONTEXT_ID, 'type': CONTEXT_TYPE, 'context': context}]
    return project


def library_references(package: dict) -> list[dict]:
    """The project's Citation Studio items that came from the Library (newest first), with their catalogue id."""
    out = []
    for item in reversed(collection(package)['items']):
        rid = (item.get('provenance') or {}).get('libraryRecordId')
        if isinstance(rid, str) and rid:
            out.append({'recordId': rid, 'key': item.get('key'), 'title': item.get('title') or rid,
                        'url': item.get('url') or ''})
    return out


def _profile(package: dict) -> dict:
    from .research_projects import profile_of
    return profile_of(package) or {}


# Ranking -----------------------------------------------------------------------------------------------------------

def _post_id(record_id: str) -> int | None:
    m = RECORD_ID.match(record_id or '')
    return int(m.group(1)) if m else None


def _related_codes(cat: Catalogue, seed: Publication, target: int, codes: list[str]) -> list[dict]:
    """Per-code evidence for one entry of the engine's related list, re-derived from the catalogue."""
    t, out = cat.publications[target], []
    for code in codes:
        if code == 'same_series' and t.series:
            out.append({'code': code, 'evidence': EVIDENCE[code], 'series': t.series})
        elif code == 'same_field' and t.field:
            out.append({'code': code, 'evidence': EVIDENCE[code], 'field': t.field})
        elif code == 'shared_tags':
            shared = sorted(set(t.tags) & set(seed.tags))
            if shared:
                out.append({'code': code, 'evidence': EVIDENCE[code], 'tags': shared[:4]})
        elif code == 'similar_text':
            common = sorted(set(terms(t.title)) & set(terms(seed.title)))
            out.append({'code': code, 'evidence': EVIDENCE[code], 'terms': common[:4]})
    return out


def suggest(cat: Catalogue, package: dict, context: dict, limit: int = LIMIT) -> dict:
    refs = {r['recordId']: r for r in library_references(package)}
    in_project_ids = set(refs)
    in_project_urls = {(i.get('url') or '').rstrip('/') for i in collection(package)['items'] if i.get('url')}
    seeds = [(rid, _post_id(rid)) for rid in context.get('references') or [] if rid in refs]
    profile = _profile(package)
    texts = []
    if context.get('useQuestion') and profile.get('researchQuestion'):
        texts.append(('question', 'your research question', profile['researchQuestion']))
    if context.get('useObjectives') and profile.get('objectives'):
        texts.append(('objectives', 'your objectives', ' '.join(profile['objectives'])))
    topics = list(context.get('topics') or [])
    if topics:
        texts.append(('topics', 'your topics', ' '.join(topics)))

    acc: dict[int, dict] = {}

    def entry(pid: int) -> dict:
        return acc.setdefault(pid, {'score': 0.0, 'reasons': []})

    unmatched = []
    for rid, pid in seeds:
        if pid is None or pid not in cat.publications:
            unmatched.append(rid)
            continue
        seed = cat.publications[pid]
        for target, score, codes in cat.related.get(pid, []):
            e = entry(target)
            e['score'] += score
            reason = {'basis': {'kind': 'reference', 'recordId': rid, 'title': refs[rid]['title']},
                      'codes': _related_codes(cat, seed, target, codes)}
            if reason['codes']:
                e['reasons'].append(reason)

    anchors: list[tuple[float, int, str, str]] = []  # (cosine, post id, kind, label)
    text_mass: dict[str, float] = {}
    for kind, label, text in texts:
        q: dict[str, float] = {}
        for t in terms(text):
            if USE_QUESTION_STOP and kind != 'topics' and t in _QUESTION_STOP:
                continue
            if t in cat.idf:
                q[t] = q.get(t, 0) + 1.0
        if not q:
            continue
        vec = {t: (1 + math.log(w)) * cat.idf[t] for t, w in q.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        hits_by_pid: dict[int, int] = {}
        for t in vec:
            for pid in cat.postings.get(t, ()):
                hits_by_pid[pid] = hits_by_pid.get(pid, 0) + 1
        for pid in (p for p, n in hits_by_pid.items() if n >= MIN_SHARED_TERMS):
            pub = cat.publications[pid]
            shared = [t for t in vec if t in pub.vector]
            if len(shared) < MIN_SHARED_TERMS:
                continue
            cos = sum(vec[t] / norm * pub.vector[t] for t in shared)
            if cos < MIN_TEXT:
                continue
            e = entry(pid)
            e['score'] += TEXT_WEIGHT * cos
            text_mass[pub.field] = text_mass.get(pub.field, 0.0) + cos
            if len(shared) >= 3 or cos >= ANCHOR_COS:
                anchors.append((cos, pid, kind, label))
            words = sorted(shared, key=lambda t: -vec[t] * pub.vector[t])[:4]
            e['reasons'].append({'basis': {'kind': kind, 'label': label},
                                 'codes': [{'code': 'context_terms', 'evidence': 'inferred', 'terms': words}]})
    project_pids = {_post_id(r) for r in in_project_ids}
    best_anchor: dict[int, tuple[float, str, str]] = {}
    for cos, pid, kind, label in anchors:
        if pid not in best_anchor or cos > best_anchor[pid][0]:
            best_anchor[pid] = (cos, kind, label)
    top = sorted(best_anchor.items(), key=lambda x: (-x[1][0], x[0]))[:ANCHOR_MAX]
    for pid, (cos, kind, label) in top:
        anchor = cat.publications[pid]
        for target, score, codes in cat.related.get(pid, []):
            if target in project_pids:
                continue
            reason_codes = _related_codes(cat, anchor, target, codes)
            if not reason_codes:
                continue
            e = entry(target)
            e['score'] += ANCHOR_WEIGHT * cos * score
            e['reasons'].append({'basis': {'kind': kind, 'label': label, 'via': {'recordId': anchor.record_id,
                                                                                'title': anchor.title}},
                                 'codes': reason_codes})

    folded = {fold(t): t for t in topics}
    for pid, pub in (cat.publications.items() if folded else ()):
        f_field, f_series, f_tags = pub.folded
        hits = []
        if pub.field and f_field in folded:
            hits.append({'code': 'topic_field', 'evidence': 'classification', 'field': pub.field})
        if pub.series and f_series in folded:
            hits.append({'code': 'topic_series', 'evidence': 'classification', 'series': pub.series})
        tags = [t for t, ft in zip(pub.tags, f_tags) if ft in folded]
        if tags:
            hits.append({'code': 'topic_tag', 'evidence': 'inferred', 'tags': tags})
        if hits:
            e = entry(pid)
            e['score'] += 0.15 * len(hits)  # a topic named exactly as a field, series or tag counts on its own
            e['reasons'].append({'basis': {'kind': 'topics', 'label': 'your topics'}, 'codes': hits})

    total_mass = sum(text_mass.values())
    if FIELD_COHERENCE and total_mass:
        for pid, e in acc.items():
            e['score'] *= 1.0 + FIELD_COHERENCE * text_mass.get(cat.publications[pid].field, 0.0) / total_mass
    seed_ids = {pid for _, pid in seeds if pid is not None}
    pool = [(pid, e) for pid, e in acc.items() if pid not in seed_ids and e['reasons']
            and cat.publications[pid].record_id not in in_project_ids
            and cat.publications[pid].url.rstrip('/') not in in_project_urls]
    pool.sort(key=lambda x: (-x[1]['score'], x[0]))
    chosen, series_seen, urls = [], {}, set()
    while pool and len(chosen) < limit:  # diversity: each repeat of a series costs 25 %
        best = max(pool, key=lambda x: x[1]['score'] * (0.75 ** series_seen.get(cat.publications[x[0]].series, 0)))
        pool.remove(best)
        pub = cat.publications[best[0]]
        if pub.url in urls:
            continue
        urls.add(pub.url)
        series_seen[pub.series] = series_seen.get(pub.series, 0) + 1
        evidence = sorted({c['evidence'] for r in best[1]['reasons'] for c in r['codes']})
        chosen.append({'rank': len(chosen) + 1, 'recordId': pub.record_id, 'title': pub.title, 'url': pub.url,
                       'field': pub.field, 'series': pub.series, 'published': pub.published,
                       'score': round(best[1]['score'], 4), 'evidence': evidence, 'documented': False,
                       'reasons': best[1]['reasons'][:4]})
    return {'results': chosen, 'unmatchedReferences': unmatched}


def view(package: dict, project_id: str, load: Callable[[], Catalogue] = catalogue) -> dict:
    context = context_of(package)
    refs = library_references(package)
    profile = _profile(package)
    base = {'schema': RESULT_SCHEMA, 'projectId': project_id, 'note': NOTE,
            'privacy': {'projectContextSentToLibrary': False, 'publicRecommendationsChanged': False,
                        'libraryRequest': 'public manifest only, identical for every caller'},
            'available': {'references': [{k: r[k] for k in ('recordId', 'key', 'title')} for r in refs[:50]],
                          'question': bool(profile.get('researchQuestion')),
                          'objectives': len(profile.get('objectives') or [])},
            'context': context, 'results': []}
    if not context or not (context.get('references') or context.get('useQuestion') or context.get('useObjectives')
                           or context.get('topics')):
        return {**base, 'state': 'no-context'}
    try:
        cat = load()
    except Exception:
        return {**base, 'state': 'library-unavailable'}
    out = suggest(cat, package, context)
    return {**base, 'state': 'ok' if out['results'] else 'no-results', 'results': out['results'],
            'unmatchedReferences': out['unmatchedReferences'], 'catalogueFingerprint': cat.fingerprint,
            'scoringVersion': cat.scoring_version,
            'vocabulary': {'fields': cat.fields, 'series': cat.series}}


# Routes (404 while the flag is off) --------------------------------------------------------------------------------

def _require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, 'Not found.')


@router.get('/api/projects/{project_id}/discovery')
def api_discovery(project_id: str, request: Request):
    _require_enabled()
    owner = _subject(request)
    with session_scope() as db:
        row = _project(db, owner, project_id)
        package = row.package
    return JSONResponse(view(package, project_id), headers=HEADERS)


@router.post('/api/projects/{project_id}/discovery/context')
def api_context(project_id: str, body: ContextIn, request: Request):
    _require_enabled()
    owner = _subject(request)
    _write(request)
    from .research_projects import _now, _store
    with session_scope() as db:
        row = _locked_project(db, owner, project_id)
        if row.revision != body.expectedProjectRevision:
            raise HTTPException(409, 'Workspace project changed. Reload before saving.')
        own = {r['recordId'] for r in library_references(row.package)}
        unknown = [r for r in body.references if r not in own]
        if unknown:
            raise HTTPException(422, 'Only Library references already in this project can be selected.')
        context = {'schema': CONTEXT_SCHEMA, 'references': list(dict.fromkeys(body.references)),
                   'useQuestion': body.useQuestion, 'useObjectives': body.useObjectives,
                   'topics': list(dict.fromkeys(t.strip() for t in body.topics)), 'updatedAt': _now()}
        updated = _store(db, owner, project_id, row.title, _with_context(row.package['project'], context),
                         row.revision, 'research-discovery-context-' + uuid4().hex)
        return JSONResponse({'project': repository.project_metadata(updated), 'context': context}, headers=HEADERS)


# Dashboard additions (only while the flag is on; the page is byte-identical otherwise) ---------------------------

PANEL_HTML = """<div class="card" id="disc"><h3 id="disc-heading">Suggested for this project</h3>
<p class="hint">Choose what describes this project. Suggestions are computed in Workspace from the Library's public catalogue; nothing about this project is sent to the Library.</p>
<form id="disc-form"><fieldset class="disc-set"><legend>Project context</legend><div id="disc-refs"></div>
<label class="disc-check"><input type="checkbox" id="disc-q"> Research question</label>
<label class="disc-check"><input type="checkbox" id="disc-o"> Objectives</label>
<label for="disc-topics">Topics, fields or series (one per line)</label><textarea id="disc-topics" rows="3" maxlength="900" aria-describedby="disc-topics-hint"></textarea>
<p class="hint" id="disc-topics-hint">For example: wetland restoration, Natural Science, Energy Systems.</p></fieldset>
<div class="row"><button type="submit">Show suggestions</button></div></form>
<p id="disc-state" class="muted" role="status" aria-live="polite"></p><ul class="items disc-list" id="disc-results" aria-labelledby="disc-heading"></ul>
<p class="hint" id="disc-note"></p></div>"""

PANEL_CSS = """
.disc-set{border:0;padding:0;margin:0}.disc-set legend{font-weight:600;margin:8px 0 4px;padding:0}
label.disc-check{display:flex;gap:8px;align-items:flex-start;font-weight:400;margin:6px 0}label.disc-check input{width:auto;margin-top:4px}
.disc-list li{display:grid;gap:4px}.disc-list .disc-title{font-weight:600}.disc-why{margin:0;font-size:14px;color:var(--fg)}
.disc-pill{display:inline-block;font-size:12px;font-weight:600;border:1px solid var(--line);border-radius:999px;padding:1px 8px;margin-right:6px;color:var(--fg)}
.disc-meta{font-size:13px;color:var(--muted)}.disc-list .row{gap:8px}
.disc-more{font-size:14px}.disc-more summary{cursor:pointer;color:var(--fg);text-decoration:underline;width:max-content}
.disc-more summary:focus-visible,#disc-heading:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.disc-more p{margin:4px 0 0}.disc-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
"""

PANEL_JS = r"""
// SC-DISCOVERY-01 R4: Suggested for this project
const DURL=PURL+'/discovery';let DISC=null;
function discReason(r){const b=r.basis.kind==='reference'?'Related to your reference “'+r.basis.title+'”':
 r.basis.via?'Related to “'+r.basis.via.title+'”, which matches '+r.basis.label:'Matches '+r.basis.label;
 const parts=r.codes.map(c=>c.code==='same_series'?'same series: '+c.series:c.code==='same_field'?'same field: '+c.field:
  c.code==='shared_tags'?'shared topics: '+c.tags.join(', '):c.code==='similar_text'?(c.terms.length?'similar subject matter: '+c.terms.join(', '):'similar subject matter'):
  c.code==='context_terms'?'terms: '+c.terms.join(', '):c.code==='topic_field'?'in the field '+c.field:c.code==='topic_series'?'in the series '+c.series:c.code==='topic_tag'?'tagged '+c.tags.join(', '):'');
 return b+' ('+parts.filter(Boolean).join('; ')+')'}
function discRender(){const d=DISC,ctx=d.context||{};const sel=new Set(ctx.references||[]);
 $('disc-refs').replaceChildren(...(d.available.references.length?d.available.references.map(r=>h('label',{class:'disc-check'},
  h('input',{type:'checkbox',value:r.recordId,checked:sel.has(r.recordId)||null,class:'disc-ref'}),' Reference: '+r.title)):
  [h('p',{class:'hint'},'No Library references in this project yet. Add some below, or use the question, objectives and topics.')]));
 $('disc-q').checked=!!ctx.useQuestion;$('disc-q').disabled=!d.available.question;
 $('disc-o').checked=!!ctx.useObjectives;$('disc-o').disabled=!d.available.objectives;
 $('disc-topics').value=(ctx.topics||[]).join('\n');$('disc-note').textContent=d.note;
 const msg={'no-context':'Choose at least one item of project context, then show suggestions.','library-unavailable':'The Library catalogue is unavailable right now. Try again later.',
  'no-results':'No suggestions for this context. Try adding a reference or a topic.','ok':d.results.length+' suggestion'+(d.results.length===1?'':'s')+'.'}[d.state]||'';
 $('disc-state').textContent=msg;
 $('disc-results').replaceChildren(...d.results.map(r=>h('li',{},h('a',{class:'disc-title',href:r.url,rel:'noopener',target:'_blank'},r.title,h('span',{class:'disc-sr'},' (opens in a new tab)')),
  h('span',{class:'disc-meta'},[r.field,r.series].filter(Boolean).join(' · ')),
  h('p',{class:'disc-why'},h('span',{class:'disc-pill'},r.documented?'Documented relationship':'Suggested'),discReason(r.reasons[0])+'.'),
  ...(r.reasons.length>1?[h('details',{class:'disc-more'},h('summary',{},(r.reasons.length-1)+' more reason'+(r.reasons.length>2?'s':'')),
   ...r.reasons.slice(1).map(x=>h('p',{class:'disc-why'},discReason(x)+'.')))]:[]),
  h('div',{class:'row'},h('button',{type:'button',class:'secondary','aria-label':'Add “'+r.title+'” to project',onclick:ev=>busy(ev.target,async()=>{
   await api(CITE+'/projects/'+encodeURIComponent(PID)+'/import-library',{method:'POST',body:JSON.stringify({recordId:r.recordId,expectedProjectRevision:D.project.revision})});
   await reload();await discLoad();const hd=$('disc-heading');hd.setAttribute('tabindex','-1');hd.focus();
   say('Added “'+r.title+'” to this project’s library.')})},'Add to project')))))}
async function discLoad(){DISC=await api(DURL);discRender()}
$('disc-form').onsubmit=e=>{e.preventDefault();busy(e.submitter,async()=>{
 const refs=[...document.querySelectorAll('.disc-ref:checked')].map(x=>x.value);
 const topics=$('disc-topics').value.split('\n').map(s=>s.trim()).filter(s=>s.length>1).slice(0,12);
 await api(DURL+'/context',{method:'POST',body:JSON.stringify({expectedProjectRevision:D.project.revision,references:refs,
  useQuestion:$('disc-q').checked,useObjectives:$('disc-o').checked,topics})});await reload();await discLoad()})};
discLoad().catch(e=>say(e.message,true));
"""


def page(html: str, script: str, style: str) -> tuple[str, str, str]:
    """The dashboard with the panel added at the top of the Library tab; unchanged while the flag is off."""
    if not enabled():
        return html, script, style
    anchor = '<section class="panel" id="library" hidden><p id="lib-count"></p>'
    if anchor not in html:
        return html, script, style
    return html.replace(anchor, anchor + PANEL_HTML, 1), script + PANEL_JS, style + PANEL_CSS
