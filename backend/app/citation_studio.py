"""SC-CITE-01: Citation Studio as a shared publishing capability.

Recovered from the Workbench ERW v1.3.2 Citation Studio (``erw_v132_sources.harvard``, live in production and on the
Workbench recovery branch). Its Harvard output is kept byte-for-byte as the ``harvard-erw-v132`` style so existing
Wexford citations never change; ``harvard`` and ``apa`` are added for new work.

Bibliographic records are never retyped. They enter a project's citation collection only from:
  * the project's own preserved reference files (CSL-JSON, Crossref-verified JSON, RIS, or exported ERW v1.3.2
    approved-citation records), keeping the source artifact ID and SHA-256 as provenance; or
  * verified public Knowledge Library records, keeping Library's record ID, revision and content hash.
Collection items are immutable by key. Each publication revision freezes the items it cites, so its bibliography
survives later collection changes, editorial revisions and every export format.

SC-RESEARCH-SOURCES-01 (item schema 1.1, additive): books carry edition, place and ISBN; legal cases, legislation,
regulations and court filings carry a ``legal`` block; ``identifiers`` and ``access`` record what the source is and
whether its full text is open. Items without these fields keep schema 1.0, their fingerprints and their output byte
for byte. External records (Open Library, CourtListener/RECAP, GovInfo) are fetched server-side by id from the
Library and imported with their provenance; a book is cited by edition (a work-level import is marked unverified).
A ``bluebook`` style is added for legal writing; CSL-JSON and RIS exports are available.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import unicodedata
from typing import Any, Callable, Iterable
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

COLLECTION_SCHEMA = 'sc-citation-collection/1.0'
ITEM_SCHEMA = 'sc-citation-item/1.0'
ITEM_SCHEMA_V11 = 'sc-citation-item/1.1'
FROZEN_SCHEMA = 'sc-publication-bibliography/1.0'
STYLES = ('harvard', 'apa', 'harvard-erw-v132')
ALL_STYLES = STYLES + ('bluebook',)  # SC-RESEARCH-SOURCES-01: bluebook only while the external-sources flag is on


def external_sources_enabled() -> bool:
    import os
    return os.environ.get('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES', '').strip().lower() in ('1', 'true', 'yes', 'on')


def external_fetch(path: str, params: dict | None = None, *, opener: Any = None) -> dict:
    """SC-RESEARCH-SOURCES-01 A08: a Library external-sources call where missing (404), throttled (429, Retry-After
    passed on) and unavailable (503, Retry-After) stay distinct, instead of every failure becoming 502. Uses the
    certified Library origin, refuses redirects and caps the body exactly like the existing Library reader."""
    from urllib.error import HTTPError
    from urllib.request import Request as UrlRequest, build_opener
    from .library_discovery_v3841 import _MAX_RESPONSE, _NoRedirect, _url
    url = _url(path, params)
    opener = opener or build_opener(_NoRedirect)
    request = UrlRequest(url, headers={'Accept': 'application/json', 'User-Agent': 'SC-Workspace-CitationStudio'})
    try:
        with opener.open(request, timeout=5) as response:
            if int(response.status) != 200:
                raise HTTPException(502, 'Library external sources returned an unexpected status')
            if int(response.headers.get('Content-Length', '0') or 0) > _MAX_RESPONSE:
                raise HTTPException(502, 'Oversized Library response')
            raw = response.read(_MAX_RESPONSE + 1)
            if len(raw) > _MAX_RESPONSE:
                raise HTTPException(502, 'Oversized Library response')
    except HTTPException:
        raise
    except HTTPError as exc:
        retry = str((exc.headers.get('Retry-After') if exc.headers else '') or '')
        retry = retry if retry.isdigit() else '60'
        if exc.code == 404:
            raise HTTPException(404, 'External record not found in the Library') from exc
        if exc.code == 429:
            raise HTTPException(429, 'The Library asked us to wait; try again later', headers={'Retry-After': retry}) from exc
        if exc.code in (502, 503, 504):
            raise HTTPException(503, 'Library external sources are unavailable', headers={'Retry-After': retry}) from exc
        raise HTTPException(502, 'Library external sources returned an error') from exc
    except Exception as exc:
        raise HTTPException(503, 'Library external sources are unreachable', headers={'Retry-After': '60'}) from exc
    try:
        result = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(502, 'Invalid Library response') from exc
    if not isinstance(result, dict):
        raise HTTPException(502, 'Invalid Library response')
    return result


def style_schema(schema: dict) -> None:
    """A09: the OpenAPI enum lists only the styles that validation accepts now (bluebook only with its flag on)."""
    schema['enum'] = list(styles())


def styles() -> tuple[str, ...]:
    return ALL_STYLES if external_sources_enabled() else STYLES
DEFAULT_STYLE = 'harvard'
MAX_ITEMS = 500
DOI = re.compile(r'^10\.\d{4,9}/\S+$', re.I)
KEY = re.compile(r'^[A-Za-z0-9_.:-]{1,80}$')
# One marker holds one or more ``@key`` cites, each with an optional locator: [@a2020], [@a2020, p. 4; @b2021].
MARKER = re.compile(r'\[(@[A-Za-z0-9_.:-]{1,80}(?:,[^;\]\n]{1,40})?(?:;\s*@[A-Za-z0-9_.:-]{1,80}(?:,[^;\]\n]{1,40})?)*)\]')
SITE_AUTHORS = {'wordpress-main': 'Sustainable Catalyst'}  # Library sources whose organisational author is known
# A Markdown link inside a reference: ``[Title](https://…)`` is the title and its URL, never part of either.
MD_LINK = re.compile(r'\[([^\]\n]{1,500})\]\((https?://[^)\s]{1,2000})\)')
ACCESSED = re.compile(r'\(?\s*\bAccessed:?\s+([^()]{3,40}?)\s*\)?\s*\.?\s*$', re.I)
CORRECTABLE = ('type', 'authors', 'year', 'yearSuffix', 'title', 'container', 'volume', 'issue', 'pages', 'publisher', 'doi',
               'url', 'accessed', 'edition', 'place', 'isbn', 'legal')
BOOK_FIELDS = ('edition', 'place', 'isbn')  # 1.1: only stored (and fingerprinted) when present
LEGAL_TYPES = ('legal_case', 'legislation', 'regulation', 'court-filing')
LEGAL_KEYS = ('court', 'courtAbbrev', 'citation', 'docketNumber', 'entryNumber', 'jurisdiction', 'decided', 'kind', 'codeEdition',
              'version')
LEGAL_KINDS = ('case', 'filing', 'docket', 'bill', 'public-law', 'private-law', 'statute', 'usc', 'cfr', 'federal-register')
# A06: the Harvard variant these forms follow is pinned (owner to confirm the edition before any public enablement).
HARVARD_EDITION = 'Cite Them Right, 12th edn (2022): owner confirmation pending'
STYLE_EDITIONS = {'harvard': HARVARD_EDITION, 'apa': 'APA 7th edition',
                  'bluebook': 'Bluebook-style (21st edn conventions): not an official Bluebook implementation',
                  'harvard-erw-v132': 'ERW v1.3.2 (preserved)'}
ACCESS_STATES = ('metadata-only', 'full-text-public', 'full-text-borrowable', 'full-text-restricted',
                 'filing-available-free', 'filing-not-in-archive', 'unknown')
MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November',
          'December')
# Provenance a CSL-JSON row may carry in ``custom`` when its metadata was checked against the publisher's own catalog.
CATALOG_PROVENANCE = ('metadataUrl', 'metadataVerifiedAt', 'catalogUrl', 'license', 'contentSha256', 'retrievedUtc')


def _clean(value: Any, limit: int = 600) -> str:
    return ' '.join(str(value if value is not None else '').strip().split())[:limit]


# ---------------------------------------------------------------------------------------------------------------
# ERW v1.3.2 Harvard formatter, preserved exactly (input: the v1.3.2 CitationFields dict).

def harvard_erw_v132(fields: dict) -> dict:
    if not fields.get('verifiedByResearcher'):
        return {'reference': None, 'inText': None,
                'warnings': ['Researcher must review bibliographic metadata before a final reference is generated']}
    missing = [k for k in ('authors', 'year', 'title') if not fields.get(k)]
    if missing:
        return {'reference': None, 'inText': None, 'warnings': ['Missing required fields: ' + ', '.join(missing)]}
    doi = str(fields.get('doi') or '').strip().removeprefix('https://doi.org/')
    if doi and not DOI.fullmatch(doi):
        raise ValueError('Invalid DOI format')
    names = [_clean(n, 10_000) for n in fields['authors']]
    if any(not n or len(n) > 150 for n in names):
        raise ValueError('Invalid author name')
    label = names[0] if len(names) == 1 else names[0] + ' et al.' if len(names) > 2 else names[0] + ' and ' + names[1]
    authors = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0]
    ref = authors + ' (' + str(fields['year']) + ") '" + _clean(fields['title'], 10_000) + "'."
    for key, prefix, suffix in (('journal', ' ', ''), ('volume', ', ', ''), ('issue', '(', ')'), ('pages', ', pp. ', '')):
        if fields.get(key):
            ref += prefix + _clean(fields[key], 10_000) + suffix
    if fields.get('publisher') and not fields.get('journal'):
        ref += ' ' + _clean(fields['publisher'], 10_000)
    ref += '.'
    if doi:
        ref += ' https://doi.org/' + doi
    elif fields.get('url'):
        ref += ' ' + _clean(fields['url'], 10_000)
    return {'reference': ref, 'inText': '(' + label + ', ' + str(fields['year']) + ')',
            'warnings': ['Harvard styles vary by institution; confirm against UCD instructions. '
                         'Metadata is researcher-reviewed, not independently verified.']}


# ---------------------------------------------------------------------------------------------------------------
# Normalised items

def _person(value: Any) -> dict | None:
    if isinstance(value, dict):
        family, given = _clean(value.get('family'), 150), _clean(value.get('given'), 150)
        literal = _clean(value.get('literal') or value.get('name'), 300)
        if family:
            return {'family': family, 'given': given}
        return {'literal': literal} if literal else None
    text = _clean(value, 300)
    if not text:
        return None
    if ',' in text:
        family, given = [x.strip() for x in text.split(',', 1)]
        return {'family': family, 'given': given}
    return {'literal': text}


def _doi(value: Any) -> str:
    raw = _clean(value, 250)
    raw = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:)', '', raw, flags=re.I)
    if raw and not DOI.fullmatch(raw):
        raise ValueError('Invalid DOI format')
    return raw


def _url(value: Any) -> str:
    raw = _clean(value, 2000)
    return raw if raw and urlparse(raw).scheme in ('http', 'https') else ''


def _year(value: Any) -> int | None:
    if isinstance(value, dict):  # CSL / Crossref date-parts
        parts = value.get('date-parts') or [[None]]
        value = parts[0][0] if parts and parts[0] else None
    match = re.search(r'(1[5-9]\d\d|2[01]\d\d)', str(value or ''))
    return int(match.group(1)) if match else None


def _date_text(value: Any) -> str:
    """A CSL date (``date-parts`` or literal) as written in a reference: ``22 October 2026``. Missing parts stay missing."""
    if isinstance(value, dict):
        if value.get('literal'):
            return _clean(value['literal'], 40)
        parts = (value.get('date-parts') or [[]])[0] or []
        try:
            nums = [int(x) for x in parts[:3]]
        except (TypeError, ValueError):
            return ''
        if not nums or not 1500 <= nums[0] <= 2199 or any(not 1 <= n <= 12 for n in nums[1:2]):
            return ''
        return ' '.join(([str(nums[2])] if len(nums) > 2 else []) + ([MONTHS[nums[1] - 1]] if len(nums) > 1 else [])
                        + [str(nums[0])])
    return _clean(value, 40)


def item_fingerprint(item: dict) -> str:
    basis = {k: item.get(k) for k in ('type', 'authors', 'year', 'title', 'container', 'volume', 'issue', 'pages',
                                      'publisher', 'doi', 'url', 'accessed')}
    if item.get('yearSuffix'):  # only when present, so records without one keep their fingerprint
        basis['yearSuffix'] = item['yearSuffix']
    for k in (*BOOK_FIELDS, 'legal'):  # 1.1 fields, likewise only when present
        if item.get(k):
            basis[k] = item[k]
    return hashlib.sha256(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def make_item(fields: dict, provenance: dict) -> dict:
    authors = [p for p in (_person(a) for a in (fields.get('authors') or [])[:100]) if p]
    item = {'schema': ITEM_SCHEMA, 'type': _clean(fields.get('type') or 'article-journal', 40),
            'authors': authors, 'year': _year(fields.get('year')), 'title': _clean(fields.get('title'), 500),
            'container': _clean(fields.get('container'), 350), 'volume': _clean(fields.get('volume'), 50),
            'issue': _clean(fields.get('issue'), 50), 'pages': _clean(fields.get('pages'), 100),
            'publisher': _clean(fields.get('publisher'), 200), 'doi': _doi(fields.get('doi')),
            'url': _url(fields.get('url')), 'accessed': _clean(fields.get('accessed'), 40)}
    if not item['title']:
        raise ValueError('A citation needs a title')
    suffix = _clean(fields.get('yearSuffix'), 2).lower()
    if suffix:
        if not re.fullmatch(r'[a-z]', suffix):
            raise ValueError('A year suffix is one letter, a to z')
        if not item['year']:
            raise ValueError('A year suffix needs a year')
        item['yearSuffix'] = suffix
    _extend(item, fields)
    item['fingerprint'] = item_fingerprint(item)
    item['provenance'] = {k: v for k, v in provenance.items() if v not in (None, '')}
    item['key'] = base_key(item)
    return item


def isbn13(value: Any) -> str:
    """ISBN-10 or -13 as a checksum-valid ISBN-13; '' when absent; ValueError when present but invalid."""
    raw = re.sub(r'[\s-]', '', _clean(value, 40)).upper()
    if not raw:
        return ''
    if re.fullmatch(r'\d{9}[\dX]', raw):
        if sum((10 - i) * (10 if c == 'X' else int(c)) for i, c in enumerate(raw)) % 11:
            raise ValueError('Invalid ISBN')
        core = '978' + raw[:9]
    elif re.fullmatch(r'97[89]\d{10}', raw):
        core = raw[:12]
    else:
        raise ValueError('Invalid ISBN')
    full = core + str((10 - sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(core)) % 10) % 10)
    if len(raw) == 13 and full != raw:
        raise ValueError('Invalid ISBN')
    return full


def _extend(item: dict, fields: dict) -> None:
    """Schema 1.1 fields. Absent → the item stays 1.0 and byte-identical."""
    ext = {}
    edition, place = _clean(fields.get('edition'), 120), _clean(fields.get('place'), 200)
    if edition:
        ext['edition'] = edition
    if place:
        ext['place'] = place
    isbn = isbn13(fields.get('isbn'))
    if isbn:
        ext['isbn'] = isbn
    legal = fields.get('legal') if isinstance(fields.get('legal'), dict) else {}
    legal = {k: _clean(legal.get(k), 300) for k in LEGAL_KEYS if _clean(legal.get(k), 300)}
    if item['type'] in LEGAL_TYPES:
        if item['type'] in ('legal_case', 'court-filing') and not legal.get('court'):
            raise ValueError('A court document needs the court')
        if item['type'] == 'court-filing' and not legal.get('docketNumber'):
            raise ValueError('A court filing needs the docket number')
    if legal:
        ext['legal'] = legal
    identifiers = fields.get('identifiers') if isinstance(fields.get('identifiers'), dict) else {}
    identifiers = {k: _clean(v, 300) for k, v in identifiers.items() if re.fullmatch(r'[a-z][a-z0-9_]{1,40}', str(k)) and _clean(v, 300)}
    if identifiers:
        ext['identifiers'] = dict(sorted(identifiers.items())[:20])
    access = fields.get('access') if isinstance(fields.get('access'), dict) else {}
    if access.get('state') in ACCESS_STATES:  # not fingerprinted: access changes over time, the work does not
        ext['access'] = {'state': access['state'], 'url': _url(access.get('url')), 'checkedAt': _clean(access.get('checkedAt'), 40),
                         'basis': _clean(access.get('basis'), 300)}
        ext['access'] = {k: v for k, v in ext['access'].items() if v}
    if ext:
        item.update(ext)
        item['schema'] = ITEM_SCHEMA_V11


def base_key(item: dict) -> str:
    first = item['authors'][0] if item['authors'] else {}
    name = first.get('family') or first.get('literal') or 'anon'
    word = next((w for w in re.findall(r'[A-Za-z]+', item['title']) if len(w) > 3), 'work')
    name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode()  # Éireann -> Eireann, not ireann
    raw = re.sub(r'[^A-Za-z0-9]', '', name)[:30].lower() + str(item['year'] or 'nd') + word.lower()[:12]
    return raw or 'ref'


def from_crossref_verified(rows: list) -> list[dict]:
    """Research-package ``references-verified.json``: Crossref metadata with a verification timestamp."""
    out = []
    for row in rows:
        journal = row.get('journal')
        out.append(({'authors': row.get('authors') or [], 'year': row.get('published'), 'title': row.get('title'),
                     'container': journal[0] if isinstance(journal, list) and journal else journal,
                     'volume': row.get('volume'), 'issue': row.get('issue'),
                     'pages': row.get('page') or row.get('article_number'), 'doi': row.get('doi'),
                     'url': row.get('publisher_url')},
                    {'metadataAuthority': 'crossref', 'metadataUrl': row.get('metadata_url'),
                     'metadataVerifiedAt': row.get('verified_utc')}))
    return out


def _csl_provenance(row: dict) -> dict:
    custom = row.get('custom') if isinstance(row.get('custom'), dict) else {}
    checked = custom.get('metadataAuthority') == 'publisher-catalog' and _url(custom.get('metadataUrl'))
    out = {'metadataAuthority': 'publisher-catalog' if checked else 'csl-json'}
    if checked:
        out.update({k: _clean(custom.get(k), 2000) for k in CATALOG_PROVENANCE if custom.get(k)})
    if row.get('ISBN'):
        out['isbn'] = _clean(row['ISBN'], 40)
    return out


def from_csl(rows: list) -> list[dict]:
    """CSL-JSON, as exported by the Knowledge Library citation workspace or written from a publisher's catalog
    record (``custom.metadataAuthority = 'publisher-catalog'`` with the catalog URL it was checked against)."""
    return [({'type': r.get('type'), 'authors': r.get('author') or [], 'year': r.get('issued'), 'title': r.get('title'),
              'container': r.get('container-title'), 'volume': r.get('volume'), 'issue': r.get('issue'),
              'pages': r.get('page'), 'publisher': r.get('publisher'), 'doi': r.get('DOI'), 'url': r.get('URL'),
              'accessed': _date_text(r.get('accessed'))},
             _csl_provenance(r)) for r in rows]


def from_erw_v132(rows: list) -> list[dict]:
    """Exported Workbench ERW v1.3.2 approved-citation records; only researcher-reviewed ones are accepted."""
    out = []
    for r in rows:
        f = r.get('fields') or {}
        if r.get('schema') != 'sc.erw.approved-citation.v1.3.2' or not f.get('verifiedByResearcher'):
            continue
        out.append(({'authors': f.get('authors'), 'year': f.get('year'), 'title': f.get('title'),
                     'container': f.get('journal'), 'volume': f.get('volume'), 'issue': f.get('issue'),
                     'pages': f.get('pages'), 'publisher': f.get('publisher'), 'doi': f.get('doi'), 'url': f.get('url'),
                     'type': 'article-journal' if f.get('journal') else 'report'},
                    {'metadataAuthority': 'workbench-erw-v1.3.2-researcher-reviewed',
                     'erwV132Reference': (r.get('formattedCitation') or {}).get('reference'),
                     'erwV132InText': (r.get('formattedCitation') or {}).get('inText')}))
    return out


def from_ris(text: str) -> list[dict]:
    out, cur = [], None
    tags = {'TI': 'title', 'T1': 'title', 'JO': 'container', 'JF': 'container', 'T2': 'container', 'VL': 'volume',
            'IS': 'issue', 'PY': 'year', 'Y1': 'year', 'DO': 'doi', 'UR': 'url', 'PB': 'publisher'}
    for line in text.splitlines():
        m = re.match(r'^([A-Z][A-Z0-9])  - ?(.*)$', line)
        if not m:
            continue
        tag, value = m.group(1), m.group(2).strip()
        if tag == 'TY':
            cur = {'authors': [], 'type': 'article-journal' if value == 'JOUR' else 'report'}
        elif cur is None:
            continue
        elif tag == 'ER':
            out.append((cur, {'metadataAuthority': 'ris'})); cur = None
        elif tag in ('AU', 'A1'):
            cur['authors'].append(value)
        elif tag == 'SP':
            cur['pages'] = value
        elif tag == 'EP' and cur.get('pages'):
            cur['pages'] += '–' + value
        elif tag in tags and not cur.get(tags[tag]):
            cur[tags[tag]] = value
    return out


def parse_reference_file(filename: str, raw: bytes) -> list[tuple[dict, dict]]:
    name = filename.lower()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError as exc:
        raise ValueError('Reference file is not UTF-8') from exc
    if name.endswith('.ris'):
        return from_ris(text)
    if not name.endswith('.json'):
        raise ValueError('Choose a .ris or .json reference file')
    data = json.loads(text)
    rows = data if isinstance(data, list) else data.get('items') or data.get('references') or []
    if not isinstance(rows, list) or not rows:
        raise ValueError('No references found in this file')
    first = rows[0] if isinstance(rows[0], dict) else {}
    if first.get('schema') == 'sc.erw.approved-citation.v1.3.2':
        return from_erw_v132(rows)
    if 'metadata_url' in first or 'verified_utc' in first:
        return from_crossref_verified(rows)
    return from_csl(rows)


def library_item(record: dict) -> tuple[dict, dict]:
    """A verified public Library research object, cited as a web source. No author is invented."""
    identity, desc, pub, source = (record.get(k) or {} for k in ('identity', 'descriptive', 'publication', 'source'))
    author = SITE_AUTHORS.get(source.get('source_key'))
    return ({'type': 'webpage', 'authors': [{'literal': author}] if author else [], 'year': pub.get('published_at'),
             'title': desc.get('title'), 'publisher': author or '', 'url': source.get('canonical_url')},
            {'metadataAuthority': 'knowledge-library', 'libraryRecordId': identity.get('record_id'),
             'libraryRevision': str(identity.get('revision')), 'libraryContentSha256': identity.get('content_hash'),
             'authorStatus': 'organisation-from-library-source' if author else 'missing-review-required'})


SOURCE_RECORD_CONTRACT = 'sc.core.research-source-record.v1'
_RECORD_TYPES = {'bibliographic-edition': 'book', 'bibliographic-work': 'book', 'judicial-opinion': 'legal_case',
                 'court-docket': 'court-filing', 'court-filing': 'court-filing', 'legislation': 'legislation',
                 'regulation': 'regulation', 'official-document': 'report'}
_OPENABLE = ('full-text-public', 'full-text-borrowable', 'full-text-restricted', 'filing-available-free')


SERVABLE_REDISTRIBUTION = ('allowed', 'metadata-only', 'link-only')


def validated_source_record(record: Any) -> dict:
    """A04: the full Core contract (vendored verbatim, revision 1.1), not the contract label. A05: a record whose rights
    do not allow redistribution is refused. Raises ValueError."""
    from .research_source_contract import validate_record
    if not isinstance(record, dict):
        raise ValueError('Not a research source record')
    try:
        checked = validate_record(record).model_dump(mode='json', by_alias=True)
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        raise ValueError('Not a conforming research source record') from exc
    if checked['rights']['redistribution'] not in SERVABLE_REDISTRIBUTION:
        raise ValueError('The source record\'s rights do not allow it to be cited from SC (' + checked['rights']['redistribution'] + ')')
    return checked


def record_matches_request(record: dict, kind: str, ident: str) -> bool:
    """A04: the server-fetched record must be the one that was asked for."""
    ids = record.get('identifiers') or {}
    if kind == 'record':
        return record.get('record_id') == ident
    if kind == 'edition':
        return record.get('record_class') == 'bibliographic-edition' and ids.get('openlibrary_edition') == ident
    if kind == 'work':
        return record.get('record_class') == 'bibliographic-work' and ids.get('openlibrary_work') == ident
    if kind == 'isbn':
        try:
            return record.get('record_class') == 'bibliographic-edition' and bool(ids.get('isbn13')) and ids['isbn13'] == isbn13(ident)
        except ValueError:
            return False
    return False


_LEGAL_KIND_BY_CLASS = {'judicial-opinion': 'case', 'court-filing': 'filing', 'court-docket': 'docket'}


def from_source_record(record: dict, *, allow_work_level: bool = False) -> tuple[dict, dict]:
    """A Core research-source record (fetched server-side from the Library) as Citation Studio fields + provenance.
    Books are cited by edition (owner decision OL-D3): a work-level record is refused unless the owner explicitly
    accepts it, and then it is marked ``editionStatus: unverified``. Nothing is invented: missing parts stay missing."""
    record = validated_source_record(record)
    rc = record.get('record_class')
    if rc not in _RECORD_TYPES:
        raise ValueError('Unsupported research source record class')
    if rc == 'bibliographic-work' and not allow_work_level:
        raise ValueError('Choose an edition: books are cited by the edition used')
    meta, ids = record.get('metadata') or {}, record.get('identifiers') or {}
    access, prov = record.get('access') or {}, record.get('provenance') or {}
    people = [c for c in record.get('contributors') or [] if c.get('role') in ('author', 'editor', 'sponsor')]
    authors = [{'family': c['family'], 'given': c.get('given') or ''} if c.get('family') else {'literal': c.get('literal')}
               for c in people if c.get('family') or c.get('literal')]
    if rc == 'official-document' and not authors and meta.get('issuing_body'):
        authors = [{'literal': meta['issuing_body']}]
    url = access.get('url') if access.get('state') in _OPENABLE else meta.get('record_url')
    retrieved = str(prov.get('retrieved_at') or '')[:10]
    fields = {'type': _RECORD_TYPES[rc], 'authors': authors, 'title': record.get('title'),
              'year': record.get('issued') or meta.get('first_publish_year'), 'url': url,
              'accessed': _date_text({'date-parts': [[int(x) for x in retrieved.split('-')]]}) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', retrieved) else '',
              'identifiers': {k: v for k, v in ids.items()},
              'access': {'state': access.get('state'), 'url': access.get('url'), 'checkedAt': access.get('checked_at'),
                         'basis': access.get('basis')}}
    if rc == 'bibliographic-work':  # availability belongs to editions; a work record's "best edition" may be another one
        fields['access'] = {'state': 'unknown', 'url': None, 'checkedAt': access.get('checked_at'),
                            'basis': 'Work-level record: availability depends on the edition used'}
    if rc.startswith('bibliographic'):
        fields.update({'publisher': meta.get('publisher'), 'place': meta.get('place'), 'edition': meta.get('edition'),
                       'isbn': ids.get('isbn13')})
        fields['url'] = meta.get('record_url') or url  # cite the catalogue record, not a loan page
    elif rc == 'official-document':
        fields['publisher'] = meta.get('issuing_body')
    else:
        # A06: statutory/regulatory citations come from Core's confirmed ``legal_citation``; a reporter citation from
        # the provider; the court abbreviation ONLY from the provider's court citation string (never its court id).
        citation = ids.get('reporter_citation') or next(iter(meta.get('citations') or []), '') or meta.get('legal_citation') or ''
        kind = _LEGAL_KIND_BY_CLASS.get(rc) or meta.get('legal_kind') or ''
        fields['legal'] = {'court': meta.get('court'), 'courtAbbrev': meta.get('court_citation_string'), 'citation': citation,
                           'docketNumber': meta.get('docket_number'), 'entryNumber': meta.get('entry_number'),
                           'decided': record.get('issued'), 'kind': kind if kind in LEGAL_KINDS else '',
                           'codeEdition': meta.get('code_edition'), 'version': meta.get('bill_version')}
        if rc in ('court-filing', 'court-docket') and meta.get('case_name'):
            fields['container'] = meta['case_name']
    rights = record['rights']
    provenance = {'metadataAuthority': 'research-source:' + str(record.get('provider_id', '')),
                  'sourceRecordId': record.get('record_id'), 'sourceRecordContract': SOURCE_RECORD_CONTRACT,
                  'sourceRecordContractRevision': '1.1',
                  'providerEndpoint': prov.get('endpoint'), 'retrievedAt': prov.get('retrieved_at'),
                  'responseSha256': prov.get('response_sha256'), 'executor': prov.get('executor'),
                  'cacheStatus': prov.get('cache_status'),
                  # A04/A05: the evidence behind author/access metadata and the rights the source was cited under.
                  'supportingLookups': [{'purpose': x['purpose'], 'endpoint': x['endpoint'], 'retrievedAt': x['retrieved_at'],
                                         'responseSha256': x['response_sha256']} for x in prov.get('supporting_lookups') or []],
                  'rightsRedistribution': rights['redistribution'], 'rightsLicense': rights['license_label'],
                  'rightsAttribution': rights['attribution'], 'rightsTermsReference': rights['terms_reference']}
    if rc.startswith('bibliographic'):
        provenance['editionStatus'] = 'verified' if rc == 'bibliographic-edition' else 'unverified'
    if any('literal' in a for a in authors) and rc in ('bibliographic-edition', 'bibliographic-work'):
        # Open Library gives display names ("Ursula K. Le Guin"); splitting them is guesswork, so the owner corrects
        # them to family/given through the existing record-correction route before final submission.
        provenance['authorStatus'] = 'provider-display-names-review-required'
    return fields, provenance


# ---------------------------------------------------------------------------------------------------------------
# Exports (CSL-JSON, RIS)

_CSL_TYPES = {'court-filing': 'document'}
_RIS_TYPES = {'article-journal': 'JOUR', 'book': 'BOOK', 'report': 'RPRT', 'webpage': 'ELEC', 'legal_case': 'CASE',
              'legislation': 'STAT', 'regulation': 'GOVDOC', 'court-filing': 'GEN'}


def _csl_name(p: dict) -> dict:
    return {'literal': p['literal']} if 'literal' in p else {'family': p['family'], **({'given': p['given']} if p.get('given') else {})}


_CSL_KIND_TYPES = {'bill': 'bill', 'public-law': 'legislation', 'private-law': 'legislation', 'statute': 'legislation',
                   'usc': 'legislation', 'cfr': 'regulation', 'federal-register': 'regulation'}
_RIS_KIND_TYPES = {'bill': 'BILL', 'public-law': 'STAT', 'private-law': 'STAT', 'statute': 'STAT', 'usc': 'STAT',
                   'cfr': 'GOVDOC', 'federal-register': 'GOVDOC'}


def to_csl(items: list[dict]) -> list[dict]:
    out = []
    for x in items:
        legal = x.get('legal') or {}
        csl_type = _CSL_KIND_TYPES.get(legal.get('kind', '')) or _CSL_TYPES.get(x['type'], x['type'])
        row = {'id': x['key'], 'type': csl_type, 'title': x['title'],
               'author': [_csl_name(p) for p in x['authors']], 'container-title': x['container'], 'volume': x['volume'],
               'issue': x['issue'], 'page': x['pages'], 'publisher': x['publisher'], 'publisher-place': x.get('place', ''),
               'edition': x.get('edition', ''), 'ISBN': x.get('isbn', ''), 'DOI': x['doi'], 'URL': x['url'],
               'authority': legal.get('court', ''), 'number': legal.get('docketNumber', ''),
               'references': legal.get('citation', '')}
        m = re.fullmatch(r'(\d+)\s+(.+?)\s+(\d+)', legal.get('citation', '')) if x['type'] == 'legal_case' else None
        if m:
            row.update({'volume': m.group(1), 'container-title': m.group(2), 'page': m.group(3)})
        if x['year']:
            row['issued'] = {'date-parts': [[x['year']]]}
        if x.get('accessed'):
            row['accessed'] = {'literal': x['accessed']}
        if x['type'] == 'court-filing':
            row['genre'] = 'Court filing'
        if legal.get('kind') in ('usc', 'cfr') and legal.get('codeEdition'):
            row['edition'] = legal['codeEdition']
        custom = {}
        if x.get('access'):
            custom['accessState'] = x['access'].get('state', '')
        issues = review_items(x)
        if issues:  # A06: an incomplete reference stays visibly incomplete in exports too
            custom['scReviewRequired'] = issues
            row['note'] = 'Incomplete reference: ' + '; '.join(issues)
        if custom:
            row['custom'] = custom
        out.append({k: v for k, v in row.items() if v not in ('', [], None)})
    return out


def to_ris(items: list[dict]) -> str:
    lines = []
    for x in items:
        legal = x.get('legal') or {}
        lines.append(f"TY  - {_RIS_KIND_TYPES.get(legal.get('kind', '')) or _RIS_TYPES.get(x['type'], 'GEN')}")
        lines += [f"AU  - {p.get('literal') or p['family'] + (', ' + p['given'] if p.get('given') else '')}" for p in x['authors']]
        for tag, value in (('TI', x['title']), ('PY', str(x['year'] or '')), ('T2', x['container']), ('VL', x['volume']),
                           ('IS', x['issue']), ('SP', x['pages']), ('PB', x['publisher'] or legal.get('court', '')),
                           ('CY', x.get('place', '')), ('ET', x.get('edition', '')), ('SN', x.get('isbn', '')),
                           ('DO', x['doi']), ('UR', x['url']), ('M1', legal.get('docketNumber', '')),
                           ('M2', legal.get('citation', '')), ('M3', 'Court filing' if x['type'] == 'court-filing' else ''),
                           ('N1', ('Incomplete reference: ' + '; '.join(review_items(x))) if review_items(x) else ''),
                           ('ID', x['key'])):
            if value:
                lines.append(f'{tag}  - ' + ' '.join(str(value).split()))
        lines.append('ER  - ')
    return '\n'.join(lines) + ('\n' if lines else '')


# ---------------------------------------------------------------------------------------------------------------
# Styles

def _initials(given: str, sep: str) -> str:
    return sep.join(p[0] + '.' for p in re.split(r'[\s.\-]+', given) if p)


def _name(p: dict, style: str) -> str:
    if 'literal' in p:
        return p['literal']
    return p['family'] + (', ' + _initials(p['given'], ' ' if style == 'apa' else '') if p.get('given') else '')


def _surname(p: dict) -> str:
    return p.get('family') or p.get('literal') or ''


def _join(names: list[str], amp: str) -> str:
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + (',' if amp == '&' and len(names) > 2 else '') + f' {amp} ' + names[-1]


def year_label(item: dict) -> str:
    """``2024``, ``2024a`` when two works by one author share a year, or ``n.d.``."""
    return str(item['year']) + (item.get('yearSuffix') or '') if item['year'] else 'n.d.'


def in_text(item: dict, style: str = DEFAULT_STYLE, locator: str = '') -> str:
    if style == 'bluebook':
        return '(' + _bluebook(item, (locator or '').strip()).rstrip('.') + ')'
    if style == 'harvard-erw-v132':
        legacy = (item.get('provenance') or {}).get('erwV132InText')
        if legacy and not locator:
            return legacy
    names = [_surname(p) for p in item['authors']] or [item['title']]
    amp = '&' if style == 'apa' else 'and'
    label = names[0] if len(names) == 1 else f'{names[0]} {amp} {names[1]}' if len(names) == 2 else names[0] + ' et al.'
    year = year_label(item)
    locator = (locator or '').strip()
    loc = ', ' + locator if locator else ''
    return f'({label}, {year}{loc})'


def reference(item: dict, style: str = DEFAULT_STYLE) -> str:
    if style == 'harvard-erw-v132':
        legacy = (item.get('provenance') or {}).get('erwV132Reference')
        if legacy:
            return legacy
        names = [p.get('literal') or (p['family'] + (', ' + p['given'] if p.get('given') else '')) for p in item['authors']]
        return harvard_erw_v132({'authors': names, 'year': item['year'], 'title': item['title'],
                                 'journal': item['container'], 'volume': item['volume'], 'issue': item['issue'],
                                 'pages': item['pages'], 'publisher': item['publisher'], 'doi': item['doi'],
                                 'url': item['url'], 'verifiedByResearcher': True})['reference'] or ''
    return _reference_core(item, style) + review_marker(item)


def review_items(item: dict) -> list[str]:
    """A06: what still needs the owner's review before this reference is final. Computed from the item's own fields
    (so a correction that supplies the missing part clears it). Items without schema-1.1 content have none."""
    out = []
    if (item.get('provenance') or {}).get('authorStatus') == 'provider-display-names-review-required':
        out.append('author names need review')
    if item.get('type') in LEGAL_TYPES:
        out += ['missing ' + m for m in legal_missing(item)]
    return out


def review_marker(item: dict) -> str:
    issues = review_items(item)
    return f" [Incomplete reference: {'; '.join(issues)}]" if issues else ''


def legal_missing(item: dict) -> list[str]:
    legal, kind, missing = item.get('legal') or {}, (item.get('legal') or {}).get('kind', ''), []
    scotus = bool(_SCOTUS.match(legal.get('court', '')) or _SCOTUS.match(legal.get('courtAbbrev', '')))
    if item['type'] == 'legal_case':
        if not legal.get('citation') and not legal.get('docketNumber'):
            missing.append('reporter citation or docket number')
        if not legal.get('courtAbbrev') and not scotus:
            missing.append('court abbreviation')
        if not (legal.get('decided') or item.get('year')):
            missing.append('decision date')
        if not legal.get('citation') and legal.get('docketNumber') and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', legal.get('decided') or ''):
            missing.append('full decision date (unreported case)')
    elif item['type'] == 'court-filing':
        if not item.get('container'):
            missing.append('case name')
        if not legal.get('courtAbbrev'):
            missing.append('court abbreviation')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', legal.get('decided') or ''):
            missing.append('filing date')
    elif item['type'] in ('legislation', 'regulation'):
        if not legal.get('citation'):
            missing.append({'federal-register': 'Federal Register volume and page'}.get(kind, 'official citation'))
        if kind == 'public-law':
            missing.append('Statutes at Large citation')
        if kind in ('usc', 'cfr') and not legal.get('codeEdition'):
            missing.append('code edition year')
        if not item.get('year'):
            missing.append('year')
    return missing


def _reference_core(item: dict, style: str) -> str:
    if style == 'bluebook':
        return _bluebook(item)
    year = year_label(item)
    names = [_name(p, style) for p in item['authors']]
    if item['type'] in LEGAL_TYPES:
        return _harvard_legal(item, year) if style != 'apa' else _bluebook(item)
    if item.get('edition') or item.get('place'):
        return _book_11(item, year, names, style)
    if style == 'apa':
        who = _join(names[:20], '&') if names else item['title']
        out = f'{who} ({year}). '
        out += (f"{item['title']}. *{item['container']}*" if item['container'] else f"*{item['title']}*")
        if item['volume']:
            out += f", *{item['volume']}*" + (f"({item['issue']})" if item['issue'] else '')
        if item['pages']:
            out += f", {item['pages']}"
        out += '.'
        if item['publisher'] and not item['container'] and item['publisher'] not in names:
            out += f" {item['publisher']}."
    else:  # Harvard (author-date, Cite Them Right conventions)
        who = _join(names, 'and') if names else item['title']
        if item['type'] == 'webpage':
            out = f"{who} ({year}) *{item['title']}*."
        elif item['container']:
            out = f"{who} ({year}) '{item['title']}', *{item['container']}*"
            if item['volume']:
                out += f", {item['volume']}" + (f"({item['issue']})" if item['issue'] else '')
            if item['pages']:
                out += f", pp. {item['pages']}" if not item['pages'].isdigit() and not item['pages'].startswith('e') else f", {item['pages']}"
            out += '.'
        else:
            out = f"{who} ({year}) *{item['title']}*." + (f" {item['publisher']}." if item['publisher'] and item['publisher'] != who else '')
    if item['doi']:
        out += f" https://doi.org/{item['doi']}"
    elif item['url']:
        out += f" Available at: {item['url']}" if style == 'harvard' else f" {item['url']}"
        if item.get('accessed') and style == 'harvard':
            out += f" (Accessed: {item['accessed']})"
        out += '.' if style == 'harvard' else ''
    return out


def _edition_text(edition: str, style: str) -> str:
    """'2' / '2nd' → '2nd edn.' (Harvard) or '2nd ed.' (APA/Bluebook); first editions are not stated."""
    m = re.fullmatch(r'(\d+)(?:st|nd|rd|th)?(?:\s*(?:edn?\.?|edition))?', edition.strip(), re.I)
    if m:
        n = int(m.group(1))
        if n <= 1:
            return ''
        suffix = 'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')
        edition = f'{n}{suffix}'
        return edition + (' edn.' if style == 'harvard' else ' ed.')
    return edition


def _url_tail(item: dict, style: str) -> str:
    if item['doi']:
        return f" https://doi.org/{item['doi']}"
    if not item['url']:
        return ''
    if style != 'harvard':
        return f" {item['url']}"
    out = f" Available at: {item['url']}"
    if item.get('accessed'):
        out += f" (Accessed: {item['accessed']})"
    return out + '.'


def _book_11(item: dict, year: str, names: list[str], style: str) -> str:
    """Harvard (Cite Them Right) and APA books with edition and place of publication (schema 1.1)."""
    edn = _edition_text(item.get('edition') or '', style)
    if style == 'apa':
        who = _join(names[:20], '&') if names else item['title']
        out = f"{who} ({year}). *{item['title']}*" + (f" ({edn})" if edn else '') + '.'
        if item['publisher'] and item['publisher'] not in names:
            out += f" {item['publisher']}."
        return out + _url_tail(item, style)
    who = _join(names, 'and') if names else item['title']
    out = f"{who} ({year}) *{item['title']}*." + (f" {edn}" if edn else '')
    pub = ': '.join(x for x in (item.get('place') or '', item['publisher']) if x)
    if pub and item['publisher'] != who:
        out += f" {pub}."
    return out + _url_tail(item, style)


def _harvard_legal(item: dict, year: str) -> str:
    legal = item.get('legal') or {}
    cite, court = legal.get('citation', ''), legal.get('court', '')
    if item['type'] == 'court-filing':
        case = f"*{item['container']}*, " if item['container'] else ''
        out = f"{item['title']} ({year}) {case}{court}, No. {legal.get('docketNumber', '')}"
        out += (f", ECF No. {legal['entryNumber']}" if legal.get('entryNumber') else '') + '.'
    elif item['type'] == 'legal_case' and not cite and legal.get('docketNumber'):
        out = f"*{item['title']}* ({year}) No. {legal['docketNumber']}." + (f' {court}.' if court else '')
    else:
        edition = f" ({legal['codeEdition']} edn.)" if legal.get('kind') in ('usc', 'cfr') and legal.get('codeEdition') else ''
        out = f"*{item['title']}* ({year})" + (f" {cite}{edition}" if cite else '') + '.'
        if item['type'] == 'legal_case' and court and court not in cite:
            out += f' {court}.'
    return out + _url_tail(item, 'harvard')


BB_MONTHS = ('Jan.', 'Feb.', 'Mar.', 'Apr.', 'May', 'June', 'July', 'Aug.', 'Sept.', 'Oct.', 'Nov.', 'Dec.')


def _bb_date(value: str) -> str:
    """Bluebook T12 month abbreviations: ``2023-05-01`` -> ``May 1, 2023``; a partial date stays as given."""
    m = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})', value or '')
    if not m or not 1 <= int(m.group(2)) <= 12:
        return value or ''
    return f'{BB_MONTHS[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}'


def _bb_year(item: dict) -> str:
    decided = (item.get('legal') or {}).get('decided') or ''
    return decided[:4] if re.match(r'\d{4}', decided) else year_label(item)


_SCOTUS = re.compile(r'^(scotus|supreme court of the united states|u\.?s\.? supreme court)$', re.I)


def _bb_names(item: dict) -> str:
    names = [p.get('literal') or ((p.get('given') + ' ' if p.get('given') else '') + p['family']) for p in item['authors']]
    return names[0] if len(names) == 1 else (f'{names[0]} & {names[1]}' if len(names) == 2 else (names[0] + ' et al.' if names else ''))


def _bluebook(item: dict, pin: str = '') -> str:
    """Bluebook-style citation sentence (owner decision: offered alongside Harvard for legal writing)."""
    legal, year = item.get('legal') or {}, year_label(item)
    if item['type'] == 'legal_case':
        # A06: the court abbreviation is the provider's court citation string (or an owner correction), never a
        # provider court id; a reported case takes the year only, an unreported one (docket number) the full date.
        cite = legal.get('citation', '')
        scotus = _SCOTUS.match(legal.get('court', '')) or _SCOTUS.match(legal.get('courtAbbrev', ''))
        court = '' if scotus else legal.get('courtAbbrev', '')
        when = _bb_year(item) if cite else _bb_date(legal.get('decided') or '') or year
        where = f"{cite}, {pin}" if pin and cite else (cite or (f'No. {legal["docketNumber"]}' if legal.get('docketNumber') else ''))
        return f"*{item['title']}*, {where} ({(court + ' ') if court else ''}{when})."
    if item['type'] == 'court-filing':
        parts = [item['title']] + ([f"*{item['container']}*"] if item['container'] else []) + [f"No. {legal.get('docketNumber', '')}"]
        if legal.get('entryNumber'):
            parts.append(f"ECF No. {legal['entryNumber']}")
        if pin:
            parts.append(f'at {pin}')
        court = legal.get('courtAbbrev', '')
        when = _bb_date(legal.get('decided') or '') or year
        return ', '.join(parts) + f" ({(court + ' ') if court else ''}{when})."
    if item['type'] in ('legislation', 'regulation'):
        cite, kind = legal.get('citation', ''), legal.get('kind', '')
        pin_text = f', {pin}' if pin else ''
        if kind in ('usc', 'cfr') and cite:
            return f"{cite}{pin_text} ({legal.get('codeEdition') or year})."
        if kind == 'federal-register':
            return f"{item['title']}, {cite or 'Fed. Reg.'}{pin_text} ({_bb_date(legal.get('decided') or '') or year})."
        if kind == 'bill' and cite:
            return f"{item['title']}, {cite}{pin_text} ({year})."
        head = (f"{item['title']}, {cite}" if item['type'] == 'legislation' else cite or f"*{item['title']}*") if cite else f"*{item['title']}*"
        return head + pin_text + f' ({year}).'
    who = _bb_names(item)
    lead = f'{who}, ' if who else ''
    if item['container']:  # article
        first_page = (item['pages'] or '').split('-')[0].split('–')[0]
        out = f"{lead}{item['title']}, {item['volume'] + ' ' if item['volume'] else ''}*{item['container']}*"
        out += (f' {first_page}' if first_page else '') + (f', {pin}' if pin else '') + f' ({year}).'
        return out
    edn = _edition_text(item.get('edition') or '', 'bluebook')
    out = f"{lead}*{item['title']}*" + (f' {pin}' if pin else '') + f" ({(edn + ' ') if edn else ''}{year})"
    if item['type'] == 'webpage' and item['url']:
        out += f", {item['url']}" + (f" (last visited {item['accessed']})" if item.get('accessed') else '')
    return out + '.'


def sort_key(item: dict):
    first = item['authors'][0] if item['authors'] else {}
    return ((_surname(first) or item['title']).casefold(), item['year'] or 0, item.get('yearSuffix') or '',
            item['title'].casefold())


# ---------------------------------------------------------------------------------------------------------------
# Collections, markers and frozen bibliographies

def collection(package: dict) -> dict:
    for obj in package.get('project', {}).get('objects', []):
        if isinstance(obj, dict) and obj.get('type') == 'citation-collection' and \
                (obj.get('collection') or {}).get('schema') == COLLECTION_SCHEMA:
            return obj['collection']
    return {'schema': COLLECTION_SCHEMA, 'items': []}


def add_items(current: dict, entries: list[tuple[dict, dict]], common: dict) -> tuple[dict, dict]:
    """Append items; identical records are reused, so re-importing never duplicates. Keys are never reassigned."""
    result = deepcopy(current)
    items = result['items']
    by_fp = {x['fingerprint']: x for x in items}
    by_doi = {x['doi'].lower(): x for x in items if x.get('doi')}
    by_ident = {k: x for x in items for k in identity_keys(x)}
    keys = {x['key'] for x in items}
    added, reused, rejected = [], [], []
    for fields, provenance in entries:
        try:
            item = make_item(fields, {**common, **provenance})
        except ValueError as exc:
            rejected.append({'title': _clean(fields.get('title'), 120), 'reason': str(exc)})
            continue
        twin = by_fp.get(item['fingerprint']) or (by_doi.get(item['doi'].lower()) if item['doi'] else None) \
            or next((by_ident[k] for k in identity_keys(item) if k in by_ident), None)
        if twin:
            reused.append(twin['key'])
            continue
        if len(items) >= MAX_ITEMS:
            raise HTTPException(413, 'Citation collection is full.')
        base, n = item['key'], 0
        while item['key'] in keys:
            n += 1
            item['key'] = base + chr(ord('a') + n - 1) if n <= 26 else f'{base}-{n}'
        keys.add(item['key']); by_fp[item['fingerprint']] = item
        if item['doi']:
            by_doi[item['doi'].lower()] = item
        by_ident.update({k: item for k in identity_keys(item)})
        item['addedId'] = uuid4().hex
        items.append(item); added.append(item['key'])
    return result, {'added': added, 'reused': reused, 'rejected': rejected}


def identity_keys(item: dict) -> list[str]:
    """Same edition (ISBN or Open Library edition), same court record, same official package/section, or the same
    legal citation = the same source. The most specific identifier only: two filings in one docket stay distinct."""
    out = ['isbn:' + item['isbn']] if item.get('isbn') else []
    ids = item.get('identifiers') or {}
    order = {'legal_case': ('courtlistener_cluster', 'govinfo_granule', 'govinfo_package'),
             'court-filing': ('courtlistener_recap_document', 'courtlistener_docket'),
             'book': ('openlibrary_edition',)}.get(item.get('type'), ('govinfo_granule', 'govinfo_package'))
    first = next((k for k in order if ids.get(k)), None)
    if first:
        out.append(f'{first}:{ids[first].lower()}')
    cite = (item.get('legal') or {}).get('citation')
    if cite and item.get('type') in ('legal_case', 'legislation', 'regulation'):
        out.append(f"{item['type']}:{' '.join(cite.lower().split())}")
    return out


class DuplicateRecord(ValueError):
    pass


def correct_item(current: dict, key: str, fields: dict, reason: str, at: str) -> tuple[dict, dict]:
    """Correct one record in place. Its key (and so every ``[@key]`` cite), provenance and import id are kept; the
    previous fields are kept in ``corrections``. Saved revisions are unaffected: each froze its own bibliography."""
    result = deepcopy(current)
    items = result['items']
    item = next((x for x in items if x.get('key') == key), None)
    if item is None:
        raise LookupError(key)
    unknown = sorted(set(fields) - set(CORRECTABLE))
    if unknown:
        raise ValueError('Not a correctable field: ' + ', '.join(unknown))
    fixed = make_item({**{k: item.get(k) for k in CORRECTABLE}, **fields}, item.get('provenance') or {})
    if fixed['fingerprint'] == item['fingerprint']:
        raise ValueError('The correction changes nothing')
    twin = next((x for x in items if x is not item and (x['fingerprint'] == fixed['fingerprint'] or (
        fixed['doi'] and (x.get('doi') or '').lower() == fixed['doi'].lower()))), None)
    if twin:
        raise DuplicateRecord('The corrected record would duplicate ' + twin['key'])
    previous = {k: item[k] for k in (*CORRECTABLE, 'fingerprint') if k in item}
    prov = item.get('provenance') or {}
    if 'authors' in fields and prov.get('authorStatus') == 'provider-display-names-review-required' \
            and fixed['authors'] and all(p.get('family') for p in fixed['authors']):
        # A06: the owner supplied structured names, so the provider-display-name review marker is cleared.
        previous['authorStatus'] = prov['authorStatus']
        item['provenance'] = {**prov, 'authorStatus': 'owner-corrected'}
    for k in CORRECTABLE:
        item.pop(k, None)
    item.update({k: fixed[k] for k in (*CORRECTABLE, 'fingerprint') if k in fixed})
    item['corrections'] = [*item.get('corrections', []), {'at': at, 'reason': reason, 'previous': previous}]
    return result, {'key': key, 'fingerprint': item['fingerprint'], 'corrections': len(item['corrections'])}


def cited_keys(markdown: str) -> list[str]:
    keys = []
    for m in MARKER.finditer(markdown):
        for part in m.group(1).split(';'):
            key = part.strip().lstrip('@').split(',')[0].strip()
            if key not in keys:
                keys.append(key)
    return keys


def freeze(markdown: str, current: dict, style: str) -> dict | None:
    """The per-publication bibliography stored with a revision; None when the text cites nothing."""
    keys = cited_keys(markdown)
    if not keys:
        return None
    if style not in styles():
        raise HTTPException(422, 'Unknown citation style.')
    found = {x['key']: x for x in current.get('items', [])}
    items = [deepcopy(found[k]) for k in keys if k in found]
    return {'schema': FROZEN_SCHEMA, 'style': style, 'items': items,
            'unresolved': [k for k in keys if k not in found]}


def render_marker(m: re.Match, found: dict, style: str) -> str | None:
    """The in-text citation for one ``[@key, locator; @key2]`` marker; None if any key is not in ``found``."""
    parts = []
    for part in m.group(1).split(';'):
        key, _, loc = part.strip().lstrip('@').partition(',')
        item = found.get(key.strip())
        if item is None:
            return None
        parts.append(in_text(item, style, loc))
    return parts[0] if len(parts) == 1 else '(' + '; '.join(p[1:-1] for p in parts) + ')'


def resolve(markdown: str, frozen: dict | None, references: bool = True) -> str:
    """Replace markers with in-text citations and append the reference list (unless ``references`` is False, when the
    list travels separately). Text without citations is unchanged."""
    if not frozen or not frozen.get('items'):
        return markdown
    style, found = frozen['style'], {x['key']: x for x in frozen['items']}
    body = MARKER.sub(lambda m: render_marker(m, found, style) or m.group(0), markdown)  # unresolved stay visible
    if not references:
        return body
    refs = sorted(frozen['items'], key=sort_key)
    # SC-EDITOR-DOCX-01: a manuscript that already has a reference list keeps ONE References section. Cited records
    # whose exact manuscript entry is already there are not repeated; any others join that section in place.
    section = re.search(r'^(#{1,6})\s+(?:list of )?(?:references?|reference list|bibliography|works cited|'
                        r'literature cited|sources cited)\s*:?\s*$', body, re.I | re.M)
    if section:
        level = len(section.group(1))
        after = re.compile(r'^#{1,%d}\s' % level, re.M).search(body, section.end())
        end = after.start() if after else len(body)
        existing = ' '.join(_UNESCAPE.sub(r'\1', body[section.end():end]).split())
        extra = [reference(x, style) for x in refs
                 if ' '.join((x.get('provenance') or {}).get('manuscriptReference', '').split()) not in existing
                 or not (x.get('provenance') or {}).get('manuscriptReference')]
        if not extra:
            return body
        insert = '\n\n'.join(extra)
        return body[:end].rstrip() + '\n\n' + insert + '\n' + (('\n' + body[end:]) if after else '')
    return body.rstrip() + '\n\n## References\n\n' + '\n\n'.join(reference(x, style) for x in refs) + '\n'


def _library(item: dict) -> dict | None:
    prov = item.get('provenance') or {}
    if prov.get('metadataAuthority') != 'knowledge-library' or not prov.get('libraryRecordId'):
        return None
    return {'recordId': prov['libraryRecordId'], 'revision': prov.get('libraryRevision') or '',
            'contentSha256': prov.get('libraryContentSha256') or ''}


def bibliography_record(frozen: dict | None, texts: Iterable[str] = ()) -> dict | None:
    """A frozen bibliography as formatted text (sc-publication-bibliography/1.0), for editors that do not format
    citations themselves (Research editorial and the Research Console). ``markers`` maps every citation marker in
    ``texts`` to the in-text string rendered here, so those editors keep markers editable and substitute exactly
    what Workspace rendered. Library provenance travels with each item; private source ids stay in Workspace."""
    if not frozen or not frozen.get('items'):
        return None
    style, found = frozen['style'], {x['key']: x for x in frozen['items']}
    markers = {}
    for text in texts:
        for m in MARKER.finditer(text):
            rendered = render_marker(m, found, style)
            if rendered:
                markers[m.group(0)] = rendered
    items = []
    for x in sorted(frozen['items'], key=sort_key):
        item = {'key': x['key'], 'reference': reference(x, style), 'inText': in_text(x, style), 'doi': x.get('doi') or ''}
        if _library(x):
            item['library'] = _library(x)
        items.append(item)
    return {'schema': FROZEN_SCHEMA, 'style': style, 'unresolved': list(frozen.get('unresolved') or []),
            'items': items, 'markers': markers}


def snapshot(sections: list[dict], current: dict, style: str) -> dict | None:
    """The bibliography snapshot an editor stores with one publication revision: the cited works of these sections,
    frozen from the project's collection, with every marker rendered."""
    texts = [str(s.get('body') or '') for s in sections]
    return bibliography_record(freeze('\n\n'.join(texts), current, style), texts)


