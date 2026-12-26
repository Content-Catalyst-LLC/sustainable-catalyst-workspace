"""SC-RESEARCH-SOURCES-01 — remediation of Codex Phase A findings (Workspace side): A04 import-boundary validation
against Core's vendored contract, A05 rights carried into provenance, A06 legal identifiers, Bluebook-style court
abbreviations and dates, visible incomplete-reference markers, and the correction path. Offline fixtures only."""
import hashlib
import importlib
import json
from pathlib import Path

import pytest

cite = importlib.import_module('app.citation_studio')
contract = importlib.import_module('app.research_source_contract')
from tests.test_sc_research_sources01_citation_studio import CASE, CHECKED, EDITION, FILING, LAW, client, src  # noqa: E402

VECTORS_PATH = Path(cite.__file__).parent / 'contracts' / 'research-source-record-v1.vectors.json'
VECTORS = json.loads(VECTORS_PATH.read_text())
CORE_VECTORS_SHA256 = 'f543c6ad167f4bfac5b6f0571f3c4324c68ffaef85eabe801bb89c6376e71020'
GOV = dict(provider_id='provider:govinfo', contributors=[], access={'state': 'metadata-only', 'url': None, 'checked_at': CHECKED,
                                                                   'basis': 'GovInfo search hit: details page only'})


def gov(record_class, ids, title, issued, **meta):
    return src(record_class, ids, title=title, issued=issued, metadata={'issuing_body': 'Congress', **meta}, **GOV)


def case(title, ids, issued, **meta):
    return src('judicial-opinion', ids, provider_id='provider:courtlistener', title=title, contributors=[], issued=issued,
               metadata={'court': 'District Court', **meta},
               access={'state': 'metadata-only', 'url': None, 'checked_at': CHECKED, 'basis': 'fixture'})


def item(record, **kw):
    fields, prov = cite.from_source_record(record, **kw)
    return cite.make_item(fields, prov)


REPORTED_DDC = case('Example Corp. v. Agency', {'courtlistener_cluster': '1', 'reporter_citation': '700 F. Supp. 3d 1'}, '2024-03-05',
                    court='District Court, District of Columbia', court_id='dcd', court_citation_string='D.D.C.')
NO_ABBREV = case('No String v. Given', {'courtlistener_cluster': '3', 'reporter_citation': '1 F.4th 1'}, '2021-06-01',
                 court='District Court, D. Nebraska', court_id='ned')
UNREPORTED = case('Doe v. Roe', {'courtlistener_cluster': '4'}, '2021-02-03', court='District Court, D. Nebraska', court_id='ned',
                  court_citation_string='D. Neb.', docket_number='4:20-cv-3001')
BILL = gov('legislation', {'govinfo_package': 'BILLS-117hr5376enr', 'bill': '117-hr-5376-enr'}, 'Inflation Reduction Act of 2022',
           '2022-08-16', legal_kind='bill', legal_citation='H.R. 5376, 117th Cong.', bill_version='enr')
STATUTE = gov('legislation', {'govinfo_package': 'STATUTE-136', 'govinfo_granule': 'STATUTE-136-Pg1818', 'statutes_at_large': '136-1818'},
              'Inflation Reduction Act of 2022', '2022-08-16', legal_kind='statute', legal_citation='136 Stat. 1818')
USC = gov('legislation', {'govinfo_package': 'USCODE-2022-title42', 'usc_section': '42 USC 7401 (2022 ed.)'},
          '42 U.S.C. 7401 - Congressional findings', '2022', legal_kind='usc', legal_citation='42 U.S.C. § 7401', code_edition='2022')
CFR = gov('regulation', {'govinfo_package': 'CFR-2023-title40-vol2', 'cfr_section': '40 CFR 50.1 (2023)'}, '40 CFR 50.1 - Definitions',
          '2023-07-01', legal_kind='cfr', legal_citation='40 C.F.R. § 50.1', code_edition='2023')
FR = gov('regulation', {'govinfo_package': 'FR-2024-01-10', 'fr_doc_number': '2024-00123'}, 'Air Quality Standards', '2024-01-10',
         legal_kind='federal-register', citation_status='incomplete')


# --- A06: the legal matrix in Bluebook-style, Harvard, CSL and RIS ---------------------------------------------

