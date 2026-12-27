"""SC-AUTHOR-01 / AUTHOR-02A: bounded scientific workbooks in the existing Workspace project.

A workbook is an editable research artifact, not a dataset and not a spreadsheet engine:

* the uploaded XLSX/ODS/CSV bytes are kept unchanged as an immutable project artifact;
* each workbook revision is a cell snapshot (``sc-scientific-workbook-sheets/1.0``) stored as another immutable
  artifact; the project package only lists revisions (one registry object, like the citation collection);
* formulas are kept as formula text beside their cached value. Nothing is ever recalculated or executed here: a cached
  value is reported as cached, not as a verified result. Macros, external links and DTDs are refused or reported;
* a typed dataset snapshot is made only from an explicitly selected sheet range and column mapping (type, unit,
  missing-value tokens, role). Values are never silently coerced: a text value in a numeric column, a missing unit or
  an error cell is a reported problem. The snapshot is JSON records registered through the existing ``/v1/datasets``
  registry, so the existing compute runtimes can bind it by revision and hash;
* exports: XLSX (formulas restored, binding in custom properties for offline LibreOffice Calc editing) and CSV of one
  range (values only, spreadsheet formula injection neutralised). The reviewed return compares cells with the exact
  base revision, merges cell-level with a newer online revision only after review, and refuses tampered files.
"""

import csv
import hashlib
import io
import json
import math
import re
import zlib
from datetime import date, datetime, time
from typing import Any
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException

from .research_documents import _xml

SCHEMA = 'sc-scientific-workbook/1.0'
SNAPSHOT_SCHEMA = 'sc-scientific-workbook-sheets/1.0'
MAPPING_SCHEMA = 'sc-workbook-dataset-mapping/1.0'
REGISTRY_TYPE = 'scientific-workbook-registry'
PORTABLE_SCHEMA = 'sc-portable-workbook/1.0'
READER = 'sc-scientific-workbook-reader/1.0'
MAX_FILE = 10 * 1024 * 1024
MAX_UNCOMPRESSED = 60 * 1024 * 1024
MAX_MEMBERS = 1000
MAX_SHEETS = 20
MAX_ROWS = 5000
MAX_COLS = 200
MAX_CELLS = 200_000
MAX_TEXT = 4000
MAX_DATASET_ROWS = 20000
XLSX_MAIN = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'
ODS_MIME = b'application/vnd.oasis.opendocument.spreadsheet'
CSV_GUARD = ('=', '+', '-', '@', '\t', '\r')
TYPES = ('number', 'integer', 'string', 'date', 'boolean')
ROLES = ('raw', 'derived', 'identifier', 'time', 'spatial')
REF = re.compile(r'^([A-Z]{1,3})([1-9][0-9]{0,6})$')
RANGE = re.compile(r'^([A-Z]{1,3})([1-9][0-9]{0,6}):([A-Z]{1,3})([1-9][0-9]{0,6})$')


# Cell references --------------------------------------------------------------------------------------------------------

def col_letter(n: int) -> str:
    out = ''
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def ref(row: int, col: int) -> str:
    return f'{col_letter(col)}{row}'


def parse_ref(value: str) -> tuple[int, int]:
    m = REF.match(value or '')
    if not m:
        raise HTTPException(422, f'Not a cell reference: {value!r}.')
    return int(m.group(2)), col_number(m.group(1))


def parse_range(value: str) -> tuple[int, int, int, int]:
    m = RANGE.match((value or '').upper().replace('$', ''))
    if not m:
        raise HTTPException(422, 'A range looks like A1:D20.')
    r1, c1, r2, c2 = int(m.group(2)), col_number(m.group(1)), int(m.group(4)), col_number(m.group(3))
    if r2 < r1 or c2 < c1:
        raise HTTPException(422, 'The range must run from top-left to bottom-right.')
    return r1, c1, r2, c2


# Snapshot -------------------------------------------------------------------------------------------------------------

def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def sha256(raw: bytes | str) -> str:
    return hashlib.sha256(raw.encode() if isinstance(raw, str) else raw).hexdigest()


def _cell_value(value: Any) -> dict | None:
    """One stored cell. Blank cells are absent; an empty string is a text cell, distinct from blank and from zero."""
    if value is None:
        return None
    if isinstance(value, bool):
        return {'t': 'b', 'v': value}
    if isinstance(value, int):
        return {'t': 'n', 'v': value}
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return {'t': 'e', 'v': '#NUM!'}
        return {'t': 'n', 'v': value}
    if isinstance(value, datetime):
        return {'t': 'd', 'v': value.isoformat()}
    if isinstance(value, date):
        return {'t': 'd', 'v': value.isoformat()}
    if isinstance(value, time):
        return {'t': 'd', 'v': value.isoformat()}
    text = str(value)
    if text in ERRORS:
        return {'t': 'e', 'v': text}
    return {'t': 's', 'v': text[:MAX_TEXT]}


ERRORS = {'#NULL!', '#DIV/0!', '#VALUE!', '#REF!', '#NAME?', '#NUM!', '#N/A', '#GETTING_DATA', '#SPILL!', '#CALC!'}


class Report:
    def __init__(self):
        self.unsupported: dict[str, dict] = {}

    def flag(self, feature: str, detail: str, count: int = 1):
        entry = self.unsupported.setdefault(feature, {'feature': feature, 'count': 0, 'detail': detail})
        entry['count'] += count

    def items(self) -> list[dict]:
        return sorted(self.unsupported.values(), key=lambda x: x['feature'])


CFB_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'  # OLE container: Office "Encrypt with password" (or legacy .xls)
ENCRYPTED = ('The workbook is password-protected (encrypted); it is refused and nothing was read. Remove the password '
             '(or save an unprotected copy as XLSX or ODS) and import that.')


def _guard_package(raw: bytes) -> ZipFile:
    if len(raw) > MAX_FILE:
        raise HTTPException(413, 'The workbook exceeds the 10 MB limit.')
    if raw[:8] == CFB_MAGIC:
        raise HTTPException(422, ENCRYPTED)
    try:
        z = ZipFile(io.BytesIO(raw))
        infos = z.infolist()
    except BadZipFile:
        raise HTTPException(422, 'The file is not a valid XLSX or ODS package.') from None
    # Everything below up to the integrity check uses the central directory only: no part is decompressed until the
    # declared sizes, ratios, paths, macros and encryption flags have all been accepted.
    if len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
        raise HTTPException(413, 'The workbook package exceeds the expansion limits.')
    for info in infos:
        name = info.filename
        if info.flag_bits & 0x1:
            raise HTTPException(422, ENCRYPTED)
        if name.startswith('/') or '..' in name.split('/'):
            raise HTTPException(422, 'The workbook package contains an unsafe path.')
        if re.search(r'(^|/)vbaProject\.bin$|(^|/)Basic/|(^|/)activeX/', name, re.I):
            raise HTTPException(422, 'The workbook contains macros or ActiveX controls; it is refused and nothing was read.')
        if info.compress_size and info.file_size / max(info.compress_size, 1) > 200 and info.file_size > 1_000_000:
            raise HTTPException(413, 'The workbook package looks like a decompression bomb.')
    names = {i.filename: i for i in infos}
    manifest = names.get('META-INF/manifest.xml')
    if manifest is not None and manifest.file_size <= 1024 * 1024:  # bounded read of the ODF manifest only
        try:
            if b'encryption-data' in z.read('META-INF/manifest.xml'):
                raise HTTPException(422, ENCRYPTED)
        except (BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError):
            raise HTTPException(422, 'The workbook package is damaged (a part failed its integrity check). Nothing was read.') from None
    try:  # every part's CRC, within the limits above (a damaged part is refused, never half-read)
        damaged = z.testzip()
    except (BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError):
        damaged = True
    if damaged:
        raise HTTPException(422, 'The workbook package is damaged (a part failed its integrity check). Nothing was read.')
    for info in infos:
        name = info.filename
        if name.endswith('.xml') or name.endswith('.rels'):
            head = z.read(name)[:4096]
            if b'<!DOCTYPE' in head or b'<!ENTITY' in head:
                raise HTTPException(422, 'The workbook contains XML document type declarations; it is refused.')
    return z


