"""SC-AUTHOR-01 / AUTHOR-02: exact-revision portable manuscripts for offline editing and reviewed return.

A portable copy is the ordinary Studio DOCX export of one saved revision with four additions, so that Word or
LibreOffice can edit it offline and Studio can take the edits back without guessing:

* a binding in the package's custom document properties (project, publication, base revision, base Markdown SHA-256).
  The binding only *names* the base; the server re-reads that saved revision and refuses a mismatch. It is never an
  authorization: owner and project gates are the ordinary Studio ones;
* citation markers stay as ``[@key]`` text (the Pandoc convention), so citations survive any editor. The generated
  bibliography is appended in its own paragraph style and is never imported back (Citation Studio stays the only
  formatter);
* every pinned figure carries ``sc-asset:<artifact id>`` as its alternative text, so a returned figure is the pinned
  artifact, never re-extracted image bytes;
* each manuscript block starts with a bookmark ``scb_<n>``, used only to group the base export when it is read back.

Return: the returned DOCX is read by the existing SC-EDITOR-DOCX-01 converter (same hardened package reader). Its
blocks are compared with the base export read the same way. A base block whose rendering is unchanged keeps its exact
saved Markdown bytes; only edited or new blocks take the converted text. Everything else (new images, comments,
tracked changes, edits to the generated bibliography) is reported, and the returned file itself is kept unchanged as an
immutable project artifact. Nothing is saved until the owner reviews the preview and saves explicitly.

This module renders and compares only. It never computes science, contacts a provider or changes saved revisions.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from io import BytesIO
from xml.sax.saxutils import escape as xml_escape
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import HTTPException

from . import citation_studio as cite
from .docx_manuscript import DocxToManuscript, escape_md
from .research_documents import MAX_MEMBERS, MAX_PART, MAX_UNCOMPRESSED, _xml, w

SCHEMA = 'sc-portable-manuscript/1.0'
READER = 'sc-portable-manuscript-reader/1.0'
STYLE_FRONT = 'SC Front Matter'
STYLE_EQUATION = 'SC Equation'
STYLE_CODE = 'SC Code'
STYLE_BIBLIOGRAPHY = 'SC Generated Bibliography'
ASSET_ALT = re.compile(r'sc-asset:([A-Za-z0-9_.-]{1,160})')
BOOKMARK = re.compile(r'^scb_(\d{1,6})$')
PROPERTY_PREFIX = 'SC.'
PROPERTIES = ('Schema', 'ProjectId', 'DocumentId', 'BaseRevision', 'BaseMarkdownSHA256')
CUSTOM_PART = 'docProps/custom.xml'
CUSTOM_TYPE = 'application/vnd.openxmlformats-officedocument.custom-properties+xml'
CUSTOM_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties'
MACRO_PARTS = re.compile(r'(^|/)vbaProject\.bin$|(^|/)vbaData\.xml$|(^|/)activeX/|(^|/)embeddings/.*\.(bin|docm|xlsm)$', re.I)
DOCX_TYPES = {'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'}
GENERATED_NOTE = ('Portable copy of a saved Studio revision. Edit the text freely, then return this file in Studio '
                  '(Return edited file). Citation markers such as [@key] stay as typed; the reference list below is '
                  'generated from Citation Studio and is not imported back. Figures are pinned to their saved versions.')


# Markdown chunks ---------------------------------------------------------------------------------------------------

def chunks(markdown: str) -> list[str]:
    """Blank-line separated chunks of saved Markdown; fenced code and $$ math stay whole."""
    out, cur, fence = [], [], None
    for line in markdown.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        stripped = line.strip()
        if fence:
            cur.append(line)
            if (fence == '```' and stripped.startswith('```')) or (fence == '$$' and stripped == '$$'):
                fence = None
            continue
        if not stripped:
            if cur:
                out.append('\n'.join(cur).rstrip())
                cur = []
            continue
        if stripped.startswith('```') or stripped == '$$':
            fence = '```' if stripped.startswith('```') else '$$'
        cur.append(line)
    if cur:
        out.append('\n'.join(cur).rstrip())
    return out


# Export helpers (used by reporting_publication._docx in portable mode) ------------------------------------------------

def ensure_styles(doc) -> None:
    from docx.enum.style import WD_STYLE_TYPE
    from docx.shared import Pt, RGBColor
    names = {s.name for s in doc.styles}
    for name, mono, small in ((STYLE_FRONT, False, True), (STYLE_EQUATION, True, False), (STYLE_CODE, True, False),
                              (STYLE_BIBLIOGRAPHY, False, False)):
        if name in names:
            continue
        style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = doc.styles['Normal']
        if mono:
            style.font.name = 'Consolas'
        if small:
            style.font.size = Pt(9)
            style.font.color.rgb = RGBColor(0x55, 0x55, 0x55)


def bookmark(element, index: int, ident: int) -> None:
    """Start/end bookmark ``scb_<index>`` at the beginning of the first paragraph of a block (table: first cell)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    para = element if element.tag == qn('w:p') else element.find('.//' + qn('w:p'))
    if para is None:
        return
    start, end = OxmlElement('w:bookmarkStart'), OxmlElement('w:bookmarkEnd')
    start.set(qn('w:id'), str(ident))
    start.set(qn('w:name'), f'scb_{index}')
    end.set(qn('w:id'), str(ident))
    ppr = para.find(qn('w:pPr'))
    at = list(para).index(ppr) + 1 if ppr is not None else 0
    para.insert(at, start)
    para.insert(at + 1, end)