@pytest.mark.parametrize('record,bluebook', [
    (CASE, '*Obergefell v. Hodges*, 576 U.S. 644 (2015).'),
    (REPORTED_DDC, '*Example Corp. v. Agency*, 700 F. Supp. 3d 1 (D.D.C. 2024).'),
    (NO_ABBREV, '*No String v. Given*, 1 F.4th 1 (2021). [Incomplete reference: missing court abbreviation]'),
    (UNREPORTED, '*Doe v. Roe*, No. 4:20-cv-3001 (D. Neb. Feb. 3, 2021).'),
    (FILING, 'Complaint, *Example Corp. v. Agency*, No. 1:23-cv-01234, ECF No. 1 (D.D.C. May 1, 2023).'),
    (BILL, 'Inflation Reduction Act of 2022, H.R. 5376, 117th Cong. (2022).'),
    (LAW, 'Inflation Reduction Act of 2022, Pub. L. No. 117-169 (2022). [Incomplete reference: missing Statutes at Large citation]'),
    (STATUTE, 'Inflation Reduction Act of 2022, 136 Stat. 1818 (2022).'),
    (USC, '42 U.S.C. § 7401 (2022).'),
    (CFR, '40 C.F.R. § 50.1 (2023).'),
    (FR, 'Air Quality Standards, Fed. Reg. (Jan. 10, 2024). [Incomplete reference: missing Federal Register volume and page]'),
], ids=['scotus', 'district-reported', 'no-court-string', 'unreported', 'filing', 'bill', 'public-law', 'statute', 'usc', 'cfr', 'fed-reg'])
def test_bluebook_style_forms(record, bluebook):
    x = item(record)
    assert cite.reference(x, 'bluebook') == bluebook
    assert 'dcd' not in bluebook and 'ned' not in bluebook  # a provider court id is never printed as an abbreviation
    assert not __import__('re').search(r'\(\D*\d{4}-\d{2}-\d{2}\)', bluebook)  # no ISO dates in parentheticals


@pytest.mark.parametrize('record,harvard', [
    (CASE, '*Obergefell v. Hodges* (2015) 576 U.S. 644. Supreme Court of the United States.'),
    (UNREPORTED, '*Doe v. Roe* (2021) No. 4:20-cv-3001. District Court, D. Nebraska.'),
    (BILL, '*Inflation Reduction Act of 2022* (2022) H.R. 5376, 117th Cong.'),
    (STATUTE, '*Inflation Reduction Act of 2022* (2022) 136 Stat. 1818.'),
    (USC, '*42 U.S.C. 7401 - Congressional findings* (2022) 42 U.S.C. § 7401 (2022 edn.).'),
    (CFR, '*40 CFR 50.1 - Definitions* (2023) 40 C.F.R. § 50.1 (2023 edn.).'),
    (FR, '*Air Quality Standards* (2024).'),
], ids=['scotus', 'unreported', 'bill', 'statute', 'usc', 'cfr', 'fed-reg'])
def test_harvard_forms(record, harvard):
    ref = cite.reference(item(record), 'harvard')
    assert ref.startswith(harvard)
    if record is FR:
        assert ref.endswith('[Incomplete reference: missing Federal Register volume and page]')