# ---------------------------------------------------------------------------------------------------------------
# SC-EDITOR-DOCX-01: references already typed in a manuscript -> reviewed collection records

REF_HEADING = re.compile(r'^(?:list of )?(?:references?|reference list|bibliography|works cited|literature cited|'
                         r'sources cited)$', re.I)
_UNESCAPE = re.compile(r'\\([\\`*_{}\[\]()#+\-.!|$<>~])')
ORG_WORDS = re.compile(r'\b(?:group|service|department|agency|organi[sz]ation|institute|council|commission|bank|fund|'
                       r'office|ministry|nations|unesco|unhcr|unfccc|unep|ocha|imf|acaps|watch|programme|program|'
                       r'centre|center|university|association|foundation|treasury|transparency|registry)\b', re.I)


def manuscript_references(markdown: str) -> list[str]:
    """Entries (one paragraph each) under a References/Bibliography heading, without Markdown escapes."""
    out, level = [], None
    for raw in re.split(r'\n\s*\n', markdown.replace('\r\n', '\n')):
        block = raw.strip()
        heading = re.match(r'^(#{1,6})\s+(.+)$', block)
        if heading and '\n' not in block:
            text = _UNESCAPE.sub(r'\1', heading.group(2)).strip().rstrip(':')
            if REF_HEADING.match(text):
                level = len(heading.group(1))
            elif level is not None and len(heading.group(1)) <= level:
                level = None
            continue
        if level is not None and block and not block.startswith(('|', '![', '```', '$$')):
            text = _UNESCAPE.sub(r'\1', re.sub(r'\*{1,3}([^*]+)\*{1,3}', r'\1', ' '.join(block.split())))
            out.append(re.sub(r'^(?:[-*+]|\d{1,3}[.)])\s+', '', text))
    return out[:MAX_ITEMS]