def mark_picture(element, asset_id: str) -> None:
    from docx.oxml.ns import qn
    for pr in element.iter(qn('wp:docPr')):
        pr.set('descr', 'sc-asset:' + asset_id)


def binding(project_id: str, pub: dict) -> dict[str, str]:
    return {'Schema': SCHEMA, 'ProjectId': project_id, 'DocumentId': pub['documentId'],
            'BaseRevision': str(pub['revision']), 'BaseMarkdownSHA256': pub['markdownSHA256']}


def with_custom_properties(raw: bytes, props: dict[str, str]) -> bytes:
    """Add docProps/custom.xml (Word/LibreOffice user-defined properties) to a python-docx package."""
    items = ''.join(
        f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" pid="{n}" name="{PROPERTY_PREFIX}{xml_escape(k)}">'
        f'<vt:lpwstr>{xml_escape(v)}</vt:lpwstr></property>' for n, (k, v) in enumerate(props.items(), 2))
    custom = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Properties xmlns="http://schemas.openxmlformats.'
              'org/officeDocument/2006/custom-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/'
              '2006/docPropsVTypes">' + items + '</Properties>').encode()
    src, buf = ZipFile(BytesIO(raw)), BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == CUSTOM_PART:
                continue
            if info.filename == '[Content_Types].xml' and b'/docProps/custom.xml' not in data:
                data = data.replace(b'</Types>', f'<Override PartName="/{CUSTOM_PART}" ContentType="{CUSTOM_TYPE}"/>'
                                                 '</Types>'.encode())
            if info.filename == '_rels/.rels' and CUSTOM_REL.encode() not in data:
                data = data.replace(b'</Relationships>', f'<Relationship Id="rIdScPortable" Type="{CUSTOM_REL}" '
                                                         f'Target="{CUSTOM_PART}"/></Relationships>'.encode())
            out.writestr(info, data)
        out.writestr(CUSTOM_PART, custom)
    return buf.getvalue()


# Return reader --------------------------------------------------------------------------------------------------------

def read_binding(raw: bytes) -> dict[str, str] | None:
    try:
        z = ZipFile(BytesIO(raw))
        if CUSTOM_PART not in z.namelist() or z.getinfo(CUSTOM_PART).file_size > 64 * 1024:
            return None
        root = _xml(z.read(CUSTOM_PART))
    except Exception:  # noqa: BLE001 - an unreadable property part is an absent binding, the package check follows
        return None
    found = {}
    for prop in root:
        name = prop.get('name') or ''
        if name.startswith(PROPERTY_PREFIX) and name[len(PROPERTY_PREFIX):] in PROPERTIES:
            found[name[len(PROPERTY_PREFIX):]] = ''.join(prop.itertext()).strip()
    return found or None