def test_csl_and_ris_types_and_incomplete_markers_survive_export():
    records = {'case': CASE, 'filing': FILING, 'bill': BILL, 'law': LAW, 'statute': STATUTE, 'usc': USC, 'cfr': CFR, 'fr': FR,
               'noabbrev': NO_ABBREV}
    current, report = cite.add_items({'schema': cite.COLLECTION_SCHEMA, 'items': []},
                                     [cite.from_source_record(r) for r in records.values()], {})
    assert len(report['added']) == len(records)  # distinct sources, distinct keys
    items = dict(zip(records, current['items']))
    csl = {row['id']: row for row in cite.to_csl(list(items.values()))}
    types = {k: csl[x['key']]['type'] for k, x in items.items()}
    assert types == {'case': 'legal_case', 'filing': 'document', 'bill': 'bill', 'law': 'legislation', 'statute': 'legislation',
                     'usc': 'legislation', 'cfr': 'regulation', 'fr': 'regulation', 'noabbrev': 'legal_case'}
    assert csl[items['filing']['key']]['genre'] == 'Court filing'
    assert csl[items['usc']['key']]['edition'] == '2022' and csl[items['usc']['key']]['references'] == '42 U.S.C. § 7401'
    assert csl[items['fr']['key']]['custom']['scReviewRequired'] == ['missing Federal Register volume and page']
    assert csl[items['noabbrev']['key']]['note'] == 'Incomplete reference: missing court abbreviation'
    assert 'custom' not in csl[items['bill']['key']] or 'scReviewRequired' not in csl[items['bill']['key']]['custom']
    ris = cite.to_ris(list(items.values()))
    blocks = {b.split('ID  - ')[1].split('\n')[0]: b for b in ris.split('ER  - ') if 'ID  - ' in b}
    first = {k: blocks[x['key']].strip().split('\n')[0] for k, x in items.items()}
    assert first == {'case': 'TY  - CASE', 'filing': 'TY  - GEN', 'bill': 'TY  - BILL', 'law': 'TY  - STAT', 'statute': 'TY  - STAT',
                     'usc': 'TY  - STAT', 'cfr': 'TY  - GOVDOC', 'fr': 'TY  - GOVDOC', 'noabbrev': 'TY  - CASE'}
    assert 'N1  - Incomplete reference: missing Statutes at Large citation' in blocks[items['law']['key']]
    assert 'M3  - Court filing' in blocks[items['filing']['key']]
    assert 'N1  -' not in blocks[items['bill']['key']]


def test_harvard_edition_is_pinned_and_advertised(monkeypatch):
    c, _ = client(monkeypatch)
    editions = c.get('/citations/projects/p').json()['styleEditions']
    assert editions['harvard'] == cite.HARVARD_EDITION and 'Cite Them Right' in editions['harvard']
    assert 'not an official Bluebook' in editions['bluebook']


# --- A06: the correction path clears markers ------------------------------------------------------------------

def test_correcting_display_names_to_structured_names_clears_the_author_marker():
    current = {'schema': cite.COLLECTION_SCHEMA, 'items': []}
    current, report = cite.add_items(current, [cite.from_source_record(EDITION)], {})
    key = report['added'][0]
    before = current['items'][0]
    assert cite.reference(before, 'harvard').endswith('[Incomplete reference: author names need review]')
    still, _ = cite.correct_item(current, key, {'authors': ['Roald Dahl Jr']}, 'literal kept', '2026-12-13T12:00:00Z')
    assert cite.review_items(still['items'][0]) == ['author names need review']  # a literal name is still unreviewed
    fixed, _ = cite.correct_item(current, key, {'authors': ['Dahl, Roald']}, 'structured name', '2026-12-13T12:00:00Z')
    after = fixed['items'][0]
    assert after['provenance']['authorStatus'] == 'owner-corrected'
    assert after['corrections'][-1]['previous']['authorStatus'] == 'provider-display-names-review-required'
    assert cite.reference(after, 'harvard').startswith('Dahl, R. (1988) *Fantastic Mr Fox*. 2nd edn. London: Puffin.')
    assert '[Incomplete reference' not in cite.reference(after, 'harvard')
    assert cite.reference(after, 'bluebook') == 'Roald Dahl, *Fantastic Mr Fox* (2nd ed. 1988).'


def test_supplying_the_missing_court_abbreviation_clears_the_legal_marker():
    current = {'schema': cite.COLLECTION_SCHEMA, 'items': []}
    current, report = cite.add_items(current, [cite.from_source_record(NO_ABBREV)], {})
    x = current['items'][0]
    fixed, _ = cite.correct_item(current, report['added'][0], {'legal': {**x['legal'], 'courtAbbrev': 'D. Neb.'}},
                                 'court abbreviation from the reporter', '2026-12-13T12:00:00Z')
    assert cite.reference(fixed['items'][0], 'bluebook') == '*No String v. Given*, 1 F.4th 1 (D. Neb. 2021).'


def test_schema_10_items_are_never_marked():
    old = cite.make_item({'type': 'book', 'authors': ['Dahl, Roald'], 'year': 1970, 'title': 'Fantastic Mr Fox', 'publisher': 'Allen & Unwin'},
                         {'metadataAuthority': 'csl-json'})
    assert cite.review_items(old) == [] and cite.reference(old, 'harvard') == 'Dahl, R. (1970) *Fantastic Mr Fox*. Allen & Unwin.'


# --- A04: Core's contract at the import boundary ---------------------------------------------------------------

