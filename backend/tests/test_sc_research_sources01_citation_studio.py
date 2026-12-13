"""SC-RESEARCH-SOURCES-01: Citation Studio item 1.1 (books with edition/place/ISBN; legal cases, legislation,
regulations, court filings), Harvard/APA/Bluebook forms, identity deduplication, server-side import of external
research-source records (edition required), and CSL-JSON/RIS export. Offline: fixtures and fakes only."""
import importlib
import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

cite = importlib.import_module('app.citation_studio')

CHECKED = '2026-12-13T10:00:00+00:00'


def src(record_class, identifiers, **over):
    """A complete record as Core/Library emit it (A04: partial records are refused at import)."""
    base = {'schema': 'sc.core.research-source-record.v1', 'record_id': '', 'record_class': record_class,
            'provider_id': 'provider:openlibrary', 'title': 'Fantastic Mr Fox', 'identifiers': identifiers,
            'contributors': [{'role': 'author', 'literal': 'Roald Dahl'}], 'issued': '1988',
            'metadata': {'publisher': 'Puffin', 'place': 'London', 'edition': '2nd', 'record_url': 'https://openlibrary.org/books/OL7353617M'},
            'access': {'state': 'full-text-borrowable', 'url': 'https://archive.org/details/fantasticmrfox00dahl', 'checked_at': CHECKED,
                       'basis': 'Open Library ebook_access=borrowable'},
            'provenance': {'provider_id': 'provider:openlibrary', 'executor': 'library-backend', 'executor_version': 't',
                           'endpoint': 'https://openlibrary.org/books/OL7353617M.json', 'retrieved_at': CHECKED, 'response_sha256': 'b' * 64},
            'rights': {'license_label': 'x', 'attribution': 'y', 'redistribution': 'metadata-only', 'terms_reference': 'ref'}}
    base.update(over)
    base['provenance'] = {**base['provenance'], 'provider_id': base['provider_id']}
    from app.research_source_contract import make_record_id
    base['record_id'] = make_record_id(base['provider_id'], base['record_class'], base['identifiers'])
    return base


EDITION = src('bibliographic-edition', {'openlibrary_edition': 'OL7353617M', 'isbn13': '9780140328721'})
WORK = src('bibliographic-work', {'openlibrary_work': 'OL45804W'}, metadata={'record_url': 'https://openlibrary.org/works/OL45804W', 'first_publish_year': 1970})
CASE = src('judicial-opinion', {'courtlistener_cluster': '2812209', 'reporter_citation': '576 U.S. 644'}, provider_id='provider:courtlistener',
           title='Obergefell v. Hodges', contributors=[{'role': 'court', 'literal': 'Supreme Court of the United States'}], issued='2015-06-26',
           metadata={'court': 'Supreme Court of the United States', 'court_id': 'scotus', 'docket_number': '14-556',
                     'citations': ['576 U.S. 644'], 'record_url': 'https://www.courtlistener.com/opinion/2812209/obergefell-v-hodges/'},
           access={'state': 'full-text-public', 'url': 'https://www.courtlistener.com/opinion/2812209/obergefell-v-hodges/',
                   'checked_at': CHECKED, 'basis': 'CourtListener hosts opinion text'})
FILING = src('court-filing', {'courtlistener_recap_document': '111', 'pacer_doc_id': '04501234567', 'courtlistener_docket': '68571705'},
             provider_id='provider:courtlistener-recap', title='Complaint', contributors=[], issued='2023-05-01',
             metadata={'court': 'District Court, D. Columbia', 'court_id': 'dcd', 'docket_number': '1:23-cv-01234', 'entry_number': '1',
                       'case_name': 'Example Corp. v. Agency', 'court_citation_string': 'D.D.C.'},
             access={'state': 'filing-available-free', 'url': 'https://storage.courtlistener.com/recap/x.pdf', 'checked_at': CHECKED, 'basis': 'RECAP'})
FILING2 = src('court-filing', {'courtlistener_recap_document': '112', 'courtlistener_docket': '68571705'},
              provider_id='provider:courtlistener-recap', title='Exhibit', contributors=[], issued='2023-05-01',
              metadata={'court': 'District Court, D. Columbia', 'court_id': 'dcd', 'docket_number': '1:23-cv-01234', 'entry_number': '2',
                        'case_name': 'Example Corp. v. Agency'},
              access={'state': 'filing-not-in-archive', 'checked_at': CHECKED, 'basis': 'not in RECAP'})