def package_refusals(raw: bytes) -> list[str]:
    """Reasons a returned package must not be read at all. Sizes, ratios and encryption are checked from the central
    directory before any part is decompressed; then every part's CRC."""
    locked = ['The returned file is password-protected (encrypted); nothing was read. Remove the password, save it '
              'as Word (.docx) and return it again.']
    if raw[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':  # OLE container: Word "Encrypt with password" (or legacy .doc)
        return locked
    try:
        z = ZipFile(BytesIO(raw))
        infos = z.infolist()
        names = [i.filename for i in infos]
    except Exception:  # noqa: BLE001
        return ['The returned file is not a Word (.docx) package. Save it as Word 2007-365 (.docx) and return it again.']
    if len(infos) > MAX_MEMBERS or sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
        return ['The returned file exceeds the Word package expansion limits; nothing was read.']
    if any(i.file_size > MAX_PART or (i.file_size > 1_000_000 and i.file_size / max(i.compress_size, 1) > 200) for i in infos):
        return ['The returned file exceeds the Word package expansion limits; nothing was read.']
    if any(i.flag_bits & 0x1 for i in infos):
        return locked
    try:  # every part's CRC, within the expansion limits above: a damaged file is refused, never half-read
        damaged = z.testzip()
    except Exception:  # noqa: BLE001 - a corrupt deflate stream is a damaged package
        damaged = True
    if damaged:
        return ['The returned file is damaged (a part failed its integrity check). Save it again from Word or '
                'LibreOffice and return it; nothing was read.']
    types = z.read('[Content_Types].xml') if '[Content_Types].xml' in names else b''
    out = []
    if 'content.xml' in names and 'mimetype' in names:
        out.append('OpenDocument (.odt) returns are not supported yet. Save the file as Word (.docx) and return it.')
    if not any(t.encode() in types for t in DOCX_TYPES):
        out.append('The returned file is not a plain Word document (.docx); macro-enabled or template files are refused.')
    if any(MACRO_PARTS.search(n) for n in names):
        out.append('The returned file contains macros or embedded binaries; it is refused and nothing was read.')
    return out


def unescape_markers(md: str) -> str:
    """Citation markers typed or kept in Word come back as ``[@key]``, not as escaped literal brackets."""
    def put(m):
        inner = re.sub(r'\\([_*`$\[\]\\])', r'\1', m.group(1))
        return '[' + inner + ']' if cite.MARKER.fullmatch('[' + inner + ']') else m.group(0)
    return re.sub(r'\\\[(@[^\n]{1,500}?)\\\]', put, md)


class PortableReader(DocxToManuscript):
    """The SC-EDITOR-DOCX-01 converter, aware of the portable copy's styles, figure pins and block bookmarks."""

    def __init__(self, raw: bytes):
        super().__init__(raw, figure_id=lambda media: 'portable-new-image-' + media['sha256'][:16])
        self.group: int | None = None
        self.generated_bibliography: list[str] = []
        self.new_images = 0
        self.pinned_figures: list[str] = []

    # The title is the Title paragraph; it is not a heading of the manuscript body (no heading offset).
    def _detect_title(self, children):
        for p in children:
            if p.tag == w('p') and self._style(p) == 'title':
                self._title_node, self.title, self.heading_offset = p, self._plain(p).strip(), 0
                return

    def _bookmark_group(self, node) -> None:
        for start in node.iter(w('bookmarkStart')):
            match = BOOKMARK.match(start.get(w('name')) or '')
            if match:
                self.group = int(match.group(1))
                return

    def _tag_new(self, before: int, list_items: int | None) -> None:
        out = self.blocks_out
        # A list item merged into the previous block's list although it starts a new manuscript block: split it.
        if len(out) == before and list_items is not None and out and out[-1][0] == 'list' \
                and out[-1][1].get('group') != self.group and len(out[-1][1]['items']) > list_items:
            moved = out[-1][1]['items'][list_items:]
            del out[-1][1]['items'][list_items:]
            out.append(('list', {'kind': out[-1][1]['kind'], 'items': moved}))
        for _, data in out[before:]:
            data.setdefault('group', self.group)

    def _paragraph(self, p):
        self._bookmark_group(p)
        style = self._style(p)
        if p is getattr(self, '_title_node', None) or style == STYLE_FRONT.lower():
            return
        if style == STYLE_BIBLIOGRAPHY.lower():
            text = ' '.join(self._plain(p).split())
            if text:
                self.generated_bibliography.append(text)
            return
        before = len(self.blocks_out)
        if style in (STYLE_EQUATION.lower(), STYLE_CODE.lower()):
            text = self._lines(p)
            if text.strip():
                fence = '$$' if style == STYLE_EQUATION.lower() else '```'
                self.blocks_out.append(('raw', {'md': f'{fence}\n{text}\n{fence}', 'text': text}))
            self._tag_new(before, None)
            return
        last = self.blocks_out[-1] if self.blocks_out else None
        items = len(last[1]['items']) if last and last[0] == 'list' else None
        super()._paragraph(p)
        if style == 'quote':
            for kind, data in self.blocks_out[before:]:
                if kind == 'paragraph' and data.get('md'):
                    data['md'] = '> ' + data['md'].lstrip('\\>').lstrip()
        self._tag_new(before, items)

    def _table(self, tbl):
        self._bookmark_group(tbl)
        before = len(self.blocks_out)
        super()._table(tbl)
        for kind, data in self.blocks_out[before:]:  # the export bolds header cells; the saved header is plain
            if kind == 'table' and data['rows']:
                data['rows'][0] = [re.sub(r'^\*\*(.+)\*\*$', r'\1', c) for c in data['rows'][0]]
        self._tag_new(before, None)

    def _lines(self, p) -> str:
        lines, cur = [], []
        for node in p.iter(w('t'), w('br'), w('tab')):
            if node.tag == w('t'):
                cur.append(node.text or '')
            elif node.tag == w('tab'):
                cur.append('\t')
            else:
                lines.append(''.join(cur))
                cur = []
        lines.append(''.join(cur))
        return '\n'.join(lines)

    def _drawing(self, node):
        doc_pr = node.find('.//{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr')
        alt = ' '.join(filter(None, ((doc_pr.get('descr') or ''), (doc_pr.get('title') or '')))) if doc_pr is not None else ''
        match = ASSET_ALT.search(alt)
        if match:
            asset = match.group(1)
            self.pinned_figures.append(asset)
            self._pending_drawings.append({'media': {'assetId': asset, 'index': len(self.pinned_figures)}, 'alt': ''})
            return
        self.new_images += 1
        self._flag('new images', 'Images added offline are not imported (insert figures and scientific outputs in '
                                 'Studio); a marker is left where each one was. The returned file keeps them.')
        self._pending_drawings.append({'unsupported': True, 'alt': alt})

    def _image(self, rid, alt, width_emu):  # VML pictures without a pin are new content as well
        self.new_images += 1
        self._flag('new images', 'Images added offline are not imported (insert figures and scientific outputs in '
                                 'Studio); a marker is left where each one was. The returned file keeps them.')
        self._pending_drawings.append({'unsupported': True, 'alt': alt})

    def _block_md(self, kind: str, data: dict) -> str:
        return unescape_markers(self._block_md_raw(kind, data))

    def _block_md_raw(self, kind: str, data: dict) -> str:
        if kind == 'raw':
            return data['md']
        if kind == 'figure':
            data = {**data, 'caption': re.sub(r'^(?:Figure|Fig\.)\s*\d+\.\s+', '', data['caption'] or '')}
            if not data['caption'].strip():
                data['caption'] = 'Figure'
        return super()._block_md(kind, data)

    def convert(self) -> dict:
        result = super().convert()
        result['unsupported'] = [u for u in result['unsupported'] if u['feature'] != 'headers and footers']
        return result

    def _attach_captions(self):
        super()._attach_captions()
        # "Table N. caption" (Caption style) directly above a table returns as the Studio "**Table: caption**" line.
        out = self.blocks_out
        for i, (kind, data) in enumerate(out[:-1]):
            if kind == 'paragraph' and data.get('caption') and out[i + 1][0] == 'table':
                match = re.match(r'^Table\s*\d+\.\s*(.+)$', data.get('text') or '', re.S)
                if match:
                    data['md'] = '**Table: ' + escape_md(' '.join(match.group(1).split())) + '**'


def read_portable(raw: bytes) -> dict:
    reader = PortableReader(raw)
    result = reader.convert()
    blocks = [(data.get('group'), reader._block_md(kind, data)) for kind, data in reader.blocks_out]
    return {'title': reader.title, 'blocks': blocks, 'unsupported': result['unsupported'],
            'generatedBibliography': reader.generated_bibliography, 'pinnedFigures': reader.pinned_figures,
            'newImages': reader.new_images}


# Reconciliation ---------------------------------------------------------------------------------------------------------

def _snippet(text: str, limit: int = 240) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def reconcile(base_markdown: str, base_read: dict, returned: dict) -> dict:
    """Candidate Markdown from the returned blocks; unchanged base blocks keep their exact saved bytes."""
    source = chunks(base_markdown)
    emitted = sorted({g for g, _ in base_read['blocks'] if g is not None})
    # Every saved chunk belongs to the next exported block (a table caption to its table, an omitted repeated title to
    # the first block); trailing chunks belong to the last.
    owner: dict[int, list[int]] = {g: [] for g in emitted}
    for i in range(len(source)):
        target = next((g for g in emitted if g >= i), emitted[-1] if emitted else None)
        if target is not None:
            owner[target].append(i)
    src = {g: '\n\n'.join(source[i] for i in idx) for g, idx in owner.items()}
    base_md = [m for _, m in base_read['blocks']]
    base_group = [g for g, _ in base_read['blocks']]
    ret_md = [m for _, m in returned['blocks']]
    matcher = difflib.SequenceMatcher(None, base_md, ret_md, autojunk=False)
    matched: dict[int, int] = {}
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            matched.update({i1 + k: j1 + k for k in range(i2 - i1)})
        else:
            changes.append({'change': {'replace': 'edited', 'insert': 'added', 'delete': 'removed'}[tag],
                            'before': [_snippet(x) for x in base_md[i1:i2]], 'after': [_snippet(x) for x in ret_md[j1:j2]]})
    by_group: dict[int, list[int]] = {}
    for i, g in enumerate(base_group):
        if g is not None:
            by_group.setdefault(g, []).append(i)
    # A unit is kept exactly when all its exported blocks come back unchanged and in order. When a group's exported
    # blocks correspond one-to-one with its saved chunks (a table caption line and its table), each is its own unit.
    units: list[tuple[list[int], str]] = []
    for g, idx in by_group.items():
        parts = [source[i] for i in owner[g]]
        if len(parts) == len(idx) > 1:
            units.extend(([i], part) for i, part in zip(idx, parts))
        else:
            units.append((idx, src[g]))
    intact: dict[int, int] = {}
    for u, (idx, _) in enumerate(units):
        if all(i in matched for i in idx) and [matched[i] for i in idx] == list(range(matched[idx[0]], matched[idx[0]] + len(idx))):
            for i in idx:
                intact[matched[i]] = u
    out, done = [], set()
    for k, md in enumerate(ret_md):
        u = intact.get(k)
        if u is None:
            out.append(md)
        elif u not in done:
            done.add(u)
            if units[u][1]:
                out.append(units[u][1])
    unchanged = not changes and len(done) == len(units)
    candidate = base_markdown if unchanged else ('\n\n'.join(x for x in out if x.strip()).rstrip() + '\n')
    return {'markdown': candidate, 'unchanged': unchanged, 'changes': changes,
            'blocks': {'base': len(units), 'keptExactly': len(done), 'returned': len(ret_md)}}


def merge3(base: str, ours: str, theirs: str) -> tuple[str | None, list[dict]]:
    """Chunk-level three-way merge of an online revision (ours) and a returned candidate (theirs) from one base.
    Returns (merged, conflicts); merged is None when the two touched the same base chunks."""
    b, o, t = chunks(base), chunks(ours), chunks(theirs)

    def edits(other):
        return [(i1, i2, other[j1:j2]) for tag, i1, i2, j1, j2 in
                difflib.SequenceMatcher(None, b, other, autojunk=False).get_opcodes() if tag != 'equal']

    eo, et = edits(o), edits(t)
    conflicts = []
    for a1, a2, ao in eo:
        for c1, c2, ct in et:
            overlap = (a1 < c2 and c1 < a2) or (a1 == a2 == c1 == c2) or (a1 == a2 and c1 < a1 < c2) or (c1 == c2 and a1 < c1 < a2)
            if overlap and ao != ct:
                conflicts.append({'baseBlocks': [a1 + 1, max(a2, a1 + 1)], 'online': [_snippet(x) for x in ao],
                                  'returned': [_snippet(x) for x in ct]})
    if conflicts:
        return None, conflicts
    merged, i = [], 0
    for start, end, repl in sorted({(a1, a2, tuple(ao)) for a1, a2, ao in eo} | {(c1, c2, tuple(ct)) for c1, c2, ct in et},
                                   key=lambda x: (x[0], x[1])):
        if start < i:  # identical edit made on both sides
            continue
        merged.extend(b[i:start])
        merged.extend(repl)
        i = end
    merged.extend(b[i:])
    return '\n\n'.join(merged).rstrip() + '\n', []


def sha256(raw: bytes | str) -> str:
    return hashlib.sha256(raw.encode() if isinstance(raw, str) else raw).hexdigest()
