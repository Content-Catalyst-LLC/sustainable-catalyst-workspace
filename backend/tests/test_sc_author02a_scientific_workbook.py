"""SC-AUTHOR-01 / AUTHOR-02A: bounded scientific workbooks and typed dataset snapshots (synthetic only).

Covers: XLSX/ODS/CSV import with the original kept byte-for-byte; formula text kept beside cached values and never
evaluated; leading-zero identifiers, Unicode, blanks vs zero vs empty text; unsupported features reported; macro, DTD,
XLSM and bomb refusals; bounded online cell edits with formula protection and CAS; XLSX export with a binding and the
reviewed offline return (unchanged, edited, newer-online merge, conflict, tampered, foreign, replay); CSV export with
formula-injection guarding; explicit typed range -> /v1/datasets revision with units, missing tokens and lineage; and a
LibreOffice Calc re-save when soffice is installed.
"""
import base64
import datetime
import hashlib
import io
import shutil
import subprocess
import zipfile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment

from app import scientific_workbook as wbk
from app.models import DatasetHead, DatasetRevision
from app.registry import get_dataset_revision
from tests.test_sc_research_project01_project_workspace import (  # noqa: F401  (fixture)
    ORIGIN, create, env, head)

S = '/v1/private-research/reporting-studio/publication/workbooks/projects/'


def req(env, method, path, who='owner', **kw):
    headers = {'x-test-sub': who, **(ORIGIN if method != 'GET' else {})} if who else {}
    return env['client'].request(method, path, headers=headers, **kw)


def b64(raw):
    return base64.b64encode(raw).decode()