LAW = src('legislation', {'govinfo_package': 'PLAW-117publ169', 'public_law': '117-169'}, provider_id='provider:govinfo',
          title='Inflation Reduction Act of 2022', contributors=[{'role': 'issuing-body', 'literal': 'Congress'}], issued='2022-08-16',
          metadata={'issuing_body': 'Congress', 'record_url': 'https://www.govinfo.gov/app/details/PLAW-117publ169',
                    'legal_kind': 'public-law', 'legal_citation': 'Pub. L. No. 117-169', 'citation_status': 'complete'},
          access={'state': 'metadata-only', 'url': None, 'checked_at': CHECKED, 'basis': 'GovInfo search hit: details page only'})
AUTHOR_REVIEW = ' [Incomplete reference: author names need review]'


def item(record, **kw):
    fields, prov = cite.from_source_record(record, **kw)
    return cite.make_item(fields, prov)


# --- schema 1.1 is additive ---------------------------------------------------------------------------------------

def test_items_without_new_fields_stay_10_with_unchanged_fingerprints_and_output():
    fields = {'type': 'book', 'authors': ['Dahl, Roald'], 'year': 1970, 'title': 'Fantastic Mr Fox', 'publisher': 'Allen & Unwin'}
    old = cite.make_item(fields, {'metadataAuthority': 'csl-json'})
    assert old['schema'] == 'sc-citation-item/1.0'
    assert set(old) == {'schema', 'type', 'authors', 'year', 'title', 'container', 'volume', 'issue', 'pages', 'publisher',
                        'doi', 'url', 'accessed', 'fingerprint', 'provenance', 'key'}
    basis = {k: old.get(k) for k in ('type', 'authors', 'year', 'title', 'container', 'volume', 'issue', 'pages', 'publisher', 'doi', 'url', 'accessed')}
    import hashlib
    assert old['fingerprint'] == hashlib.sha256(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert cite.reference(old, 'harvard') == 'Dahl, R. (1970) *Fantastic Mr Fox*. Allen & Unwin.'
    new = cite.make_item({**fields, 'edition': '2nd', 'place': 'London'}, {})
    assert new['schema'] == 'sc-citation-item/1.1' and new['fingerprint'] != old['fingerprint']


def test_isbn_is_normalised_and_validated():
    assert cite.isbn13('0-14-032872-6') == '9780140328721'
    with pytest.raises(ValueError):
        cite.make_item({'title': 'x', 'isbn': '9780140328722'}, {})


# --- books: edition rule, Harvard / APA / Bluebook ----------------------------------------------------------------

def test_book_edition_import_and_styles():
    x = item(EDITION)
    assert x['type'] == 'book' and x['isbn'] == '9780140328721' and x['edition'] == '2nd' and x['place'] == 'London'
    assert x['provenance']['editionStatus'] == 'verified' and x['provenance']['sourceRecordId'] == EDITION['record_id']
    assert x['access']['state'] == 'full-text-borrowable'
    assert x['provenance']['authorStatus'] == 'provider-display-names-review-required'  # 'Roald Dahl' is not split by guesswork
    assert x['url'] == 'https://openlibrary.org/books/OL7353617M'  # the catalogue record, not a loan page
    assert cite.reference(x, 'harvard') == ('Roald Dahl (1988) *Fantastic Mr Fox*. 2nd edn. London: Puffin. '
                                            'Available at: https://openlibrary.org/books/OL7353617M (Accessed: 13 December 2026).' + AUTHOR_REVIEW)
    assert cite.reference(x, 'apa') == 'Roald Dahl (1988). *Fantastic Mr Fox* (2nd ed.). Puffin. https://openlibrary.org/books/OL7353617M' + AUTHOR_REVIEW
    assert cite.reference(x, 'bluebook') == 'Roald Dahl, *Fantastic Mr Fox* (2nd ed. 1988).' + AUTHOR_REVIEW
    assert cite.in_text(x, 'harvard') == '(Roald Dahl, 1988)'
    first = cite.make_item({'type': 'book', 'title': 'T', 'authors': ['A, B'], 'year': 2000, 'edition': '1st', 'place': 'Dublin', 'publisher': 'P'}, {})
    assert cite.reference(first, 'harvard') == 'A, B. (2000) *T*. Dublin: P.'  # first editions are not stated


def test_work_level_import_is_refused_unless_explicitly_accepted_and_then_marked_unverified():
    with pytest.raises(ValueError, match='Choose an edition'):
        cite.from_source_record(WORK)
    x = item(WORK, allow_work_level=True)
    assert x['provenance']['editionStatus'] == 'unverified'
    assert x['access']['state'] == 'unknown' and 'url' not in x['access']  # never the work's "best edition" scan
    assert x['provenance']['authorStatus'] == 'provider-display-names-review-required'


# --- legal sources ------------------------------------------------------------------------------------------------

def test_case_law_in_harvard_and_bluebook_with_pinpoint():
    x = item(CASE)
    assert x['type'] == 'legal_case' and x['legal']['citation'] == '576 U.S. 644'
    assert cite.reference(x, 'harvard').startswith('*Obergefell v. Hodges* (2015) 576 U.S. 644. Supreme Court of the United States. Available at:')
    assert cite.reference(x, 'bluebook') == '*Obergefell v. Hodges*, 576 U.S. 644 (2015).'  # A06: reported case: year only
    assert cite.in_text(x, 'bluebook', '650') == '(*Obergefell v. Hodges*, 576 U.S. 644, 650 (2015))'
    assert cite.in_text(x, 'harvard') == '(Obergefell v. Hodges, 2015)'
    assert cite.reference(x, 'apa') == cite.reference(x, 'bluebook')


def test_lower_court_and_filing_citations_name_the_court_and_docket():
    district = cite.make_item({'type': 'legal_case', 'title': 'Example Corp. v. Agency', 'year': 2024,
                               'legal': {'court': 'District Court, D. Columbia', 'courtAbbrev': 'D.D.C.', 'citation': '700 F. Supp. 3d 1'}}, {})
    assert cite.reference(district, 'bluebook') == '*Example Corp. v. Agency*, 700 F. Supp. 3d 1 (D.D.C. 2024).'
    f = item(FILING)
    assert f['type'] == 'court-filing' and f['container'] == 'Example Corp. v. Agency'
    assert cite.reference(f, 'bluebook') == 'Complaint, *Example Corp. v. Agency*, No. 1:23-cv-01234, ECF No. 1 (D.D.C. May 1, 2023).'
    assert cite.reference(f, 'harvard').startswith('Complaint (2023) *Example Corp. v. Agency*, District Court, D. Columbia, No. 1:23-cv-01234, ECF No. 1.')
    with pytest.raises(ValueError, match='docket number'):
        cite.make_item({'type': 'court-filing', 'title': 'x', 'legal': {'court': 'c'}}, {})
    not_archived = item(FILING2)
    assert not_archived['access']['state'] == 'filing-not-in-archive' and 'url' not in not_archived['access']


def test_legislation_from_govinfo():
    x = item(LAW)
    assert x['type'] == 'legislation' and x['legal']['citation'] == 'Pub. L. No. 117-169' and x['legal']['kind'] == 'public-law'
    # Bluebook cites a public law to the Statutes at Large too; a search hit does not carry it, so it is marked.
    assert cite.reference(x, 'bluebook') == ('Inflation Reduction Act of 2022, Pub. L. No. 117-169 (2022).'
                                             ' [Incomplete reference: missing Statutes at Large citation]')
    assert cite.reference(x, 'harvard').startswith('*Inflation Reduction Act of 2022* (2022) Pub. L. No. 117-169. Available at: https://www.govinfo.gov/')


# --- deduplication ------------------------------------------------------------------------------------------------

def test_same_isbn_or_court_record_is_reused_but_two_filings_in_one_docket_are_not():
    current = {'schema': cite.COLLECTION_SCHEMA, 'items': []}
    current, r1 = cite.add_items(current, [cite.from_source_record(EDITION)], {})
    csl_same_isbn = ({'type': 'book', 'title': 'Fantastic Mr. Fox (Puffin)', 'authors': ['Dahl, Roald'], 'year': 1988, 'isbn': '0140328726'}, {})
    current, r2 = cite.add_items(current, [csl_same_isbn], {})
    assert r1['added'] and r2['reused'] == r1['added']
    current, r3 = cite.add_items(current, [cite.from_source_record(CASE), cite.from_source_record(CASE)], {})
    assert len(r3['added']) == 1 and len(r3['reused']) == 1
    current, r4 = cite.add_items(current, [cite.from_source_record(FILING), cite.from_source_record(FILING2)], {})
    assert len(r4['added']) == 2


# --- exports ------------------------------------------------------------------------------------------------------

def test_csl_and_ris_exports_carry_book_and_legal_fields():
    items = [item(EDITION), item(CASE), item(FILING)]
    csl = {r['id']: r for r in cite.to_csl(items)}
    book = csl[items[0]['key']]
    assert book['type'] == 'book' and book['ISBN'] == '9780140328721' and book['publisher-place'] == 'London' and book['edition'] == '2nd'
    case = csl[items[1]['key']]
    assert case['type'] == 'legal_case' and (case['volume'], case['container-title'], case['page']) == ('576', 'U.S.', '644')
    assert case['authority'] == 'Supreme Court of the United States'
    assert csl[items[2]['key']]['type'] == 'document' and csl[items[2]['key']]['number'] == '1:23-cv-01234'
    ris = cite.to_ris(items)
    assert 'TY  - BOOK' in ris and 'SN  - 9780140328721' in ris and 'CY  - London' in ris and 'TY  - CASE' in ris
    assert ris.count('ER  - ') == 3


# --- routes: flag, server-side fetch, revision gate, export -------------------------------------------------------

class FakeDB:
    def __enter__(self): return self
    def __exit__(self, *a): pass


def client(monkeypatch, *, enabled=True, records=None):
    if enabled:
        monkeypatch.setenv('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES', 'true')
    else:
        monkeypatch.delenv('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES', raising=False)
    state = {'row': types.SimpleNamespace(revision=1, title='P', project_id='p', package={'project': {'objects': []}}), 'fetched': []}

    def store(db, owner, r, project, operation):
        state['row'] = types.SimpleNamespace(revision=r.revision + 1, title='P', project_id='p', package={'project': project})
        return state['row']

    def external_record(kind, ident):
        state['fetched'].append((kind, ident))
        return (records or {})[(kind, ident)]

    deps = dict(subject=lambda r: 'owner', write=lambda r: None, project=lambda db, o, p: state['row'],
                locked_project=lambda db, o, p: state['row'], original_asset=None, store=store, session=FakeDB, headers={},
                library_record=None, library_search=None, external_record=external_record,
                external_search=lambda q, f, c: {'sections': [{'source': 'provider:openlibrary', 'q': q, 'field': f}]},
                external_editions=lambda olid: {'work': olid, 'items': []})
    app = FastAPI()
    app.include_router(cite.build_router(deps))
    return TestClient(app), state


def test_external_routes_exports_and_bluebook_are_off_without_the_flag(monkeypatch):
    c, _ = client(monkeypatch, enabled=False)
    assert c.get('/citations/projects/p/export?format=ris').status_code == 404
    assert c.get('/citations/projects/p').json()['styles'] == ['harvard', 'apa', 'harvard-erw-v132']
    pub = importlib.import_module('app.reporting_publication')
    with pytest.raises(Exception):
        pub.Draft(title='x', markdown='y', citationStyle='bluebook')
    monkeypatch.setenv('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES', 'true')
    assert pub.Draft(title='x', markdown='y', citationStyle='bluebook').citationStyle == 'bluebook'
    monkeypatch.delenv('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES')
    assert c.get('/citations/external/search?q=fox').status_code == 404
    assert c.post('/citations/projects/p/import-external', json={'kind': 'edition', 'id': 'OL7353617M', 'expectedProjectRevision': 1}).status_code == 404


def test_import_external_fetches_by_id_and_refuses_client_supplied_records(monkeypatch):
    c, state = client(monkeypatch, records={('edition', 'OL7353617M'): EDITION, ('work', 'OL45804W'): WORK})
    forged = c.post('/citations/projects/p/import-external', json={'kind': 'edition', 'id': 'OL7353617M', 'expectedProjectRevision': 1,
                                                                   'record': {'title': 'forged'}})
    assert forged.status_code == 422  # extra fields are refused; records only come from the server-side fetch
    r = c.post('/citations/projects/p/import-external', json={'kind': 'edition', 'id': 'OL7353617M', 'expectedProjectRevision': 1})
    assert r.status_code == 201, r.text
    assert state['fetched'] == [('edition', 'OL7353617M')]
    body = r.json()
    assert body['items'][0]['formatted']['bluebook']['reference'] == 'Roald Dahl, *Fantastic Mr Fox* (2nd ed. 1988).' + AUTHOR_REVIEW
    assert body['items'][0]['reviewRequired'] == ['author names need review']
    work = c.post('/citations/projects/p/import-external', json={'kind': 'work', 'id': 'OL45804W', 'expectedProjectRevision': 2})
    assert work.status_code == 422 and 'edition' in work.json()['detail']
    stale = c.post('/citations/projects/p/import-external', json={'kind': 'edition', 'id': 'OL7353617M', 'expectedProjectRevision': 1})
    assert stale.status_code == 409


def test_export_routes(monkeypatch):
    c, state = client(monkeypatch, records={('record', CASE['record_id']): CASE})
    assert c.post('/citations/projects/p/import-external', json={'kind': 'record', 'id': CASE['record_id'], 'expectedProjectRevision': 1}).status_code == 201
    ris = c.get('/citations/projects/p/export?format=ris')
    assert ris.status_code == 200 and 'TY  - CASE' in ris.text and 'attachment' in ris.headers['content-disposition']
    csl = c.get('/citations/projects/p/export?format=csl-json')
    assert json.loads(csl.text)[0]['type'] == 'legal_case'
    assert c.get('/citations/projects/p/export?format=bibtex').status_code == 422
    assert c.get('/citations/external/search?q=fox&field=title').json()['sections'][0]['field'] == 'title'
    assert c.get('/citations/external/search?q=f').status_code == 422