def detect_format(filename: str, raw: bytes) -> str:
    name = filename.lower()
    if raw[:8] == CFB_MAGIC:
        raise HTTPException(422, ENCRYPTED)
    if name.endswith('.csv') or name.endswith('.tsv') or name.endswith('.txt'):
        return 'csv'
    if raw[:2] != b'PK':
        raise HTTPException(422, 'Workbooks are XLSX, ODS or CSV files.')
    z = _guard_package(raw)
    names = set(z.namelist())
    if 'mimetype' in names and z.read('mimetype').strip() == ODS_MIME:
        return 'ods'
    if '[Content_Types].xml' in names and XLSX_MAIN.encode() in z.read('[Content_Types].xml'):
        return 'xlsx'
    raise HTTPException(422, 'Only XLSX (not XLSM/XLSB), ODS and CSV workbooks are accepted.')


def _bounded(sheets: list[dict]) -> None:
    if len(sheets) > MAX_SHEETS:
        raise HTTPException(413, f'Workbooks are limited to {MAX_SHEETS} sheets.')
    if sum(len(s['cells']) for s in sheets) > MAX_CELLS:
        raise HTTPException(413, f'Workbooks are limited to {MAX_CELLS:,} non-empty cells; keep larger data as a dataset.')


def parse_xlsx(raw: bytes) -> tuple[list[dict], Report]:
    z = _guard_package(raw)
    report = Report()
    names = z.namelist()
    for prefix, feature, detail in (
            ('xl/externalLinks/', 'external links', 'Links to other workbooks are kept as cached values; they are never followed.'),
            ('xl/pivotTables/', 'pivot tables', 'Pivot tables are kept only in the original file.'),
            ('xl/charts/', 'charts', 'Charts are kept only in the original file; make scientific figures from a dataset.'),
            ('xl/comments', 'comments', 'Cell comments are kept only in the original file.'),
            ('xl/connections.xml', 'data connections', 'External data connections are never refreshed.'),
            ('xl/queryTables/', 'data connections', 'External data connections are never refreshed.')):
        count = sum(1 for n in names if n.startswith(prefix))
        if count:
            report.flag(feature, detail, count)
    from openpyxl import load_workbook
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
    formulas = load_workbook(io.BytesIO(raw), data_only=False, read_only=False, keep_links=False)
    values = load_workbook(io.BytesIO(raw), data_only=True, read_only=False, keep_links=False)
    if formulas.defined_names:
        report.flag('named ranges', 'Named ranges are kept as text in formulas; they are not resolved.', len(formulas.defined_names))
    sheets = []
    for ws in formulas.worksheets:
        vs = values[ws.title]
        if ws.max_row > MAX_ROWS or ws.max_column > MAX_COLS:
            raise HTTPException(413, f'Sheet {ws.title!r} exceeds {MAX_ROWS} rows or {MAX_COLS} columns.')
        if ws.sheet_state != 'visible':
            report.flag('hidden sheets', 'Hidden sheets are imported and shown; their hidden state is recorded.')
        if ws.merged_cells.ranges:
            report.flag('merged cells', 'Merged cells keep their value in the top-left cell.', len(ws.merged_cells.ranges))
        if ws.conditional_formatting:
            report.flag('conditional formatting', 'Conditional formatting is kept only in the original file.')
        if ws.data_validations and ws.data_validations.dataValidation:
            report.flag('data validation', 'Data validation rules are kept only in the original file.')
        cells = {}
        for row in ws.iter_rows():
            for c in row:
                if c.value is None:
                    continue
                cached = vs.cell(row=c.row, column=c.column).value
                if isinstance(c.value, (ArrayFormula, DataTableFormula)):
                    report.flag('array formulas', 'Array and data-table formulas are kept as text with their cached value; '
                                                  'they are not recalculated.')
                    stored = _cell_value(cached) or {'t': 'blank'}
                    stored['f'] = str(getattr(c.value, 'text', '') or '')
                    stored['fk'] = 'array'
                elif c.data_type == 'f':
                    stored = _cell_value(cached) or {'t': 'blank'}
                    stored['f'] = str(c.value)
                    if cached is None:
                        stored['cache'] = 'missing'
                    if re.search(r'\[\d+\]|https?://|WEBSERVICE|FILTERXML|IMPORT|RTD\(|CALL\(', str(c.value), re.I):
                        report.flag('external references in formulas', 'Formulas referring to other files or the web '
                                                                         'are kept as text and never evaluated.')
                else:
                    stored = _cell_value(c.value)
                    if stored is None:
                        continue
                if c.number_format and c.number_format != 'General':
                    stored['fmt'] = c.number_format[:60]
                cells[ref(c.row, c.column)] = stored
        sheets.append({'name': ws.title[:100], 'hidden': ws.sheet_state != 'visible', 'cells': cells})
    for ch in formulas.chartsheets:
        report.flag('chart sheets', 'Chart sheets are kept only in the original file.')
    _bounded(sheets)
    return sheets, report


ODS = {
    'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0',
    'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
    'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0',
}


def _o(ns: str, tag: str) -> str:
    return f'{{{ODS[ns]}}}{tag}'


def parse_ods(raw: bytes) -> tuple[list[dict], Report]:
    z = _guard_package(raw)
    report = Report()
    root = _xml(z.read('content.xml'))
    sheets = []
    for table in root.iter(_o('table', 'table')):
        name = table.get(_o('table', 'name')) or f'Sheet{len(sheets) + 1}'
        if table.find(_o('table', 'table-source')) is not None:
            report.flag('external links', 'Linked sheets are kept as cached values; they are never refreshed.')
        cells, r = {}, 0
        for row in table.iter(_o('table', 'table-row')):
            repeat = int(row.get(_o('table', 'number-rows-repeated')) or 1)
            parsed, c = {}, 0
            for cell in row:
                if cell.tag not in (_o('table', 'table-cell'), _o('table', 'covered-table-cell')):
                    continue
                span = int(cell.get(_o('table', 'number-columns-repeated')) or 1)
                stored = _ods_cell(cell, report)
                for k in range(span):
                    c += 1
                    if stored is not None:
                        if c > MAX_COLS:
                            raise HTTPException(413, f'Sheet {name!r} exceeds {MAX_COLS} columns.')
                        parsed[c] = dict(stored)
            if not parsed:
                r += repeat  # empty (often huge) trailing repeats are not cells
                continue
            for k in range(min(repeat, MAX_ROWS + 1)):
                r += 1
                if r > MAX_ROWS:
                    raise HTTPException(413, f'Sheet {name!r} exceeds {MAX_ROWS} rows.')
                for col, stored in parsed.items():
                    cells[ref(r, col)] = dict(stored)
        sheets.append({'name': name[:100], 'hidden': False, 'cells': cells})
    if b'office:annotation' in z.read('content.xml'):
        report.flag('comments', 'Cell comments are kept only in the original file.')
    _bounded(sheets)
    return sheets, report


def _ods_cell(cell, report: Report) -> dict | None:
    kind = cell.get(_o('office', 'value-type'))
    formula = cell.get(_o('table', 'formula'))
    text = '\n'.join(''.join(p.itertext()) for p in cell.iter(_o('text', 'p')))
    if cell.find(_o('office', 'annotation')) is not None:
        pass
    if kind in ('float', 'percentage', 'currency'):
        raw = cell.get(_o('office', 'value'))
        try:
            num = float(raw)
            stored = {'t': 'n', 'v': int(num) if num.is_integer() and 'e' not in raw.lower() and '.' not in raw else num}
        except (TypeError, ValueError):
            stored = {'t': 's', 'v': text}
    elif kind == 'date':
        stored = {'t': 'd', 'v': cell.get(_o('office', 'date-value')) or text}
    elif kind == 'time':
        stored = {'t': 'd', 'v': cell.get(_o('office', 'time-value')) or text}
    elif kind == 'boolean':
        stored = {'t': 'b', 'v': (cell.get(_o('office', 'boolean-value')) or '').lower() == 'true'}
    elif kind == 'string':
        stored = {'t': 's', 'v': text[:MAX_TEXT]}
    elif text and text in ERRORS:
        stored = {'t': 'e', 'v': text}
    elif formula:
        stored = {'t': 'blank'}
    else:
        return None
    if formula:
        stored['f'] = formula
        stored['fk'] = 'opendocument'
        if re.search(r"'file:|https?://|WEBSERVICE", formula, re.I):
            report.flag('external references in formulas', 'Formulas referring to other files or the web are kept as '
                                                             'text and never evaluated.')
    return stored