def _people(text: str) -> tuple[list, list[str]]:
    """Author list from an author-date reference; organisations stay literal. Returns (authors, issues)."""
    text = text.strip().rstrip(',').strip()
    if not text:
        return [], ['no author']
    person = re.compile(r"\s*(?:&\s*|and\s+)?([^,&]+?),\s*((?:[A-Z][a-z]?\.\s*-?\s*)+)\s*(?:,|&|\band\b|$)\s*")
    people, pos = [], 0
    while pos < len(text):
        match = person.match(text, pos)
        if not match or match.end() == pos:
            break
        people.append({'family': match.group(1).strip(), 'given': match.group(2).strip()})
        pos = match.end()
    if people and pos >= len(text.rstrip('.')):
        return people, []
    if ORG_WORDS.search(text) or not re.search(r',|\band\b|&', text):
        return [{'literal': text.rstrip('.')}], []
    return [{'literal': text.rstrip('.')}], ['author names could not be separated']


def parse_reference_text(text: str) -> dict:
    """Best-effort author-date parse (Harvard/APA). Never authoritative: the result is reviewed before import."""
    issues = []
    link = MD_LINK.search(text)
    if link:
        text = text[:link.start()] + link.group(1) + text[link.end():]
    accessed_match = ACCESSED.search(text)
    accessed = accessed_match.group(1).strip(' .') if accessed_match else ''
    if accessed_match:
        text = text[:accessed_match.start()].rstrip()
    url_match = re.search(r'(https?://\S+?)[.,;)]?$', text) or re.search(r'https?://\S+', text)
    url = (url_match.group(1) if url_match and url_match.lastindex else url_match.group(0) if url_match else '')
    url = link.group(2) if link else url.rstrip('.,;')
    doi_match = re.search(r'(?:doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s,;]+)', text, re.I) or \
        re.search(r'\b(10\.\d{4,9}/[^\s,;]+)', text)
    doi = doi_match.group(1).rstrip('.') if doi_match else ''
    body = text
    for marker in ('→', 'Available at:', 'Available from:', 'Retrieved from'):
        body = body.split(marker)[0]
    if url:
        body = body.replace(url, '')
    body = re.sub(r'https?://\S+', '', body).strip()
    year_match = re.search(r'\((\d{4})([a-z])?(?:,[^)]*)?\)|\((n\.d\.)\)', body)
    year = int(year_match.group(1)) if year_match and year_match.group(1) else None
    suffix = (year_match.group(2) or '') if year_match else ''
    if not year_match:
        issues.append('no year in parentheses')
        authors_text, rest = '', body
    else:
        authors_text, rest = body[:year_match.start()], body[year_match.end():]
    authors, person_issues = _people(authors_text)
    issues += person_issues
    rest = rest.lstrip(' .,:')
    quoted = re.match(r"^['‘\"“](.+?)['’\"”](?=[\s,.(]|$)", rest)
    if quoted:
        title, rest = quoted.group(1), rest[quoted.end():]
    else:
        stop = re.search(r'\.\s', rest)
        title, rest = (rest[:stop.start()], rest[stop.end():]) if stop else (rest, '')
        if ', ' in title:
            issues.append('unquoted title; title and publisher boundary uncertain')
    title = title.strip(' .,')
    rest = re.sub(r'^\s*\([^)]*\)', '', rest).strip(' .,')  # "(report)"-style qualifiers
    container = rest.split(',')[0].strip(' .') if rest else ''
    volume = re.search(r'\b(\d{1,4})\s*\((\d{1,4})\)', rest)
    pages = re.search(r'\bpp?\.\s*([\dA-Za-z]+\s*[–-]\s*[\dA-Za-z]+|\d+)', rest)
    if container and volume and container.startswith(volume.group(0)):
        container = ''
    if not title:
        issues.append('no title')
    if not authors:
        issues.append('no author')
    # "Place: Publisher" after the title is a book (Harvard), whether or not a web address follows.
    book = bool(container and re.fullmatch(r"[A-Z][^:,.]{1,60}:\s*[^:]{2,120}", container))
    kind = 'article-journal' if volume or doi else 'book' if book else 'webpage' if url and not container else 'report'
    fields = {'type': kind, 'authors': authors, 'year': year, 'yearSuffix': suffix, 'title': title,
              'container': container, 'volume': volume.group(1) if volume else '',
              'issue': volume.group(2) if volume else '', 'pages': pages.group(1).replace(' ', '') if pages else '',
              'doi': doi, 'url': '' if doi else url, 'accessed': accessed}
    if fields['type'] in ('report', 'book') and container and not volume:
        fields['publisher'], fields['container'] = container, ''
    return {'fields': fields, 'issues': issues}