def xlsx(edit=None):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Observations'
    ws.append(['site_id', 'rate', 'removal', 'sampled', 'notes'])
    for row in (('007', 2, 2.0, datetime.date(2026, 3, 1), 'CO₂ · ±0.5 °C'), ('010', 4, 4.0, datetime.date(2026, 3, 2), 'Ångström'),
                ('012', 6, 0, datetime.date(2026, 3, 3), ''), ('015', 8, 8.0, datetime.date(2026, 3, 4), None),
                ('020', 10, 'NA', datetime.date(2026, 3, 5), 'missing removal')):
        ws.append(list(row))
    ws['F1'] = 'mean_rate'
    ws['F2'] = '=AVERAGE(B2:B5)'
    ws['G1'] = 'precise'
    ws['G2'] = 0.1 + 0.2
    ws['H1'] = 'textlike'
    ws['H2'] = '=HYPERLINK("http://x")'
    ws['H2'].data_type = 's'
    ws['B2'].comment = Comment('synthetic note', 'tester')
    units = wb.create_sheet('Units')
    units.append(['column', 'unit'])
    units.append(['rate', 't/ha'])
    if edit:
        edit(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def ods():
    content = ('<?xml version="1.0" encoding="UTF-8"?><office:document-content '
               'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
               'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
               'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.3"><office:body>'
               '<office:spreadsheet><table:table table:name="Data">'
               '<table:table-row><table:table-cell office:value-type="string"><text:p>id</text:p></table:table-cell>'
               '<table:table-cell office:value-type="string"><text:p>x</text:p></table:table-cell></table:table-row>'
               '<table:table-row><table:table-cell office:value-type="string"><text:p>001</text:p></table:table-cell>'
               '<table:table-cell office:value-type="float" office:value="2"><text:p>2</text:p></table:table-cell></table:table-row>'
               '<table:table-row><table:table-cell office:value-type="string"><text:p>002</text:p></table:table-cell>'
               '<table:table-cell table:formula="of:=[.B2]*2" office:value-type="float" office:value="4"><text:p>4</text:p>'
               '</table:table-cell></table:table-row>'
               '<table:table-row table:number-rows-repeated="1048570"><table:table-cell table:number-columns-repeated="1024"/>'
               '</table:table-row></table:table></office:spreadsheet></office:body></office:document-content>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(zipfile.ZipInfo('mimetype'), 'application/vnd.oasis.opendocument.spreadsheet')
        z.writestr('content.xml', content)
        z.writestr('META-INF/manifest.xml', '<manifest/>')
    return buf.getvalue()


@pytest.fixture
def ws(env):
    engine = env['factory'].kw['bind']
    DatasetHead.metadata.create_all(engine, tables=[DatasetHead.__table__, DatasetRevision.__table__])
    pid = create(env).json()['project']['projectId']
    return env, pid


def prev(env, pid):
    return head(env, pid).revision


def imported(env, pid, raw=None, filename='synthetic.xlsx', **extra):
    r = req(env, 'POST', S + pid + '/import', json={'title': 'SYNTHETIC field sheet', 'filename': filename,
                                                    'contentBase64': b64(raw or xlsx()),
                                                    'expectedProjectRevision': prev(env, pid), **extra})
    assert r.status_code == 201, r.text
    return r.json()['workbook']


def opened(env, pid, wid, revision=None):
    r = req(env, 'GET', S + pid + '/workbooks/' + wid + (f'?revision={revision}' if revision else ''))
    assert r.status_code == 200, r.text
    return r.json()


COLUMNS = [{'name': 'site_id', 'type': 'string', 'role': 'identifier'},
           {'name': 'rate', 'type': 'number', 'unit': 't/ha'},
           {'name': 'removal', 'type': 'number', 'unit': 't CO2/ha', 'missing': ['NA']},
           {'name': 'sampled', 'type': 'date', 'role': 'time'},
           {'name': 'notes', 'type': 'string'}]


def test_xlsx_import_keeps_original_formulas_types_and_reports_unsupported(ws):
    env, pid = ws
    raw = xlsx()
    wb = imported(env, pid, raw)
    rev = wb['revisions'][0]
    assert rev['format'] == 'xlsx' and rev['original']['sha256'] == hashlib.sha256(raw).hexdigest()
    assert {u['feature'] for u in rev['unsupported']} == {'comments'}
    assert rev['summary']['formulas'] == 1 and rev['summary']['formulasWithoutCachedValue'] == 1
    cells = opened(env, pid, wb['workbookId'])['snapshot']['sheets'][0]['cells']
    assert cells['A2'] == {'t': 's', 'v': '007'}                       # leading zeros kept
    assert cells['F2']['f'] == '=AVERAGE(B2:B5)' and cells['F2']['cache'] == 'missing'  # never evaluated
    assert cells['H2'] == {'t': 's', 'v': '=HYPERLINK("http://x")'}   # text stays text
    assert cells['C4'] == {'t': 'n', 'v': 0} and 'E4' not in cells     # zero is not blank
    assert cells['E2']['v'] == 'CO₂ · ±0.5 °C'
    with env['factory']() as db:
        from app import object_store
        art = object_store.get_artifact(db, 'owner', rev['original']['artifactId'])
        assert object_store.read_artifact_content(art) == raw


def test_ods_and_csv_import(ws):
    env, pid = ws
    wb = imported(env, pid, ods(), 'synthetic.ods')
    cells = opened(env, pid, wb['workbookId'])['snapshot']['sheets'][0]['cells']
    assert wb['revisions'][0]['format'] == 'ods' and len(cells) == 6   # huge empty repeats are not cells
    assert cells['A2'] == {'t': 's', 'v': '001'} and cells['B3'] == {'t': 'n', 'v': 4, 'f': 'of:=[.B2]*2', 'fk': 'opendocument'}
    csv_raw = 'id;value\r\n007;1,5\r\n=1+1;x\r\n'.encode('cp1252')
    wb = imported(env, pid, csv_raw, 'synthetic.csv', csv={'encoding': 'cp1252', 'delimiter': ';'})
    cells = opened(env, pid, wb['workbookId'])['snapshot']['sheets'][0]['cells']
    assert cells['A2']['v'] == '007' and cells['B2']['v'] == '1,5' and cells['A3'] == {'t': 's', 'v': '=1+1'}
    assert [u['feature'] for u in wb['revisions'][0]['unsupported']] == ['formula-like text']


def test_unsafe_workbooks_are_refused(ws):
    env, pid = ws

    def post(raw, name='x.xlsx'):
        return req(env, 'POST', S + pid + '/import', json={'title': 'T', 'filename': name, 'contentBase64': b64(raw),
                                                           'expectedProjectRevision': prev(env, pid)})

    def repack(raw, add=None, replace=None):
        src, out = zipfile.ZipFile(io.BytesIO(raw)), io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            for item in src.infolist():
                data = src.read(item.filename)
                if replace and item.filename in replace:
                    data = replace[item.filename](data)
                z.writestr(item, data)
            for name, data in (add or {}).items():
                z.writestr(name, data)
        return out.getvalue()

    raw = xlsx()
    assert post(repack(raw, add={'xl/vbaProject.bin': b'x'})).status_code == 422
    dtd = repack(raw, replace={'xl/workbook.xml': lambda d: b'<!DOCTYPE x [<!ENTITY a "b">]>' + d})
    assert post(dtd).status_code == 422
    xlsm = repack(raw, replace={'[Content_Types].xml': lambda d: d.replace(b'sheet.main+xml', b'sheet.macroEnabled.main+xml')})
    assert post(xlsm).status_code == 422
    assert post(b'not a zip').status_code == 422
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', b'0' * (70 * 1024 * 1024))
    assert post(bomb.getvalue()).status_code == 413
    assert post(xlsx(), 'x.xlsx').status_code == 201
    assert req(env, 'POST', S + pid + '/import', who='intruder', json={
        'title': 'T', 'filename': 'x.xlsx', 'contentBase64': b64(raw), 'expectedProjectRevision': 1}).status_code == 404
    assert req(env, 'POST', S + pid + '/import', who=None, json={
        'title': 'T', 'filename': 'x.xlsx', 'contentBase64': b64(raw), 'expectedProjectRevision': 1}).status_code == 401


def test_online_edits_protect_formulas_and_use_cas(ws):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    edit = lambda edits, wrev=1: req(env, 'POST', S + pid + '/workbooks/' + wid + '/edits', json={
        'edits': edits, 'expectedProjectRevision': prev(env, pid), 'expectedWorkbookRevision': wrev})
    r = edit([{'sheet': 'Observations', 'cell': 'F2', 'type': 'number', 'value': 5}])
    assert r.status_code == 409 and r.json()['detail']['code'] == 'workbook-formula-cell'
    r = edit([{'sheet': 'Observations', 'cell': 'B3', 'type': 'number', 'value': 4.5},
              {'sheet': 'Observations', 'cell': 'A7', 'type': 'string', 'value': '030'}])
    assert r.status_code == 201 and r.json()['revision']['revision'] == 2
    assert edit([{'sheet': 'Observations', 'cell': 'B3', 'type': 'number', 'value': 9}], wrev=1).status_code == 409
    assert edit([{'sheet': 'Observations', 'cell': 'B3', 'type': 'number', 'value': 4.5}], wrev=2).status_code == 409
    assert edit([{'sheet': 'Observations', 'cell': 'B3', 'type': 'number', 'value': 'x'}], wrev=2).status_code == 422
    first, second = opened(env, pid, wid, 1), opened(env, pid, wid, 2)
    assert first['snapshot']['sheets'][0]['cells']['B3']['v'] == 4                       # revision 1 is immutable
    assert second['snapshot']['sheets'][0]['cells']['A7'] == {'t': 's', 'v': '030'}


def portable(env, pid, wid, revision=None):
    r = req(env, 'GET', S + pid + '/workbooks/' + wid + '/export.xlsx' + (f'?revision={revision}' if revision else ''))
    assert r.status_code == 200 and r.headers['x-portable-schema'] == wbk.PORTABLE_SCHEMA
    return r.content


def resave(raw, change):
    wb = load_workbook(io.BytesIO(raw))
    change(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def preview(env, pid, wid, raw, name='returned.xlsx'):
    return req(env, 'POST', S + pid + '/workbooks/' + wid + '/portable-return/preview',
               json={'filename': name, 'contentBase64': b64(raw)})


def save(env, pid, wid, raw, review, merge=False, wrev=None):
    return req(env, 'POST', S + pid + '/workbooks/' + wid + '/portable-return', json={
        'filename': 'returned.xlsx', 'contentBase64': b64(raw), 'expectedProjectRevision': prev(env, pid),
        'expectedWorkbookRevision': wrev or review['head']['revision'], 'changesSHA256': review['changesSHA256'],
        'mergeOntoNewer': merge})


def test_portable_xlsx_return_reviewed_merged_and_replayed(ws):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    copy1 = portable(env, pid, wid)
    assert wbk.read_binding(copy1)['WorkbookId'] == wid
    same = preview(env, pid, wid, resave(copy1, lambda wb: None)).json()
    assert same['unchanged'] is True, same['changes']

    def offline(wb):
        wb['Observations']['B4'] = 6.5
        wb['Observations']['E6'] = 'checked offline'
    edited = resave(copy1, offline)
    review = preview(env, pid, wid, edited).json()
    assert review['changes']['cellsChanged'] == 2 and review['merge']['status'] == 'not-needed'
    # an online edit lands first
    assert req(env, 'POST', S + pid + '/workbooks/' + wid + '/edits', json={
        'edits': [{'sheet': 'Units', 'cell': 'B2', 'type': 'string', 'value': 't ha-1'}],
        'expectedProjectRevision': prev(env, pid), 'expectedWorkbookRevision': 1}).status_code == 201
    review = preview(env, pid, wid, edited).json()
    assert review['merge']['status'] == 'clean' and review['head']['revision'] == 2
    r = save(env, pid, wid, edited, review)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'workbook-newer-online'
    r = save(env, pid, wid, edited, {**review, 'changesSHA256': '0' * 64}, merge=True)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'workbook-review-changed'
    r = save(env, pid, wid, edited, review, merge=True)
    assert r.status_code == 201, r.text
    assert r.json()['revision']['portableReturn']['mergedOntoRevision'] == 2
    cells = {s['name']: s['cells'] for s in opened(env, pid, wid)['snapshot']['sheets']}
    assert cells['Observations']['B4']['v'] == 6.5 and cells['Units']['B2']['v'] == 't ha-1'
    assert cells['Observations']['F2']['f'] == '=AVERAGE(B2:B5)'
    assert cells['Observations']['G2']['v'] == 0.3
    assert save(env, pid, wid, edited, review, merge=True).json()['replayed'] is True
    assert len(opened(env, pid, wid)['workbook']['revisions']) == 3
    # conflict: the same cell edited online and offline
    stale = resave(portable(env, pid, wid, 3), lambda wb: wb['Units'].__setitem__('B2', 'offline'))
    assert req(env, 'POST', S + pid + '/workbooks/' + wid + '/edits', json={
        'edits': [{'sheet': 'Units', 'cell': 'B2', 'type': 'string', 'value': 'online'}],
        'expectedProjectRevision': prev(env, pid), 'expectedWorkbookRevision': 3}).status_code == 201
    review = preview(env, pid, wid, stale).json()
    assert review['merge']['status'] == 'conflict' and review['merge']['conflicts'][0]['cell'] == 'B2'
    assert save(env, pid, wid, stale, review, merge=True).json()['detail']['code'] == 'workbook-conflict'


def test_portable_return_refusals(ws):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    other = imported(env, pid)['workbookId']
    copy1 = portable(env, pid, wid)
    assert preview(env, pid, other, copy1).status_code == 409
    assert preview(env, pid, wid, xlsx()).json()['detail']['code'] == 'workbook-binding-missing'

    def tamper(wb):
        from openpyxl.packaging.custom import StringProperty
        props = [p for p in wb.custom_doc_props.props if p.name != 'SC.BaseSnapshotSHA256']
        wb.custom_doc_props.props = props + [StringProperty(name='SC.BaseSnapshotSHA256', value='0' * 64)]
    assert preview(env, pid, wid, resave(copy1, tamper)).json()['detail']['code'] == 'workbook-binding-mismatch'
    assert req(env, 'POST', S + pid + '/workbooks/' + wid + '/portable-return/preview', who='intruder',
               json={'filename': 'r.xlsx', 'contentBase64': b64(copy1)}).status_code == 404


def test_csv_export_guards_formula_injection_and_keeps_precision(ws):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    r = req(env, 'GET', S + pid + '/workbooks/' + wid + '/export.csv?sheet=Observations&range=A1:H3')
    assert r.status_code == 200 and r.headers['x-csv-formula-injection-guarded'] == '1'
    rows = list(__import__('csv').reader(io.StringIO(r.content.decode())))
    assert rows[1] == ['007', '2', '2', '2026-03-01T00:00:00', 'CO₂ · ±0.5 °C', '', '0.3', '\'=HYPERLINK("http://x")']
    r = req(env, 'GET', S + pid + '/workbooks/' + wid + '/export.csv?sheet=Observations&range=A1:C2&delimiter=;&decimal=,')
    assert r.content.decode().split('\r\n')[1] == '007;2;2'


def test_typed_range_registers_a_dataset_revision_with_units_missing_and_lineage(ws):
    env, pid = ws
    wb = imported(env, pid)
    wid = wb['workbookId']
    base = {'revision': 1, 'sheet': 'Observations', 'range': 'A1:E6', 'header': True}
    bad = req(env, 'POST', S + pid + '/workbooks/' + wid + '/datasets/preview', json={
        **base, 'columns': [*COLUMNS[:2], {'name': 'removal', 'type': 'number'}, *COLUMNS[3:]]}).json()
    messages = [p['message'] for p in bad['problems']]
    assert any('need a unit' in m for m in messages) and any("'NA'" in m for m in messages)
    ok = req(env, 'POST', S + pid + '/workbooks/' + wid + '/datasets/preview', json={**base, 'columns': COLUMNS}).json()
    assert ok['errorCount'] == 0 and ok['sample'][0]['site_id'] == '007' and ok['sample'][4]['removal'] is None
    assert ok['sample'][2]['removal'] == 0 and ok['schema']['columnStats']['removal']['missing'] == 1
    register = {**base, 'columns': COLUMNS, 'name': 'SYNTHETIC removal by site',
                'rights': {'basis': 'synthetic', 'statement': 'Synthetic values created for testing.'}}
    r = req(env, 'POST', S + pid + '/workbooks/' + wid + '/datasets',
            json={**register, 'columns': [{**COLUMNS[0], 'type': 'number', 'unit': '1'}, *COLUMNS[1:]],
                  'expectedProjectRevision': prev(env, pid)})
    assert r.status_code == 422 and r.json()['detail']['code'] == 'dataset-mapping-problems'
    r = req(env, 'POST', S + pid + '/workbooks/' + wid + '/datasets', json={**register, 'expectedProjectRevision': prev(env, pid)})
    assert r.status_code == 201, r.text
    entry = r.json()['dataset']
    with env['factory']() as db:
        ds = get_dataset_revision(db, 'owner', entry['datasetId'], 1)
        assert ds.source_kind == 'artifact' and ds.artifact_sha256 == entry['artifactSha256']
        assert ds.lineage_json['originalSHA256'] == wb['revisions'][0]['original']['sha256']
        assert [c['unit'] for c in ds.schema_json['columns']] == ['', 't/ha', 't CO2/ha', '', '']
        from app import object_store
        records = __import__('json').loads(object_store.read_artifact_content(object_store.get_artifact(db, 'owner', ds.artifact_id)))
        assert [r['rate'] for r in records] == [2, 4, 6, 8, 10]
    again = req(env, 'POST', S + pid + '/workbooks/' + wid + '/datasets', json={**register, 'expectedProjectRevision': prev(env, pid)})
    assert again.status_code == 200 and again.json()['replayed'] is True
    listed = req(env, 'GET', S + pid).json()['workbooks'][0]
    assert listed['datasets'][0]['datasetRevision'] == 1 and listed['datasets'][0]['newerWorkbookRevision'] is None


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice not installed')
def test_libreoffice_calc_resave_without_edits_is_unchanged(ws, tmp_path):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    src = tmp_path / 'copy.xlsx'
    src.write_bytes(portable(env, pid, wid))
    out = tmp_path / 'out'
    subprocess.run(['soffice', '--headless', f'-env:UserInstallation=file://{tmp_path}/profile', '--convert-to',
                    'xlsx:Calc MS Excel 2007 XML', '--outdir', str(out), str(src)], check=True, timeout=180,
                   capture_output=True)
    review = preview(env, pid, wid, (out / 'copy.xlsx').read_bytes()).json()
    assert review.get('unchanged') is True, review
    assert review['changes']['formulaResultsRecalculated'] == 1   # Calc computed the formula; reported, not an edit


# AUTHOR-03: native ODS export and workbooks created from templates --------------------------------------------------

def test_new_workbook_from_template_is_versioned_like_an_import(ws):
    env, pid = ws
    t = req(env, 'GET', S.replace('/projects/', '/templates')).json()['templates']
    assert {x['id'] for x in t} == {'blank', 'observations'}
    r = req(env, 'POST', S + pid + '/new', json={'title': 'SYNTHETIC new sheet', 'template': 'observations',
                                                 'expectedProjectRevision': prev(env, pid)})
    assert r.status_code == 201, r.text
    wb = r.json()['workbook']
    assert wb['revisions'][0]['origin'] == 'template:observations' and wb['revisions'][0]['original']['sha256']
    snap = opened(env, pid, wb['workbookId'])['snapshot']
    assert [s['name'] for s in snap['sheets']] == ['Observations', 'Units', 'Notes']
    assert req(env, 'POST', S + pid + '/workbooks/' + wb['workbookId'] + '/edits', json={
        'edits': [{'sheet': 'Observations', 'cell': 'A2', 'type': 'string', 'value': '007'},
                  {'sheet': 'Observations', 'cell': 'C2', 'type': 'number', 'value': 2.5}],
        'expectedProjectRevision': prev(env, pid), 'expectedWorkbookRevision': 1}).status_code == 201
    assert req(env, 'POST', S + pid + '/new', json={'title': 'x', 'template': 'macro', 'expectedProjectRevision': prev(env, pid)}).status_code == 422


def test_ods_export_is_native_exact_and_reports_formula_dialects(ws):
    env, pid = ws
    wid = imported(env, pid, ods(), 'synthetic.ods')['workbookId']
    r = req(env, 'GET', S + pid + '/workbooks/' + wid + '/export.ods')
    assert r.status_code == 200 and r.headers['content-type'].startswith('application/vnd.oasis.opendocument.spreadsheet')
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.infolist()[0].filename == 'mimetype' and z.infolist()[0].compress_type == zipfile.ZIP_STORED
    back = wbk.snapshot(wbk.parse('x.ods', r.content)[1])
    assert wbk.diff(opened(env, pid, wid)['snapshot'], back)['cellsChanged'] == 0        # exact, formula kept
    xid = imported(env, pid)['workbookId']
    r = req(env, 'GET', S + pid + '/workbooks/' + xid + '/export.ods')
    assert 'formulas written as values (1)' in r.headers['x-workbook-export-notes']
    cells = wbk.parse('x.ods', r.content)[1][0]['cells']
    assert cells['A2'] == {'t': 's', 'v': '007'} and cells['H2'] == {'t': 's', 'v': '=HYPERLINK("http://x")'}
    assert req(env, 'GET', S + pid + '/workbooks/' + xid + '/export.ods', who='intruder').status_code == 404


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice not installed')
def test_libreoffice_reads_the_native_ods_without_value_changes(ws, tmp_path):
    env, pid = ws
    wid = imported(env, pid)['workbookId']
    src = tmp_path / 'copy.ods'
    src.write_bytes(req(env, 'GET', S + pid + '/workbooks/' + wid + '/export.ods').content)
    subprocess.run(['soffice', '--headless', f'-env:UserInstallation=file://{tmp_path}/profile', '--convert-to', 'xlsx',
                    '--outdir', str(tmp_path / 'out'), str(src)], check=True, timeout=180, capture_output=True)
    base = wbk.snapshot(wbk.parse('a.ods', src.read_bytes())[1])
    calc = wbk.snapshot(wbk.parse('b.xlsx', (tmp_path / 'out' / 'copy.xlsx').read_bytes())[1])
    assert wbk.diff(base, calc)['cellsChanged'] == 0


def test_the_same_workbook_content_can_live_in_two_projects(ws):
    """AUTHOR-06 staging finding: artifact ids were content-addressed per owner, not per project, so the same file,
    the same snapshot or the same template in a second project was refused with 409."""
    env, pid = ws
    import uuid
    other = create(env, key=str(uuid.uuid4()), title='Second synthetic project').json()['project']['projectId']
    raw = xlsx()
    a, b = imported(env, pid, raw), imported(env, other, raw)
    assert a['revisions'][0]['original']['sha256'] == b['revisions'][0]['original']['sha256']
    assert a['revisions'][0]['original']['artifactId'] != b['revisions'][0]['original']['artifactId']
    for p in (pid, other):
        r = req(env, 'POST', S + p + '/new', json={'title': 'SYNTHETIC observations', 'template': 'observations',
                                                   'expectedProjectRevision': prev(env, p)})
        assert r.status_code == 201, r.text
    # Each project reads only its own copies; the same content in one project is still stored once.
    assert opened(env, other, b['workbookId'])['snapshot'] == opened(env, pid, a['workbookId'])['snapshot']
    again = imported(env, pid, raw)
    assert again['revisions'][0]['original']['artifactId'] == a['revisions'][0]['original']['artifactId']
    with env['factory']() as db:
        from app import object_store
        art = object_store.get_artifact(db, 'owner', b['revisions'][0]['original']['artifactId'])
        assert art.project_id == other


def test_a_corrupted_workbook_package_is_refused_not_a_server_error(ws):
    env, pid = ws
    raw = xlsx()
    info = zipfile.ZipFile(io.BytesIO(raw)).getinfo('xl/worksheets/sheet1.xml')
    at = info.header_offset + 30 + len(info.filename) + len(info.extra) + info.compress_size // 2
    bad = bytearray(raw)
    bad[at] ^= 0xFF
    r = req(env, 'POST', S + pid + '/import', json={'title': 'T', 'filename': 'x.xlsx', 'contentBase64': b64(bytes(bad)),
                                                    'expectedProjectRevision': prev(env, pid)})
    assert r.status_code == 422, r.text


def _zip_encrypted_flag(raw):
    """Mark every member as (traditional PKWARE) encrypted: general-purpose flag bit 0 in local and central headers."""
    b = bytearray(raw)
    z = zipfile.ZipFile(io.BytesIO(raw))
    for info in z.infolist():
        b[info.header_offset + 6] |= 1
    i = 0
    while (i := b.find(b'PK\x01\x02', i)) != -1:
        b[i + 8] |= 1
        i += 4
    return bytes(b)


class _CountingZip(zipfile.ZipFile):
    opened = 0

    def open(self, *a, **kw):
        type(self).opened += 1
        return super().open(*a, **kw)


def test_encrypted_workbooks_are_refused_without_a_server_error(ws):
    env, pid = ws

    def post(raw, name='x.xlsx'):
        return req(env, 'POST', S + pid + '/import', json={'title': 'T', 'filename': name, 'contentBase64': b64(raw),
                                                           'expectedProjectRevision': prev(env, pid)})
    cfb = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\0' * 4096          # Excel "Encrypt with password" (OLE container)
    for raw, name in ((cfb, 'locked.xlsx'), (cfb, 'locked.csv'), (_zip_encrypted_flag(xlsx()), 'zipcrypt.xlsx')):
        r = post(raw, name)
        assert r.status_code == 422 and 'password' in r.text.lower(), (name, r.status_code, r.text)
    enc = io.BytesIO()
    with zipfile.ZipFile(enc, 'w') as z:                                # ODF package encryption (LibreOffice password)
        z.writestr('mimetype', b'application/vnd.oasis.opendocument.spreadsheet', compress_type=zipfile.ZIP_STORED)
        z.writestr('content.xml', bytes(range(256)) * 8)
        z.writestr('META-INF/manifest.xml', b'<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                   b'<manifest:file-entry manifest:full-path="content.xml"><manifest:encryption-data manifest:checksum="x"/>'
                   b'</manifest:file-entry></manifest:manifest>')
    r = post(enc.getvalue(), 'locked.ods')
    assert r.status_code == 422 and 'password' in r.text.lower(), r.text


def test_expansion_limits_are_enforced_before_any_part_is_decompressed(ws, monkeypatch):
    env, pid = ws
    from app import scientific_workbook as sw
    monkeypatch.setattr(sw, 'ZipFile', _CountingZip)
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', b'<Types/>')
        z.writestr('xl/worksheets/sheet1.xml', b'0' * (5 * 1024 * 1024))   # under the total cap, 1000:1 ratio
    _CountingZip.opened = 0
    r = req(env, 'POST', S + pid + '/import', json={'title': 'T', 'filename': 'b.xlsx', 'contentBase64': b64(bomb.getvalue()),
                                                    'expectedProjectRevision': prev(env, pid)})
    assert r.status_code == 413 and _CountingZip.opened == 0, (r.status_code, _CountingZip.opened)