def parse_csv(raw: bytes, encoding: str = 'utf-8', delimiter: str = ',') -> tuple[list[dict], Report]:
    """One sheet of text cells. Types are assigned only by an explicit dataset mapping, never guessed here; text that
    starts with '=' stays text (CSV has no formulas)."""
    if len(raw) > MAX_FILE:
        raise HTTPException(413, 'The CSV file exceeds the 10 MB limit.')
    if encoding not in ('utf-8', 'utf-8-sig', 'latin-1', 'cp1252', 'utf-16'):
        raise HTTPException(422, 'Unsupported CSV encoding.')
    if delimiter not in (',', ';', '\t', '|'):
        raise HTTPException(422, 'Unsupported CSV delimiter.')
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        raise HTTPException(422, f'The CSV file is not valid {encoding}; choose its encoding explicitly.') from None
    report = Report()
    cells = {}
    rows = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter)
    for r, row in enumerate(rows, 1):
        if r > MAX_ROWS:
            raise HTTPException(413, f'CSV files are limited to {MAX_ROWS} rows; keep larger data as a dataset.')
        if len(row) > MAX_COLS:
            raise HTTPException(413, f'CSV files are limited to {MAX_COLS} columns.')
        for c, value in enumerate(row, 1):
            if value != '':
                cells[ref(r, c)] = {'t': 's', 'v': value[:MAX_TEXT]}
                if value[:1] in ('=', '+', '@'):
                    report.flag('formula-like text', 'Text starting with =, + or @ is kept as text; CSV never carries '
                                                     'formulas and nothing is evaluated.')
    sheets = [{'name': 'Sheet1', 'hidden': False, 'cells': cells}]
    _bounded(sheets)
    return sheets, report


def parse(filename: str, raw: bytes, csv_options: dict | None = None) -> tuple[str, list[dict], Report]:
    fmt = detect_format(filename, raw)
    if fmt == 'xlsx':
        sheets, report = parse_xlsx(raw)
    elif fmt == 'ods':
        sheets, report = parse_ods(raw)
    else:
        opts = csv_options or {}
        sheets, report = parse_csv(raw, opts.get('encoding') or 'utf-8', opts.get('delimiter') or ',')
    names = [s['name'] for s in sheets]
    if len(set(names)) != len(names):
        raise HTTPException(422, 'Sheet names must be unique.')
    return fmt, sheets, report


def snapshot(sheets: list[dict]) -> dict:
    return {'schema': SNAPSHOT_SCHEMA, 'sheets': sheets}


def summary(snap: dict) -> dict:
    cells = [c for s in snap['sheets'] for c in s['cells'].values()]
    return {'sheets': [s['name'] for s in snap['sheets']], 'cells': len(cells),
            'formulas': sum(1 for c in cells if 'f' in c),
            'formulasWithoutCachedValue': sum(1 for c in cells if c.get('cache') == 'missing')}


# Exports ----------------------------------------------------------------------------------------------------------------

def _xl_value(cell: dict):
    t, v = cell.get('t'), cell.get('v')
    if t == 'd' and isinstance(v, str):
        try:
            return datetime.fromisoformat(v) if 'T' in v or ' ' in v else date.fromisoformat(v)
        except ValueError:
            return v
    return None if t == 'blank' else v


def write_xlsx(snap: dict, binding: dict[str, str] | None = None) -> tuple[bytes, list[dict]]:
    """XLSX for LibreOffice Calc/Excel. Formulas from XLSX go back as formulas (Calc recalculates them when the owner
    opens the file); OpenDocument formulas are written as their cached values and reported."""
    from openpyxl import Workbook
    from openpyxl.packaging.custom import StringProperty
    wb = Workbook()
    wb.remove(wb.active)
    report = Report()
    for sheet in snap['sheets']:
        ws = wb.create_sheet(sheet['name'][:31])
        if sheet.get('hidden'):
            ws.sheet_state = 'hidden'
        for key, cell in sheet['cells'].items():
            row, col = parse_ref(key)
            target = ws.cell(row=row, column=col)
            if 'f' in cell and cell.get('fk') not in ('opendocument', 'array'):
                target.value = cell['f'] if cell['f'].startswith('=') else '=' + cell['f']
            else:
                if 'f' in cell:
                    report.flag('formulas written as values', 'OpenDocument and array formulas are written as their '
                                                              'cached values in XLSX.')
                target.value = _xl_value(cell)
                if cell.get('t') == 's' and target.data_type == 'f':
                    target.data_type = 's'  # text that looks like a formula stays text
            if cell.get('fmt'):
                target.number_format = cell['fmt']
            v = cell.get('v')
            if isinstance(v, float) and float(f'{v:.16g}') != v:
                report.flag('precision beyond 16 digits', 'Spreadsheet files hold 15-16 significant digits; the exact '
                                                         'value stays in the workbook revision, CSV and datasets.')
    for k, v in (binding or {}).items():
        wb.custom_doc_props.append(StringProperty(name='SC.' + k, value=v))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), report.items()