def _norm_title(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', unicodedata.normalize('NFKD', value or '').lower()).strip()


def review_manuscript_references(markdown: str, current: dict, library_search: Callable | None = None) -> dict:
    """A read-only review of each manuscript reference: parsed fields, problems, duplicates, metadata checks."""
    items = current.get('items', [])
    by_doi = {x['doi'].lower(): x for x in items if x.get('doi')}
    by_title: dict[str, list] = {}
    for x in items:
        by_title.setdefault(_norm_title(x['title']), []).append(x)
    cut = re.search(r'^#{1,6}\s+(?:list of )?(?:references?|reference list|bibliography|works cited)\s*:?\s*$',
                    markdown, re.I | re.M)
    body = markdown[:cut.start()] if cut else markdown
    entries, seen = [], {}
    for text in manuscript_references(markdown):
        proposal_id = hashlib.sha256(text.encode()).hexdigest()[:16]
        parsed = parse_reference_text(text)
        fields, issues = parsed['fields'], list(parsed['issues'])
        status, existing = 'new', None
        try:
            item = make_item(fields, {})
        except ValueError as exc:
            item, status = None, 'invalid'
            issues.append(str(exc))
        if item:
            twin = (by_doi.get(item['doi'].lower()) if item['doi'] else None) or next(
                (x for x in by_title.get(_norm_title(item['title']), []) if x.get('year') == item['year']), None)
            if twin:
                status, existing = 'duplicate', twin['key']
            elif _norm_title(item['title']) in seen:
                status, existing = 'duplicate-in-manuscript', seen[_norm_title(item['title'])]
            else:
                seen[_norm_title(item['title'])] = proposal_id
        if status == 'new' and issues:
            status = 'ambiguous'
        verification = {'doi': 'present-unresolved' if fields['doi'] else 'none',
                        'url': 'present' if fields['url'] else 'none', 'library': 'not-checked'}
        if library_search and item and status in ('new', 'ambiguous'):
            try:
                hits = (library_search(item['title'][:120]) or {}).get('items', [])
            except HTTPException:
                hits = None
            if hits is None:
                verification['library'] = 'unavailable'
            else:
                exact = [h for h in hits if _norm_title(h.get('title', '')) == _norm_title(item['title'])]
                verification['library'] = 'match' if len(exact) == 1 else 'multiple' if exact else 'no-match'
                if exact:
                    verification['libraryRecordId'] = exact[0].get('libraryObjectId')
                if len(exact) > 1 and status == 'new':
                    status = 'ambiguous'; issues.append('several Library records share this title')
        cited = 0
        if item:
            first = item['authors'][0] if item['authors'] else {}
            name = first.get('family') or first.get('literal') or ''
            if name:
                cited = len(re.findall(re.escape(name.split()[0]) + r'[^()]{0,60}?' + re.escape(year_label(item))
                                       + r'(?![a-z0-9])', body))
        entries.append({'proposalId': proposal_id, 'text': text, 'fields': fields, 'status': status,
                        'existingKey': existing, 'issues': issues, 'verification': verification,
                        'proposedKey': item['key'] if item else None, 'inTextMentions': cited,
                        'formatted': {s: reference(item, s) for s in styles()} if item else None})
    summary = {s: sum(1 for e in entries if e['status'] == s) for s in
               ('new', 'ambiguous', 'duplicate', 'duplicate-in-manuscript', 'invalid')}
    return {'schema': 'sc-manuscript-reference-review/1.0', 'manuscriptSha256': hashlib.sha256(markdown.encode()).hexdigest(),
            'entries': entries, 'summary': summary}


# ---------------------------------------------------------------------------------------------------------------
# Routes (mounted under the Reporting Studio publication router)

class ImportSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sourceArtifactId: str = Field(min_length=1, max_length=160)
    expectedProjectRevision: int = Field(ge=1)


class ImportLibrary(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recordId: str = Field(min_length=1, max_length=240)
    expectedProjectRevision: int = Field(ge=1)


class ImportExternal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: str = Field(pattern=r'^(edition|isbn|work|record)$')
    id: str = Field(min_length=3, max_length=80)
    allowWorkLevel: bool = False
    expectedProjectRevision: int = Field(ge=1)


class SnapshotSection(BaseModel):
    model_config = ConfigDict(extra='ignore')
    heading: str = Field(default='', max_length=300)
    body: str = Field(default='', max_length=200_000)


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sections: list[SnapshotSection] = Field(min_length=1, max_length=40)
    style: str = DEFAULT_STYLE


class ManuscriptReview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    markdown: str = Field(min_length=1, max_length=400_000)
    checkLibrary: bool = True


class ManuscriptImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    markdown: str = Field(min_length=1, max_length=400_000)
    manuscriptSha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    accept: list[str] = Field(min_length=1, max_length=MAX_ITEMS)
    sourceArtifactId: str | None = Field(default=None, max_length=160)
    expectedProjectRevision: int = Field(ge=1)


class CorrectItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fields: dict = Field(min_length=1, max_length=len(CORRECTABLE))
    reason: str = Field(min_length=10, max_length=500)
    expectedProjectRevision: int = Field(ge=1)


class FormatRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    keys: list[str] = Field(default_factory=list, max_length=MAX_ITEMS)
    style: str = DEFAULT_STYLE


def build_router(deps: dict[str, Callable]) -> APIRouter:
    """``deps``: subject, write, project, locked_project, original_asset, store, headers, library_record, library_search."""
    router = APIRouter(prefix='/citations', tags=['Citation Studio'])
    H = deps['headers']

    def view(row, current):
        return {'schema': COLLECTION_SCHEMA, 'projectRevision': row.revision, 'styles': list(styles()),
                'defaultStyle': DEFAULT_STYLE, 'styleEditions': {s: STYLE_EDITIONS[s] for s in styles()},
                'items': [{**x, 'formatted': {s: {'reference': reference(x, s), 'inText': in_text(x, s)} for s in styles()},
                           **({'reviewRequired': review_items(x)} if review_items(x) else {})}
                          for x in current.get('items', [])]}

    def save(db, owner, row, current, operation):
        project = deepcopy(row.package['project'])
        objects = [o for o in project.get('objects', []) if not (isinstance(o, dict) and o.get('type') == 'citation-collection')]
        objects.append({'id': 'citation-collection', 'type': 'citation-collection', 'collection': current})
        project['objects'] = objects
        return deps['store'](db, owner, row, project, operation)

    @router.get('/projects/{project_id}')
    def get_collection(project_id: str, request: Request):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            return JSONResponse(view(row, collection(row.package)), headers=H)

    def _import(project_id, request, expected, load):
        owner = deps['subject'](request); deps['write'](request)
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != expected:
                raise HTTPException(409, 'Workspace project changed. Reload before importing.')
            entries, common = load(db, owner)
            current, report = add_items(collection(row.package), entries, common)
            if report['added']:
                row = save(db, owner, row, current, 'citation-import-' + uuid4().hex)
            return JSONResponse({**view(row, current), 'import': report}, status_code=201 if report['added'] else 200, headers=H)

    @router.post('/projects/{project_id}/import-source')
    def import_source(project_id: str, body: ImportSource, request: Request):
        def load(db, owner):
            meta, raw = deps['original_asset'](db, owner, project_id, body.sourceArtifactId)
            try:
                entries = parse_reference_file(meta['filename'], raw)
            except (ValueError, json.JSONDecodeError) as exc:
                raise HTTPException(422, str(exc)) from exc
            return entries, {'sourceArtifactId': meta['artifactId'], 'sourceFilename': meta['filename'],
                             'sourceSha256': meta['sha256']}
        return _import(project_id, request, body.expectedProjectRevision, load)

    @router.post('/projects/{project_id}/import-library')
    def import_library(project_id: str, body: ImportLibrary, request: Request):
        def load(db, owner):
            fields, provenance = library_item(deps['library_record'](body.recordId))
            return [(fields, provenance)], {}
        return _import(project_id, request, body.expectedProjectRevision, load)

    @router.post('/projects/{project_id}/manuscript-references/review')
    def manuscript_review(project_id: str, body: ManuscriptReview, request: Request):
        """Read-only: nothing is stored until the owner accepts specific entries."""
        owner = deps['subject'](request)
        with deps['session']() as db:
            current = collection(deps['project'](db, owner, project_id).package)
        search = deps['library_search'] if body.checkLibrary else None
        return JSONResponse(review_manuscript_references(body.markdown, current, search), headers=H)

    @router.post('/projects/{project_id}/manuscript-references/import')
    def manuscript_import(project_id: str, body: ManuscriptImport, request: Request):
        """Import only the reviewed entries the owner accepted. Duplicates are never added; each record keeps the
        exact manuscript text it came from."""
        if hashlib.sha256(body.markdown.encode()).hexdigest() != body.manuscriptSha256:
            raise HTTPException(409, 'The manuscript changed since review. Review the references again.')
        def load(db, owner):
            row = deps['project'](db, owner, project_id)
            if body.sourceArtifactId:
                deps['original_asset'](db, owner, project_id, body.sourceArtifactId)
            review = review_manuscript_references(body.markdown, collection(row.package))
            by_id = {e['proposalId']: e for e in review['entries']}
            unknown = [x for x in body.accept if x not in by_id]
            if unknown:
                raise HTTPException(422, 'Unknown reviewed reference: ' + unknown[0])
            chosen = [by_id[x] for x in dict.fromkeys(body.accept)
                      if by_id[x]['status'] in ('new', 'ambiguous')]
            from datetime import datetime, timezone
            when = datetime.now(timezone.utc).isoformat()
            return [(e['fields'], {'manuscriptReference': e['text'][:2000], 'reviewStatus': e['status'],
                                   'reviewIssues': '; '.join(e['issues'])[:300], 'reviewedAt': when})
                    for e in chosen], {'metadataAuthority': 'manuscript-reference-owner-reviewed',
                                       'manuscriptSha256': body.manuscriptSha256,
                                       'sourceArtifactId': body.sourceArtifactId or ''}
        return _import(project_id, request, body.expectedProjectRevision, load)

    def _external_on():
        if not external_sources_enabled() or 'external_record' not in deps:
            raise HTTPException(404, 'Not found')

    @router.get('/external/search')
    def external_search(q: str, request: Request, field: str = 'any', classes: str = ''):
        """Books (Open Library, live through the Library's rate-limited cache) and persisted legal/official records."""
        _external_on(); deps['subject'](request)
        if not 2 <= len(q.strip()) <= 300 or field not in ('any', 'title', 'author', 'subject', 'isbn'):
            raise HTTPException(422, 'Search needs 2 to 300 characters and a known field.')
        return JSONResponse(deps['external_search'](q.strip(), field, classes[:300]), headers=H)

    @router.get('/external/books/works/{olid}/editions')
    def external_editions(olid: str, request: Request):
        _external_on(); deps['subject'](request)
        if not re.fullmatch(r'OL\d{1,10}W', olid):
            raise HTTPException(404, 'Not found')
        return JSONResponse(deps['external_editions'](olid), headers=H)

    @router.post('/projects/{project_id}/import-external')
    def import_external(project_id: str, body: ImportExternal, request: Request):
        """The record is fetched here, by id, from the Library; a client never supplies bibliographic data or provenance."""
        _external_on()
        def load(db, owner):
            record = deps['external_record'](body.kind, body.id)
            try:
                fields, provenance = from_source_record(record, allow_work_level=body.allowWorkLevel)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if not record_matches_request(validated_source_record(record), body.kind, body.id):
                raise HTTPException(422, 'The Library returned a different record than the one requested')
            return [(fields, provenance)], {}
        return _import(project_id, request, body.expectedProjectRevision, load)

    @router.get('/projects/{project_id}/export')
    def export(project_id: str, request: Request, format: str = 'csl-json'):
        _external_on()
        owner = deps['subject'](request)
        if format not in ('csl-json', 'ris'):
            raise HTTPException(422, 'Export format is csl-json or ris.')
        with deps['session']() as db:
            items = sorted(collection(deps['project'](db, owner, project_id).package).get('items', []), key=sort_key)
        if format == 'ris':
            return Response(to_ris(items), media_type='application/x-research-info-systems',
                            headers={**H, 'Content-Disposition': f'attachment; filename="references-{project_id[:40]}.ris"'})
        return Response(json.dumps(to_csl(items), ensure_ascii=False, indent=2), media_type='application/vnd.citationstyles.csl+json',
                        headers={**H, 'Content-Disposition': f'attachment; filename="references-{project_id[:40]}.json"'})

    @router.get('/library/search')
    def library_search(q: str, request: Request):
        deps['subject'](request)
        return JSONResponse(deps['library_search'](q), headers=H)

    @router.post('/projects/{project_id}/items/{key}/correct')
    def correct_record(project_id: str, key: str, body: CorrectItem, request: Request):
        """The owner corrects one record's metadata; the record keeps its key and the previous fields are kept."""
        from datetime import datetime, timezone
        owner = deps['subject'](request); deps['write'](request)
        if not KEY.fullmatch(key):
            raise HTTPException(404, 'Citation record not found.')
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before correcting.')
            try:
                current, report = correct_item(collection(row.package), key, body.fields, body.reason.strip(),
                                               datetime.now(timezone.utc).isoformat())
            except LookupError:
                raise HTTPException(404, 'Citation record not found.')
            except DuplicateRecord as exc:
                raise HTTPException(409, str(exc))
            except ValueError as exc:
                raise HTTPException(422, str(exc))
            row = save(db, owner, row, current, 'citation-correct-' + uuid4().hex)
            return JSONResponse({**view(row, current), 'correction': report}, headers=H)

    @router.post('/projects/{project_id}/bibliography')
    def bibliography(project_id: str, body: FormatRequest, request: Request):
        owner = deps['subject'](request)
        if body.style not in styles():
            raise HTTPException(422, 'Unknown citation style.')
        with deps['session']() as db:
            items = collection(deps['project'](db, owner, project_id).package)['items']
        chosen = [x for x in items if not body.keys or x['key'] in body.keys]
        return JSONResponse({'style': body.style, 'references': [reference(x, body.style) for x in sorted(chosen, key=sort_key)]},
                            headers=H)

    @router.post('/projects/{project_id}/snapshot')
    def snapshot_route(project_id: str, body: SnapshotRequest, request: Request):
        """Read-only: used by Research editorial and the Research Console with the owner's session (CORS-limited to
        the configured Research Console origins). Nothing is stored in Workspace; the snapshot is stored with the
        Research revision it belongs to."""
        owner = deps['subject'](request)
        if body.style not in styles():
            raise HTTPException(422, 'Unknown citation style.')
        with deps['session']() as db:
            current = collection(deps['project'](db, owner, project_id).package)
        sections = [s.model_dump() for s in body.sections]
        return JSONResponse({'schema': 'sc-citation-snapshot/1.0', 'bibliography': snapshot(sections, current, body.style)},
                            headers=H)

    return router