def test_vendored_vectors_and_contract_are_cores():
    assert hashlib.sha256(VECTORS_PATH.read_bytes()).hexdigest() == CORE_VECTORS_SHA256
    text = Path(contract.__file__).read_text()
    assert hashlib.sha256(text[text.index('class RecordClass(str, Enum):'):].encode()).hexdigest() == contract.VENDORED_SPAN_SHA256


@pytest.mark.parametrize('entry', VECTORS['valid_records'], ids=lambda e: e['name'])
def test_contract_accepts_every_record_core_accepts(entry):
    contract.validate_record(entry['record'])


@pytest.mark.parametrize('entry', VECTORS['invalid_records'], ids=lambda e: e['name'])
def test_import_refuses_every_record_core_rejects(entry):
    with pytest.raises(ValueError):
        cite.from_source_record(entry['record'], allow_work_level=True)


def test_a_forged_contract_label_is_not_enough():
    forged = {'schema': 'sc.core.research-source-record.v1', 'record_class': 'bibliographic-edition', 'title': 'Forged',
              'identifiers': {'openlibrary_edition': 'OL1M'}, 'record_id': 'rsr:' + '0' * 40}
    with pytest.raises(ValueError, match='Not a conforming'):
        cite.from_source_record(forged)


def test_the_fetched_record_must_be_the_one_requested(monkeypatch):
    c, _ = client(monkeypatch, records={('edition', 'OL1M'): EDITION, ('record', 'rsr:' + 'f' * 40): CASE,
                                        ('isbn', '0140328726'): EDITION, ('isbn', '9780306406157'): EDITION})
    for kind, ident in (('edition', 'OL1M'), ('record', 'rsr:' + 'f' * 40), ('isbn', '9780306406157')):
        r = c.post('/citations/projects/p/import-external', json={'kind': kind, 'id': ident, 'expectedProjectRevision': 1})
        assert r.status_code == 422 and 'different record' in r.json()['detail'], (kind, r.text)
    ok = c.post('/citations/projects/p/import-external', json={'kind': 'isbn', 'id': '0140328726', 'expectedProjectRevision': 1})
    assert ok.status_code == 201  # ISBN-10 of the same edition


# --- A05: rights travel with the record; unknown rights are refused ---------------------------------------------

def test_rights_and_supporting_evidence_are_carried_into_provenance():
    record = dict(EDITION)
    record['provenance'] = {**EDITION['provenance'], 'cache_status': 'fresh-cache', 'supporting_lookups': [
        {'purpose': 'author-names-and-access', 'endpoint': 'https://openlibrary.org/search.json?q=edition_key%3AOL7353617M',
         'retrieved_at': CHECKED, 'response_sha256': 'c' * 64}]}
    prov = item(record)['provenance']
    assert prov['rightsRedistribution'] == 'metadata-only' and prov['rightsTermsReference'] == 'ref'
    assert prov['cacheStatus'] == 'fresh-cache' and prov['sourceRecordContractRevision'] == '1.1'
    assert prov['supportingLookups'] == [{'purpose': 'author-names-and-access', 'endpoint': record['provenance']['supporting_lookups'][0]['endpoint'],
                                          'retrievedAt': '2026-12-13T10:00:00Z', 'responseSha256': 'c' * 64}]


@pytest.mark.parametrize('redistribution', ['unknown', 'restricted'])
def test_records_whose_rights_do_not_allow_citation_from_sc_are_refused(monkeypatch, redistribution):
    blocked = src('judicial-opinion', {'courtlistener_cluster': '9'}, provider_id='provider:courtlistener', title='A v. B',
                  contributors=[], issued='2020', metadata={'court': 'x'},
                  access={'state': 'metadata-only', 'url': None, 'checked_at': CHECKED, 'basis': 'fixture'},
                  rights={'license_label': 'x', 'attribution': 'y', 'redistribution': redistribution, 'terms_reference': 'ref'})
    with pytest.raises(ValueError, match='rights'):
        cite.from_source_record(blocked)
    c, _ = client(monkeypatch, records={('record', blocked['record_id']): blocked})
    r = c.post('/citations/projects/p/import-external', json={'kind': 'record', 'id': blocked['record_id'], 'expectedProjectRevision': 1})
    assert r.status_code == 422 and 'rights' in r.json()['detail']