def _xml_text(value: str) -> str:
    return (value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;'))


def write_ods(snap: dict) -> tuple[bytes, list[dict]]:
    """OpenDocument spreadsheet written natively (no office suite on the server). Typed values are exact; OpenDocument
    formulas go back as formulas; XLSX formulas are written as their cached values and reported, because translating
    spreadsheet formula dialects is not attempted. This is an exchange copy: offline edits return as XLSX."""
    report = Report()
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2"')
    body = []
    for sheet in snap['sheets']:
        cells = {parse_ref(k): v for k, v in sheet['cells'].items()}
        max_r = max([r for r, _ in cells] or [1])
        max_c = max([c for _, c in cells] or [1])
        attrs = ' table:display="false"' if sheet.get('hidden') else ''
        out = [f'<table:table table:name="{_xml_text(sheet["name"])}"{attrs}>'
               f'<table:table-column table:number-columns-repeated="{max_c}"/>']
        for r in range(1, max_r + 1):
            row = []
            for c in range(1, max_c + 1):
                cell = cells.get((r, c))
                if cell is None:
                    row.append('<table:table-cell/>')
                    continue
                formula = ''
                if 'f' in cell:
                    if cell.get('fk') == 'opendocument':
                        formula = f' table:formula="{_xml_text(cell["f"])}"'
                    else:
                        report.flag('formulas written as values', 'XLSX formulas are written as their cached values in '
                                                                  'ODS; use the XLSX copy to keep formulas.')
                t, v = cell.get('t'), cell.get('v')
                if t == 'n':
                    num = repr(v) if isinstance(v, float) else str(v)
                    row.append(f'<table:table-cell office:value-type="float" office:value="{num}"{formula}>'
                               f'<text:p>{num}</text:p></table:table-cell>')
                elif t == 'b':
                    word = 'true' if v else 'false'
                    row.append(f'<table:table-cell office:value-type="boolean" office:boolean-value="{word}"{formula}>'
                               f'<text:p>{word.upper()}</text:p></table:table-cell>')
                elif t == 'd':
                    row.append(f'<table:table-cell office:value-type="date" office:date-value="{_xml_text(str(v))}"{formula}>'
                               f'<text:p>{_xml_text(str(v))}</text:p></table:table-cell>')
                elif t == 'blank':
                    row.append(f'<table:table-cell{formula}/>')
                else:  # text and spreadsheet error text: always a string cell, never a formula
                    row.append(f'<table:table-cell office:value-type="string"{formula}>'
                               f'<text:p>{_xml_text(str(v))}</text:p></table:table-cell>')
            out.append('<table:table-row>' + ''.join(row) + '</table:table-row>')
        out.append('</table:table>')
        body.append(''.join(out))
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {ns} office:version="1.3">'
               f'<office:body><office:spreadsheet>{"".join(body)}</office:spreadsheet></office:body>'
               '</office:document-content>')
    manifest = ('<?xml version="1.0" encoding="UTF-8"?><manifest:manifest '
                'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">'
                '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '</manifest:manifest>')
    import zipfile as _zf
    buf = io.BytesIO()
    with _zf.ZipFile(buf, 'w') as z:
        info = _zf.ZipInfo('mimetype', date_time=(2026, 1, 1, 0, 0, 0))
        z.writestr(info, ODS_MIME, compress_type=_zf.ZIP_STORED)  # first and uncompressed, as OpenDocument requires
        for name, data in (('content.xml', content), ('META-INF/manifest.xml', manifest)):
            z.writestr(_zf.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data.encode('utf-8'), compress_type=_zf.ZIP_DEFLATED)
    return buf.getvalue(), report.items()


TEMPLATES = {
    'blank': {'label': 'Blank workbook', 'sheets': [{'name': 'Sheet1', 'hidden': False, 'cells': {}}]},
    'observations': {'label': 'Field observations (data + units + notes)', 'sheets': [
        {'name': 'Observations', 'hidden': False, 'cells': {
            'A1': {'t': 's', 'v': 'sample_id'}, 'B1': {'t': 's', 'v': 'sampled_on'}, 'C1': {'t': 's', 'v': 'value'},
            'D1': {'t': 's', 'v': 'uncertainty'}, 'E1': {'t': 's', 'v': 'method'}, 'F1': {'t': 's', 'v': 'notes'}}},
        {'name': 'Units', 'hidden': False, 'cells': {
            'A1': {'t': 's', 'v': 'column'}, 'B1': {'t': 's', 'v': 'unit'}, 'C1': {'t': 's', 'v': 'missing_tokens'},
            'D1': {'t': 's', 'v': 'description'},
            'A2': {'t': 's', 'v': 'sample_id'}, 'B2': {'t': 's', 'v': 'identifier (text)'},
            'A3': {'t': 's', 'v': 'sampled_on'}, 'B3': {'t': 's', 'v': 'date'},
            'A4': {'t': 's', 'v': 'value'}, 'B4': {'t': 's', 'v': ''}, 'C4': {'t': 's', 'v': 'NA'},
            'A5': {'t': 's', 'v': 'uncertainty'}, 'B5': {'t': 's', 'v': 'same unit as value (1 SD)'}}},
        {'name': 'Notes', 'hidden': False, 'cells': {
            'A1': {'t': 's', 'v': 'Provenance, instruments, protocol and any exclusions. Keep identifiers as text.'}}}]},
}


def range_rows(sheet: dict, rng: str | None) -> list[list[dict | None]]:
    cells = sheet['cells']
    if rng:
        r1, c1, r2, c2 = parse_range(rng)
    else:
        keys = [parse_ref(k) for k in cells] or [(1, 1)]
        r1, c1, r2, c2 = 1, 1, max(k[0] for k in keys), max(k[1] for k in keys)
    if (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_CELLS:
        raise HTTPException(413, 'The range is too large.')
    return [[cells.get(ref(r, c)) for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]


def _text(cell: dict | None, decimal: str = '.') -> str:
    if not cell or cell.get('t') == 'blank':
        return ''
    v = cell.get('v')
    if cell['t'] == 'n':
        out = repr(v) if isinstance(v, float) else str(v)
        return out.replace('.', decimal) if decimal != '.' else out
    if cell['t'] == 'b':
        return 'TRUE' if v else 'FALSE'
    return str(v)


def write_csv(sheet: dict, rng: str | None, delimiter: str = ',', decimal: str = '.') -> tuple[bytes, dict]:
    """One table as values (formula cells give their cached value). Text that a spreadsheet would execute is prefixed
    with an apostrophe, and the count is reported; numbers keep full precision."""
    if delimiter not in (',', ';', '\t') or decimal not in ('.', ','):
        raise HTTPException(422, 'Unsupported CSV delimiter or decimal separator.')
    if delimiter == decimal:
        raise HTTPException(422, 'The delimiter and the decimal separator must differ.')
    buf, guarded, formulas = io.StringIO(), 0, 0
    w = csv.writer(buf, delimiter=delimiter, lineterminator='\r\n')
    for row in range_rows(sheet, rng):
        out = []
        for cell in row:
            value = _text(cell, decimal)
            if cell and 'f' in cell:
                formulas += 1
            if cell and cell.get('t') in ('s', 'e') and value.startswith(CSV_GUARD):
                value, guarded = "'" + value, guarded + 1
            out.append(value)
        w.writerow(out)
    return buf.getvalue().encode('utf-8'), {'formulaInjectionGuarded': guarded, 'formulaCellsAsCachedValues': formulas,
                                            'note': 'CSV holds one table of values; other sheets, formulas and styles are '
                                                    'not carried.'}


# Comparison and merge -----------------------------------------------------------------------------------------------------

def _cmp(cell: dict | None) -> tuple | None:
    """Cells compare at spreadsheet precision (15 significant digits): an exported 17-digit value that comes back
    rounded is not an edit, and the saved revision keeps the exact stored value."""
    if cell is None:
        return None
    v = cell.get('v')
    if isinstance(v, float):
        v = float(f'{v:.15g}')
    return (cell.get('t'), v, cell.get('f'))


def diff(base: dict, other: dict, limit: int = 500) -> dict:
    a = {s['name']: s for s in base['sheets']}
    b = {s['name']: s for s in other['sheets']}
    changes, total, recalculated = [], 0, 0
    for name in [n for n in b if n in a]:
        keys = set(a[name]['cells']) | set(b[name]['cells'])
        for key in sorted(keys, key=lambda k: (parse_ref(k)[0], parse_ref(k)[1])):
            before, after = a[name]['cells'].get(key), b[name]['cells'].get(key)
            if _cmp(before) == _cmp(after):
                continue
            if before and after and before.get('f') and before.get('f') == after.get('f'):
                recalculated += 1  # same formula, new cached result from Calc: reported, not an edit
                continue
            if True:
                total += 1
                if len(changes) < limit:
                    changes.append({'sheet': name, 'cell': key, 'before': _show(before), 'after': _show(after),
                                    'formulaChanged': (before or {}).get('f') != (after or {}).get('f')})
    return {'cells': changes, 'cellsChanged': total, 'formulaResultsRecalculated': recalculated, 'sheetsAdded': [n for n in b if n not in a],
            'sheetsRemoved': [n for n in a if n not in b], 'truncated': total > len(changes)}


def _show(cell: dict | None) -> str:
    if cell is None:
        return '(blank)'
    value = _text(cell)
    return (cell['f'] + ' → ' + value) if 'f' in cell else value


def merge3(base: dict, head: dict, returned: dict) -> tuple[dict | None, list[dict]]:
    """Cell-level three-way merge; sheet additions/removals on either side are conflicts unless identical."""
    names = lambda s: [x['name'] for x in s['sheets']]
    if names(head) != names(base) or names(returned) != names(base):
        if names(head) != names(returned):
            return None, [{'sheet': '*', 'cell': '*', 'online': ', '.join(names(head)), 'returned': ', '.join(names(returned))}]
    out, conflicts = json.loads(canonical(head)), []
    by = lambda s: {x['name']: x for x in s['sheets']}
    b, h, r, o = by(base), by(head), by(returned), by(out)
    for name in r:
        if name not in b:
            continue
        keys = set(b[name]['cells']) | set(h.get(name, {'cells': {}})['cells']) | set(r[name]['cells'])
        for key in keys:
            vb, vh, vr = b[name]['cells'].get(key), h[name]['cells'].get(key), r[name]['cells'].get(key)
            if _cmp(vr) == _cmp(vb) or _cmp(vr) == _cmp(vh):
                continue
            if _cmp(vh) != _cmp(vb):
                conflicts.append({'sheet': name, 'cell': key, 'online': _show(vh), 'returned': _show(vr)})
                continue
            if vr is None:
                o[name]['cells'].pop(key, None)
            else:
                o[name]['cells'][key] = vr
    return (None, conflicts) if conflicts else (out, [])


# Typed dataset mapping -----------------------------------------------------------------------------------------------------

def map_range(snap: dict, sheet_name: str, rng: str, header: bool, columns: list[dict]) -> dict:
    """Explicit sheet range -> typed records. Returns records, schema and problems (errors block registration)."""
    sheet = next((s for s in snap['sheets'] if s['name'] == sheet_name), None)
    if sheet is None:
        raise HTTPException(404, 'Sheet not found in this workbook revision.')
    rows = range_rows(sheet, rng)
    if header:
        names = [_text(c).strip() for c in rows[0]]
        rows = rows[1:]
    else:
        names = [f'column_{i + 1}' for i in range(len(rows[0]) if rows else 0)]
    if len(rows) > MAX_DATASET_ROWS:
        raise HTTPException(413, f'Dataset snapshots from workbooks are limited to {MAX_DATASET_ROWS} rows.')
    if len(columns) != len(names):
        raise HTTPException(422, {'message': f'Map every column of the range ({len(names)} columns).', 'columns': names})
    problems, specs = [], []
    for i, (name, spec) in enumerate(zip(names, columns)):
        field = (spec.get('name') or name or f'column_{i + 1}').strip()
        kind, unit = spec.get('type'), (spec.get('unit') or '').strip()
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', field):
            problems.append({'severity': 'error', 'column': field, 'message': 'Column names are letters, digits and _ '
                                                                              '(start with a letter); rename it in the mapping.'})
        if kind not in TYPES:
            problems.append({'severity': 'error', 'column': field, 'message': 'Choose a column type.'})
        if spec.get('role', 'raw') not in ROLES:
            problems.append({'severity': 'error', 'column': field, 'message': 'Unknown column role.'})
        if kind in ('number', 'integer') and not unit:
            problems.append({'severity': 'error', 'column': field, 'message': 'Numeric columns need a unit (use 1 for '
                                                                              'dimensionless values).'})
        specs.append({'name': field, 'sourceHeader': name, 'type': kind, 'unit': unit, 'role': spec.get('role', 'raw'),
                      'missing': [str(x) for x in (spec.get('missing') or [])][:10],
                      'description': (spec.get('description') or '')[:300]})
    if len({s['name'] for s in specs}) != len(specs):
        problems.append({'severity': 'error', 'column': '*', 'message': 'Column names must be unique.'})
    records, counts = [], {s['name']: {'missing': 0, 'cachedFormula': 0} for s in specs}
    r1, c1, _, _ = parse_range(rng)
    first = r1 + (1 if header else 0)
    for n, row in enumerate(rows):
        rec = {}
        for c, (cell, spec) in enumerate(zip(row, specs)):
            where = ref(first + n, c1 + c)
            value, issue = _coerce(cell, spec)
            if cell and 'f' in cell:
                counts[spec['name']]['cachedFormula'] += 1
            if value is None and issue is None:
                counts[spec['name']]['missing'] += 1
            if issue:
                problems.append({'severity': 'error', 'column': spec['name'], 'cell': where, 'message': issue})
            rec[spec['name']] = value
        records.append(rec)
    if any(v['cachedFormula'] for v in counts.values()):
        problems.append({'severity': 'warning', 'column': '*', 'message': 'Some values are cached formula results. They '
                         'were not recalculated here; recalculate in Calc and return the workbook if they may be stale.'})
    errors = [p for p in problems if p['severity'] == 'error']
    schema = {'schema': MAPPING_SCHEMA, 'sheet': sheet_name, 'range': rng.upper(), 'header': header,
              'columns': specs, 'rowCount': len(records), 'columnStats': counts,
              'missingPolicy': 'Blank cells and the declared tokens become null; zero stays zero; no imputation.'}
    return {'records': records, 'schema': schema, 'problems': problems[:500], 'errorCount': len(errors),
            'recordsSha256': sha256(canonical(records))}


def _coerce(cell: dict | None, spec: dict) -> tuple[Any, str | None]:
    if cell is None or cell.get('t') == 'blank':
        return None, None
    t, v = cell['t'], cell.get('v')
    if t == 's' and (v.strip() in spec['missing'] or v.strip() == ''):
        return None, None
    if t == 'e':
        return None, f'Spreadsheet error {v}.'
    kind = spec['type']
    if kind == 'string':
        if t == 'n' and spec['role'] == 'identifier':
            return None, f'Identifier stored as a number ({_text(cell)}); leading zeros may already be lost. Store it as text.'
        return _text(cell), None
    if kind in ('number', 'integer'):
        if t != 'n':
            return None, f'Text {str(v)[:40]!r} in a numeric column (not converted; declare it as a missing token or fix it).'
        if kind == 'integer' and not float(v).is_integer():
            return None, f'{v!r} is not an integer.'
        return (int(v) if kind == 'integer' else v), None
    if kind == 'date':
        if t != 'd':
            return None, f'{str(v)[:40]!r} is not a date cell (text is not parsed as a date).'
        return v, None
    if kind == 'boolean':
        if t != 'b':
            return None, f'{str(v)[:40]!r} is not a TRUE/FALSE cell.'
        return v, None
    return None, 'Unknown type.'


# Portable return -------------------------------------------------------------------------------------------------------------

def read_binding(raw: bytes) -> dict[str, str] | None:
    try:
        z = ZipFile(io.BytesIO(raw))
        if 'docProps/custom.xml' not in z.namelist():
            return None
        root = _xml(z.read('docProps/custom.xml'))
    except Exception:  # noqa: BLE001
        return None
    found = {}
    for prop in root:
        name = prop.get('name') or ''
        if name.startswith('SC.'):
            found[name[3:]] = ''.join(prop.itertext()).strip()
    return found or None


def read_registry(package: dict) -> dict:
    """The project's workbook registry (read-only view for other Studio modules)."""
    for obj in package.get('project', {}).get('objects', []):
        if isinstance(obj, dict) and obj.get('type') == REGISTRY_TYPE and (obj.get('registry') or {}).get('schema') == SCHEMA:
            return obj['registry']
    return {'schema': SCHEMA, 'workbooks': []}


# Routes (mounted under the Studio's /publication prefix; Studio identity, owner and project gates) ---------------------------

def build_router(deps: dict) -> 'APIRouter':
    """``deps``: subject, write, project, locked_project, store, session, headers."""
    import base64
    from copy import deepcopy
    from datetime import timezone
    from typing import Literal
    from uuid import uuid4

    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse, Response
    from pydantic import BaseModel, ConfigDict, Field

    from . import object_store
    from .registry import get_dataset, store_dataset
    from .schemas import ArtifactStoreRequest, DatasetStoreRequest

    router = APIRouter(prefix='/workbooks', tags=['Scientific workbooks'])
    H = deps['headers']
    B64 = (MAX_FILE * 4) // 3 + 8

    class CsvOptions(BaseModel):
        model_config = ConfigDict(extra='forbid')
        encoding: Literal['utf-8', 'utf-8-sig', 'latin-1', 'cp1252', 'utf-16'] = 'utf-8'
        delimiter: Literal[',', ';', '\t', '|'] = ','

    class Import(BaseModel):
        model_config = ConfigDict(extra='forbid')
        title: str = Field(min_length=1, max_length=200)
        filename: str = Field(min_length=1, max_length=200)
        contentBase64: str = Field(min_length=4, max_length=B64)
        csv: CsvOptions | None = None
        expectedProjectRevision: int = Field(ge=1)

    class Edit(BaseModel):
        model_config = ConfigDict(extra='forbid')
        sheet: str = Field(min_length=1, max_length=100)
        cell: str = Field(pattern=r'^[A-Z]{1,3}[1-9][0-9]{0,6}$')
        type: Literal['number', 'string', 'boolean', 'blank']
        value: float | int | str | bool | None = None
        replaceFormula: bool = False

    class Edits(BaseModel):
        model_config = ConfigDict(extra='forbid')
        edits: list[Edit] = Field(min_length=1, max_length=2000)
        expectedProjectRevision: int = Field(ge=1)
        expectedWorkbookRevision: int = Field(ge=1)

    class Returned(BaseModel):
        model_config = ConfigDict(extra='forbid')
        filename: str = Field(min_length=1, max_length=200)
        contentBase64: str = Field(min_length=4, max_length=B64)

    class ReturnSave(Returned):
        expectedProjectRevision: int = Field(ge=1)
        expectedWorkbookRevision: int = Field(ge=1)
        changesSHA256: str = Field(pattern=r'^[a-f0-9]{64}$')
        mergeOntoNewer: bool = False

    class Column(BaseModel):
        model_config = ConfigDict(extra='forbid')
        name: str = Field(default='', max_length=64)
        type: Literal['number', 'integer', 'string', 'date', 'boolean']
        unit: str = Field(default='', max_length=60)
        role: Literal['raw', 'derived', 'identifier', 'time', 'spatial'] = 'raw'
        missing: list[str] = Field(default_factory=list, max_length=10)
        description: str = Field(default='', max_length=300)

    class Rights(BaseModel):
        model_config = ConfigDict(extra='forbid')
        basis: Literal['synthetic', 'author-owned', 'licensed', 'public-domain', 'other']
        statement: str = Field(min_length=10, max_length=1000)

    class Mapping(BaseModel):
        model_config = ConfigDict(extra='forbid')
        revision: int = Field(ge=1)
        sheet: str = Field(min_length=1, max_length=100)
        range: str = Field(min_length=5, max_length=20)
        header: bool = True
        columns: list[Column] = Field(min_length=1, max_length=MAX_COLS)

    class Register(Mapping):
        name: str = Field(min_length=3, max_length=200)
        description: str = Field(default='', max_length=2000)
        rights: Rights
        expectedProjectRevision: int = Field(ge=1)

    def now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def registry_of(package: dict) -> dict:
        for obj in package.get('project', {}).get('objects', []):
            if isinstance(obj, dict) and obj.get('type') == REGISTRY_TYPE and (obj.get('registry') or {}).get('schema') == SCHEMA:
                return deepcopy(obj['registry'])
        return {'schema': SCHEMA, 'workbooks': []}

    def save_registry(db, owner, row, reg, operation):
        project = deepcopy(row.package['project'])
        project['objects'] = [o for o in project.get('objects', []) if not (isinstance(o, dict) and o.get('type') == REGISTRY_TYPE)]
        project['objects'].append({'id': REGISTRY_TYPE, 'type': REGISTRY_TYPE, 'registry': reg})
        return deps['store'](db, owner, row, project, operation)

    def find(reg, workbook_id):
        wb = next((w for w in reg['workbooks'] if w['workbookId'] == workbook_id), None)
        if wb is None:
            raise HTTPException(404, 'Workbook not found in this project.')
        return wb

    def revision_of(wb, revision):
        rev = wb['revisions'][-1] if revision is None else next((r for r in wb['revisions'] if r['revision'] == revision), None)
        if rev is None:
            raise HTTPException(404, 'Workbook revision not found.')
        return rev

    def put(db, owner, project_id, prefix, filename, media, raw, meta):
        digest = sha256(raw)
        # Scoped to the project: the same file, snapshot or template in two of the owner's projects are two
        # artifacts (each project reads only its own); within one project identical content is stored once.
        artifact_id = f'{prefix}-{sha256(project_id + "|" + digest)[:40]}'
        existing = object_store.get_artifact(db, owner, artifact_id)
        if existing is not None:
            if existing.project_id != project_id or existing.sha256 != digest:
                raise HTTPException(409, 'A different file already uses this workbook artifact identifier.')
        else:
            object_store.store_artifact(db, owner, ArtifactStoreRequest.model_validate({
                'schema': 'sc-workspace-artifact-store/1.0', 'artifactId': artifact_id, 'projectId': project_id,
                'filename': re.sub(r'[^A-Za-z0-9 ._()-]', '_', filename)[:200] or 'workbook', 'mediaType': media,
                'contentBase64': base64.b64encode(raw).decode('ascii'), 'expectedRevision': 0,
                'metadata': {**meta, 'immutable': True}}))
        return {'artifactId': artifact_id, 'sha256': digest, 'bytes': len(raw), 'filename': filename[:200]}

    def load(db, owner, project_id, rev) -> dict:
        art = object_store.get_artifact(db, owner, rev['snapshot']['artifactId'])
        if art is None or art.project_id != project_id:
            raise HTTPException(404, 'Workbook snapshot not found in this project.')
        raw = object_store.read_artifact_content(art)
        if sha256(raw) != rev['snapshot']['sha256']:
            raise HTTPException(409, 'Workbook snapshot integrity check failed.')
        return json.loads(raw)

    def put_snapshot(db, owner, project_id, snap):
        return put(db, owner, project_id, 'workbook-snapshot', 'workbook-snapshot.json', 'application/json',
                   canonical(snap), {'kind': 'scientific-workbook-snapshot', 'schema': SNAPSHOT_SCHEMA})

    def decode(text: str) -> bytes:
        try:
            raw = base64.b64decode(text, validate=True)
        except Exception:
            raise HTTPException(422, 'The file is not valid base64.') from None
        if len(raw) > MAX_FILE:
            raise HTTPException(413, 'The file exceeds the 10 MB workbook limit.')
        return raw

    def public(wb, reg_rev=None):
        latest = wb['revisions'][-1]['revision']
        return {**{k: v for k, v in wb.items() if k != 'datasets'}, 'latestRevision': latest,
                'datasets': [{**d, 'newerWorkbookRevision': latest if latest > d['workbookRevision'] else None}
                             for d in wb.get('datasets', [])]}

    @router.get('/projects/{project_id}')
    def list_workbooks(project_id: str, request: Request):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            reg = registry_of(row.package)
            return JSONResponse({'workbooks': [public(w) for w in reg['workbooks']], 'projectRevision': row.revision,
                                 'limits': {'bytes': MAX_FILE, 'sheets': MAX_SHEETS, 'rows': MAX_ROWS, 'columns': MAX_COLS,
                                            'cells': MAX_CELLS}}, headers=H)

    @router.post('/projects/{project_id}/import', status_code=201)
    def import_workbook(project_id: str, body: Import, request: Request):
        owner = deps['subject'](request); deps['write'](request)
        raw = decode(body.contentBase64)
        fmt, sheets, report = parse(body.filename, raw, body.csv.model_dump() if body.csv else None)
        snap = snapshot(sheets)
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before importing.')
            reg = registry_of(row.package)
            media = {'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     'ods': 'application/vnd.oasis.opendocument.spreadsheet', 'csv': 'text/csv'}[fmt]
            original = put(db, owner, project_id, 'workbook-original', body.filename, media, raw,
                           {'kind': 'scientific-workbook-original', 'format': fmt})
            stored = put_snapshot(db, owner, project_id, snap)
            wb = {'workbookId': 'workbook-' + uuid4().hex, 'title': body.title.strip(), 'createdAt': now(),
                  'revisions': [{'revision': 1, 'createdAt': now(), 'origin': 'import', 'parentRevision': None,
                                 'format': fmt, 'original': original, 'snapshot': stored, 'summary': summary(snap),
                                 'unsupported': report.items(), 'reader': READER,
                                 **({'csv': body.csv.model_dump()} if body.csv else {})}],
                  'datasets': []}
            reg['workbooks'].append(wb)
            updated = save_registry(db, owner, row, reg, 'workbook-import-' + uuid4().hex)
            return JSONResponse({'workbook': public(wb), 'projectRevision': updated.revision}, status_code=201, headers=H)

    class New(BaseModel):
        model_config = ConfigDict(extra='forbid')
        title: str = Field(min_length=1, max_length=200)
        template: Literal['blank', 'observations'] = 'blank'
        expectedProjectRevision: int = Field(ge=1)

    @router.get('/templates')
    def templates(request: Request):
        deps['subject'](request)
        return JSONResponse({'templates': [{'id': k, 'label': v['label'], 'sheets': [s['name'] for s in v['sheets']]}
                                           for k, v in TEMPLATES.items()]}, headers=H)

    @router.post('/projects/{project_id}/new', status_code=201)
    def new_workbook(project_id: str, body: New, request: Request):
        """A workbook created in the Studio from a built-in template. Its generated XLSX is kept as the original."""
        owner = deps['subject'](request); deps['write'](request)
        snap = snapshot(json.loads(json.dumps(TEMPLATES[body.template]['sheets'])))
        raw, _ = write_xlsx(snap)
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before creating a workbook.')
            reg = registry_of(row.package)
            name = re.sub(r'[^A-Za-z0-9._-]+', '-', body.title.strip())[:60] or 'workbook'
            original = put(db, owner, project_id, 'workbook-original', name + '.xlsx',
                           'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', raw,
                           {'kind': 'scientific-workbook-original', 'format': 'xlsx', 'template': body.template})
            stored = put_snapshot(db, owner, project_id, snap)
            wb = {'workbookId': 'workbook-' + uuid4().hex, 'title': body.title.strip(), 'createdAt': now(),
                  'revisions': [{'revision': 1, 'createdAt': now(), 'origin': 'template:' + body.template,
                                 'parentRevision': None, 'format': 'xlsx', 'original': original, 'snapshot': stored,
                                 'summary': summary(snap), 'unsupported': [], 'reader': READER}], 'datasets': []}
            reg['workbooks'].append(wb)
            updated = save_registry(db, owner, row, reg, 'workbook-new-' + uuid4().hex)
            return JSONResponse({'workbook': public(wb), 'projectRevision': updated.revision}, status_code=201, headers=H)

    @router.get('/projects/{project_id}/workbooks/{workbook_id}/export.ods')
    def export_ods(project_id: str, workbook_id: str, request: Request, revision: int | None = None):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            wb = find(registry_of(row.package), workbook_id)
            rev = revision_of(wb, revision)
            snap = load(db, owner, project_id, rev)
        data, notes = write_ods(snap)
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', wb['title'])[:60] or 'workbook'
        return Response(data, media_type='application/vnd.oasis.opendocument.spreadsheet', headers={
            **H, 'Content-Disposition': f'attachment; filename="{name}-r{rev["revision"]}.ods"',
            'X-Workbook-Export-Notes': '; '.join(f"{n['feature']} ({n['count']})" for n in notes) or 'none',
            'Content-Security-Policy': "default-src 'none'"})

    @router.get('/projects/{project_id}/workbooks/{workbook_id}')
    def open_workbook(project_id: str, workbook_id: str, request: Request, revision: int | None = None):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            wb = find(registry_of(row.package), workbook_id)
            rev = revision_of(wb, revision)
            return JSONResponse({'workbook': public(wb), 'revision': rev, 'snapshot': load(db, owner, project_id, rev),
                                 'projectRevision': row.revision}, headers=H)

    def store_revision(db, owner, project_id, row, reg, wb, snap, origin, parent, extra, operation):
        stored = put_snapshot(db, owner, project_id, snap)
        rev = {'revision': wb['revisions'][-1]['revision'] + 1, 'createdAt': now(), 'origin': origin,
               'parentRevision': parent, 'format': wb['revisions'][0]['format'], 'snapshot': stored,
               'summary': summary(snap), 'reader': READER, **extra}
        wb['revisions'].append(rev)
        updated = save_registry(db, owner, row, reg, operation)
        return JSONResponse({'workbook': public(wb), 'revision': rev, 'projectRevision': updated.revision},
                            status_code=201, headers=H)

    @router.post('/projects/{project_id}/workbooks/{workbook_id}/edits', status_code=201)
    def edit_cells(project_id: str, workbook_id: str, body: Edits, request: Request):
        owner = deps['subject'](request); deps['write'](request)
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before saving.')
            reg = registry_of(row.package)
            wb = find(reg, workbook_id)
            head = wb['revisions'][-1]
            if head['revision'] != body.expectedWorkbookRevision:
                raise HTTPException(409, 'Workbook revision changed. Reload before saving.')
            base = load(db, owner, project_id, head)
            snap = json.loads(canonical(base))
            sheets = {s['name']: s for s in snap['sheets']}
            for e in body.edits:
                sheet = sheets.get(e.sheet)
                if sheet is None:
                    raise HTTPException(404, f'Sheet {e.sheet!r} not found.')
                r, c = parse_ref(e.cell)
                if r > MAX_ROWS or c > MAX_COLS:
                    raise HTTPException(413, 'The cell is outside the workbook limits.')
                current = sheet['cells'].get(e.cell)
                if current and 'f' in current and not e.replaceFormula:
                    raise HTTPException(409, {'code': 'workbook-formula-cell', 'message':
                                              f'{e.sheet}!{e.cell} holds the formula {current["f"]}. Confirm replacing it '
                                              'with a value, or edit formulas offline in Calc.'})
                if e.type == 'blank':
                    sheet['cells'].pop(e.cell, None)
                elif e.type == 'number':
                    if isinstance(e.value, bool) or not isinstance(e.value, (int, float)) or not math.isfinite(e.value):
                        raise HTTPException(422, f'{e.sheet}!{e.cell}: a number is required.')
                    sheet['cells'][e.cell] = {'t': 'n', 'v': e.value}
                elif e.type == 'boolean':
                    if not isinstance(e.value, bool):
                        raise HTTPException(422, f'{e.sheet}!{e.cell}: TRUE or FALSE is required.')
                    sheet['cells'][e.cell] = {'t': 'b', 'v': e.value}
                else:
                    sheet['cells'][e.cell] = {'t': 's', 'v': str('' if e.value is None else e.value)[:MAX_TEXT]}
            _bounded(snap['sheets'])
            changes = diff(base, snap)
            if not changes['cellsChanged']:
                raise HTTPException(409, {'code': 'workbook-no-changes', 'message': 'No cell changed.'})
            return store_revision(db, owner, project_id, row, reg, wb, snap, 'online-edit', head['revision'],
                                  {'changes': {'cellsChanged': changes['cellsChanged']}}, 'workbook-edit-' + uuid4().hex)

    @router.get('/projects/{project_id}/workbooks/{workbook_id}/export.xlsx')
    def export_xlsx(project_id: str, workbook_id: str, request: Request, revision: int | None = None):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            wb = find(registry_of(row.package), workbook_id)
            rev = revision_of(wb, revision)
            snap = load(db, owner, project_id, rev)
        data, notes = write_xlsx(snap, {'Schema': PORTABLE_SCHEMA, 'ProjectId': project_id, 'WorkbookId': workbook_id,
                                        'BaseRevision': str(rev['revision']), 'BaseSnapshotSHA256': rev['snapshot']['sha256']})
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', wb['title'])[:60] or 'workbook'
        return Response(data, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={
            **H, 'Content-Disposition': f'attachment; filename="{name}-r{rev["revision"]}.xlsx"',
            'X-Workbook-Export-Notes': '; '.join(f"{n['feature']} ({n['count']})" for n in notes) or 'none',
            'X-Portable-Schema': PORTABLE_SCHEMA, 'Content-Security-Policy': "default-src 'none'"})

    @router.get('/projects/{project_id}/workbooks/{workbook_id}/export.csv')
    def export_csv(project_id: str, workbook_id: str, sheet: str, request: Request, revision: int | None = None,
                   range: str | None = None, delimiter: str = ',', decimal: str = '.'):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            wb = find(registry_of(row.package), workbook_id)
            rev = revision_of(wb, revision)
            snap = load(db, owner, project_id, rev)
        target = next((s for s in snap['sheets'] if s['name'] == sheet), None)
        if target is None:
            raise HTTPException(404, 'Sheet not found.')
        data, info = write_csv(target, range, '\t' if delimiter == 'tab' else delimiter, decimal)
        return Response(data, media_type='text/csv; charset=utf-8', headers={
            **H, 'Content-Disposition': f'attachment; filename="workbook-r{rev["revision"]}.csv"',
            'X-CSV-Formula-Injection-Guarded': str(info['formulaInjectionGuarded']),
            'X-CSV-Formula-Cells-As-Values': str(info['formulaCellsAsCachedValues'])})

    def review(db, owner, project_id, workbook_id, raw, filename):
        found = read_binding(raw)
        if not found or found.get('Schema') != PORTABLE_SCHEMA:
            raise HTTPException(422, {'code': 'workbook-binding-missing', 'message':
                                      'This file is not a Studio workbook copy. Import it as a new workbook instead.'})
        if found.get('ProjectId') != project_id or found.get('WorkbookId') != workbook_id:
            raise HTTPException(409, {'code': 'workbook-binding-other', 'message':
                                      'This copy belongs to a different project or workbook. Nothing was read.'})
        row = deps['project'](db, owner, project_id)
        reg = registry_of(row.package)
        wb = find(reg, workbook_id)
        try:
            base_rev = revision_of(wb, int(found.get('BaseRevision') or ''))
        except ValueError:
            raise HTTPException(409, {'code': 'workbook-binding-invalid', 'message': 'The binding is damaged.'}) from None
        if base_rev['snapshot']['sha256'] != found.get('BaseSnapshotSHA256'):
            raise HTTPException(409, {'code': 'workbook-binding-mismatch', 'message':
                                      f"The binding does not match workbook revision {base_rev['revision']}. Nothing was read."})
        if detect_format(filename, raw) != 'xlsx':
            raise HTTPException(422, 'Return the copy as XLSX (File → Save As → Excel 2007-365).')
        sheets, report = parse_xlsx(raw)
        returned = snapshot(sheets)
        base = load(db, owner, project_id, base_rev)
        own, _ = merge3(base, base, returned)  # base values kept for every cell that did not change
        if own is None:
            own = returned
        changes = diff(base, own)
        head_rev = wb['revisions'][-1]
        merge = {'status': 'not-needed'}
        target = own
        if head_rev['revision'] != base_rev['revision']:
            head = load(db, owner, project_id, head_rev)
            merged, conflicts = merge3(base, head, own)
            merge = {'status': 'conflict' if conflicts else 'clean', 'headRevision': head_rev['revision'],
                     'conflicts': conflicts[:200]}
            target = merged if merged is not None else own
        file_sha = sha256(raw)
        replay = next((r['revision'] for r in wb['revisions'] if (r.get('portableReturn') or {}).get('fileSha256') == file_sha), None)
        out = {'schema': PORTABLE_SCHEMA, 'workbookId': workbook_id, 'projectRevision': row.revision,
               'base': {'revision': base_rev['revision'], 'snapshotSHA256': base_rev['snapshot']['sha256']},
               'head': {'revision': head_rev['revision']},
               'file': {'filename': filename[:200], 'sha256': file_sha, 'bytes': len(raw)},
               'alreadyReturnedAs': replay, 'changes': changes, 'unsupported': report.items(), 'merge': merge,
               'unchanged': changes['cellsChanged'] == 0 and not changes['sheetsAdded'] and not changes['sheetsRemoved'],
               'changesSHA256': sha256(canonical(target))}
        return out, (row, reg, wb, head_rev, target)

    @router.post('/projects/{project_id}/workbooks/{workbook_id}/portable-return/preview')
    def return_preview(project_id: str, workbook_id: str, body: Returned, request: Request):
        owner = deps['subject'](request)
        raw = decode(body.contentBase64)
        with deps['session']() as db:
            out, _ = review(db, owner, project_id, workbook_id, raw, body.filename)
            return JSONResponse(out, headers=H)

    @router.post('/projects/{project_id}/workbooks/{workbook_id}/portable-return', status_code=201)
    def return_save(project_id: str, workbook_id: str, body: ReturnSave, request: Request):
        owner = deps['subject'](request); deps['write'](request)
        raw = decode(body.contentBase64)
        with deps['session']() as db:
            out, (_, _, _, _, target) = review(db, owner, project_id, workbook_id, raw, body.filename)
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before saving.')
            reg = registry_of(row.package)
            wb = find(reg, workbook_id)
            head_rev = wb['revisions'][-1]
            if out['alreadyReturnedAs']:
                return JSONResponse({'replayed': True, 'revision': revision_of(wb, out['alreadyReturnedAs'])}, headers=H)
            if out['unchanged']:
                raise HTTPException(409, {'code': 'workbook-no-changes', 'message': 'The returned workbook has no changes.'})
            if out['merge']['status'] == 'conflict':
                raise HTTPException(409, {'code': 'workbook-conflict', 'message': 'The same cells were changed online and '
                                          'offline. Nothing was saved.', 'conflicts': out['merge']['conflicts']})
            if out['merge']['status'] == 'clean' and not body.mergeOntoNewer:
                raise HTTPException(409, {'code': 'workbook-newer-online', 'message':
                                          f"Revision {head_rev['revision']} was saved online after this copy was made. "
                                          'Review the combined cells and confirm.'})
            if head_rev['revision'] != body.expectedWorkbookRevision:
                raise HTTPException(409, 'Workbook revision changed. Reload before saving.')
            if out['changesSHA256'] != body.changesSHA256:
                raise HTTPException(409, {'code': 'workbook-review-changed', 'message': 'Preview again before saving.'})
            returned = put(db, owner, project_id, 'workbook-return', body.filename,
                           'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', raw,
                           {'kind': 'scientific-workbook-return', 'workbookId': workbook_id,
                            'baseRevision': out['base']['revision']})
            record = {'fileSha256': returned['sha256'], 'fileArtifactId': returned['artifactId'],
                      'filename': returned['filename'], 'baseRevision': out['base']['revision'],
                      'cellsChanged': out['changes']['cellsChanged'],
                      'unsupported': [u['feature'] for u in out['unsupported']]}
            if out['merge']['status'] == 'clean':
                record['mergedOntoRevision'] = head_rev['revision']
            return store_revision(db, owner, project_id, row, reg, wb, target, 'portable-return', out['base']['revision'],
                                  {'portableReturn': record, 'changes': {'cellsChanged': out['changes']['cellsChanged']},
                                   'unsupported': out['unsupported']}, 'workbook-return-' + uuid4().hex)

    @router.post('/projects/{project_id}/workbooks/{workbook_id}/datasets/preview')
    def dataset_preview(project_id: str, workbook_id: str, body: Mapping, request: Request):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            wb = find(registry_of(row.package), workbook_id)
            rev = revision_of(wb, body.revision)
            result = map_range(load(db, owner, project_id, rev), body.sheet, body.range, body.header,
                               [c.model_dump() for c in body.columns])
        return JSONResponse({**{k: v for k, v in result.items() if k != 'records'}, 'sample': result['records'][:20]}, headers=H)

    @router.post('/projects/{project_id}/workbooks/{workbook_id}/datasets', status_code=201)
    def dataset_register(project_id: str, workbook_id: str, body: Register, request: Request):
        """An immutable typed dataset revision (JSON records) in the existing Workspace dataset registry."""
        owner = deps['subject'](request); deps['write'](request)
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before registering.')
            reg = registry_of(row.package)
            wb = find(reg, workbook_id)
            rev = revision_of(wb, body.revision)
            result = map_range(load(db, owner, project_id, rev), body.sheet, body.range, body.header,
                               [c.model_dump() for c in body.columns])
            if result['errorCount']:
                raise HTTPException(422, {'code': 'dataset-mapping-problems', 'message':
                                          f"{result['errorCount']} problem(s) must be fixed before registering.",
                                          'problems': result['problems']})
            records = canonical(result['records'])
            art = put(db, owner, project_id, 'workbook-dataset', 'dataset.json', 'application/json', records,
                      {'kind': 'workbook-dataset-snapshot', 'workbookId': workbook_id, 'workbookRevision': rev['revision']})
            dataset_id = 'wbds-' + sha256(f"{project_id}|{workbook_id}|{body.sheet}|{body.range.upper()}")[:24]
            existing = get_dataset(db, owner, dataset_id)
            lineage = {'schema': MAPPING_SCHEMA, 'workbookId': workbook_id, 'workbookRevision': rev['revision'],
                       'workbookSnapshotSHA256': rev['snapshot']['sha256'],
                       'originalSHA256': wb['revisions'][0]['original']['sha256'], 'sheet': body.sheet,
                       'range': body.range.upper(), 'recordsSHA256': result['recordsSha256'],
                       'transformations': ['explicit typed column mapping', 'declared missing tokens and blanks -> null'],
                       'sourceValuesUnchanged': True}
            item, replayed = store_dataset(db, owner, DatasetStoreRequest.model_validate({
                'schema': 'sc-workspace-dataset-record/1.0', 'datasetId': dataset_id, 'projectId': project_id,
                'name': body.name.strip(), 'description': body.description.strip(), 'datasetType': 'table',
                'sourceKind': 'artifact', 'artifactId': art['artifactId'], 'schemaDefinition': result['schema'],
                'lineage': lineage, 'tags': ['sc-author-01', 'workbook'],
                'metadata': {'rights': body.rights.model_dump(), 'format': 'json-records', 'visibility': 'private',
                             'scientificStatus': 'unreviewed'},
                'expectedRevision': existing.revision if existing is not None else 0,
                'operationId': 'wbds-' + art['sha256'][:32]}))
            entry = {'datasetId': dataset_id, 'datasetRevision': item.revision, 'workbookRevision': rev['revision'],
                     'sheet': body.sheet, 'range': body.range.upper(), 'artifactSha256': art['sha256'],
                     'rowCount': result['schema']['rowCount'], 'name': body.name.strip(), 'createdAt': now()}
            if not replayed:
                wb.setdefault('datasets', []).append(entry)
                row = save_registry(db, owner, row, reg, 'workbook-dataset-' + uuid4().hex)
            return JSONResponse({'dataset': entry, 'replayed': replayed, 'problems': result['problems'],
                                 'projectRevision': row.revision}, status_code=200 if replayed else 201, headers=H)

    return router
