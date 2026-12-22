"""SC-AUTHOR-01 / AUTHOR-02: exact-revision portable manuscript, offline edit and reviewed return (synthetic only).

Uses the SC-RESEARCH-PROJECT-01 isolated SQLite fixture. A portable copy of a saved revision is downloaded, edited the
way Word or LibreOffice would edit it (python-docx here; LibreOffice itself when installed), returned, previewed and
saved explicitly. Checks exact preservation of unchanged blocks, figures, citation markers and history; the immutable
returned file; idempotent replay; stale/newer-online merge and conflict; tampered, foreign, unbound, macro, ODT,
signed-out and cross-owner refusals.
"""
import base64
import copy
import hashlib
import io
import shutil
import subprocess
import zipfile

import pytest
from docx import Document

from app import portable_manuscript as pm
from app import repository
from app.reporting_publication import snapshots
from app.schemas import ProjectStoreRequest
from tests.test_sc_editor_docx01_word_import import png
from tests.test_sc_research_project01_project_workspace import (  # noqa: F401  (fixture)
    ORIGIN, create, env, head, legacy_file, sha)

S = '/v1/private-research/reporting-studio'
PUB = S + '/publication/projects/'

MANUSCRIPT = """# Introduction

SYNTHETIC manuscript for **AUTHOR-02** with *emphasis*, a [link](https://example.org/a) and Unicode: CO₂ · ±0.5 °C.

Earlier work [@smith2020] and [@doe2021, p. 4; @smith2020] frame the question.

- first bullet
- second bullet

$$
\\bar{x} = \\frac{1}{n}\\sum_{i=1}^{n} x_i
$$

![SYNTHETIC mean removal by application rate](asset:{figure})

**Table: SYNTHETIC values by site** Rounded to 3 significant figures.

| Site | Value (t/ha) |
| --- | --- |
| A | 2.00 |
| B | 4.00 |

> A quoted remark that will be removed offline.

## Discussion

The discussion paragraph stays exactly as saved.

## References

Manual, A. (2019) *A manual reference entry*. Synthetic Press.
"""


def req(env, method, path, who='owner', **kw):
    headers = {'x-test-sub': who, **(ORIGIN if method != 'GET' else {})} if who else {}
    return env['client'].request(method, path, headers=headers, **kw)


def rev(env, pid):
    return head(env, pid).revision


def add_citations(env, pid):
    from app import citation_studio as cite
    items = []
    for fields in ({'type': 'article-journal', 'authors': [{'family': 'Smith', 'given': 'Ann'}], 'year': 2020,
                    'title': 'A synthetic article', 'container': 'Journal of Synthetic Tests'},
                   {'type': 'book', 'authors': [{'family': 'Doe', 'given': 'Jon'}], 'year': 2021,
                    'title': 'A synthetic book', 'publisher': 'Test Press'}):
        item = cite.make_item(fields, {'metadataAuthority': 'synthetic-test'})
        items.append({**item, 'key': fields['authors'][0]['family'].lower() + str(fields['year'])})
    row = head(env, pid)
    project = copy.deepcopy(row.package['project'])
    project['objects'].append({'id': 'citations', 'type': 'citation-collection',
                               'collection': {'schema': cite.COLLECTION_SCHEMA, 'items': items}})
    with env['factory']() as db:
        repository.store_project(db, 'owner', ProjectStoreRequest.model_validate({
            'schema': 'sc-workspace-sync-push/1.0', 'sourceProjectId': pid, 'projectTitle': row.title,
            'expectedRevision': row.revision, 'operationId': 'synthetic-citations', 'project': project}))


def setup(env):
    pid = create(env).json()['project']['projectId']
    figure_png = png()
    legacy_file(env, pid, 'figures/synthetic-chart.png', figure_png)
    figure = 'legacy-' + sha(figure_png)[:8]
    add_citations(env, pid)
    markdown = MANUSCRIPT.replace('{figure}', figure)
    r = req(env, 'POST', PUB + pid + '/documents', json={
        'title': 'SYNTHETIC portable manuscript', 'markdown': markdown, 'expectedDocumentRevision': 0,
        'expectedProjectRevision': rev(env, pid)})
    assert r.status_code == 201, r.text
    return pid, r.json()['document'], figure


def portable(env, pid, doc, revision=None):
    r = req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}/portable.docx'
            + (f'?revision={revision}' if revision else ''))
    assert r.status_code == 200, r.text
    assert r.headers['x-portable-schema'] == pm.SCHEMA
    return r.content


def body(raw, name='edited.docx', **extra):
    return {'filename': name, 'contentBase64': base64.b64encode(raw).decode(), **extra}


def preview(env, pid, doc, raw, who='owner'):
    return req(env, 'POST', PUB + pid + f'/documents/{doc["documentId"]}/portable-return/preview', who=who, json=body(raw))


def save_return(env, pid, doc, raw, review, expected_doc, merge=False):
    return req(env, 'POST', PUB + pid + f'/documents/{doc["documentId"]}/portable-return', json=body(
        raw, expectedProjectRevision=rev(env, pid), expectedDocumentRevision=expected_doc,
        candidateSHA256=review['candidate']['markdownSHA256'], mergeOntoNewer=merge))


def edit(raw, replace=None, add_after=None, remove=None):
    """Edit as a word processor would: change run text, add a paragraph, delete a paragraph. Package parts kept."""
    d = Document(io.BytesIO(raw))
    cells = [p for t in d.tables for row in t.rows for c in row.cells for p in c.paragraphs]
    for p in list(d.paragraphs) + cells:
        text = p.text
        for old, new in (replace or {}).items():
            if old in text:
                for run in p.runs:
                    run.text = run.text.replace(old, new)
        if remove and text.startswith(remove):
            p._element.getparent().remove(p._element)
        if add_after and text.startswith(add_after[0]):
            new = copy.deepcopy(p._element)
            for bm in new.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bookmarkStart'):
                bm.getparent().remove(bm)
            p._element.addnext(new)
            from docx.text.paragraph import Paragraph
            para = Paragraph(new, p._parent)
            for run in para.runs[1:]:
                run._element.getparent().remove(run._element)
            para.runs[0].text = add_after[1]
            para.runs[0].bold = False
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def rezip(raw, mutate):
    src, buf = zipfile.ZipFile(io.BytesIO(raw)), io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = mutate(info.filename, src.read(info.filename))
            if data is not None:
                out.writestr(info.filename, data)
        extra = mutate('__add__', b'')
        if extra:
            out.writestr(extra[0], extra[1])
    return buf.getvalue()


def test_unchanged_portable_copy_returns_byte_identical_and_saves_nothing(env):
    pid, doc, figure = setup(env)
    raw = portable(env, pid, doc)
    binding = pm.read_binding(raw)
    assert binding == {'Schema': pm.SCHEMA, 'ProjectId': pid, 'DocumentId': doc['documentId'], 'BaseRevision': '1',
                       'BaseMarkdownSHA256': doc['markdownSHA256']}
    assert portable(env, pid, doc) == raw  # deterministic for one saved revision
    r = preview(env, pid, doc, raw)
    assert r.status_code == 200, r.text
    review = r.json()
    assert review['unchanged'] is True and review['changes'] == [] and review['unsupported'] == []
    assert review['candidate']['markdown'] == doc['markdown']
    assert review['candidate']['markdownSHA256'] == doc['markdownSHA256']
    assert review['bibliographyEdited'] is False and review['newImages'] == 0
    assert review['citationKeys'] == ['smith2020', 'doe2021'] and review['unresolvedCitations'] == []
    before = rev(env, pid)
    r = save_return(env, pid, doc, raw, review, 1)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'portable-no-changes'
    assert rev(env, pid) == before


def test_offline_edits_are_reviewed_saved_as_a_new_revision_and_replay_is_idempotent(env):
    pid, doc, figure = setup(env)
    raw = edit(portable(env, pid, doc), replace={'second bullet': 'second bullet, revised offline', '4.00': '4.50'},
               add_after=('Earlier work', 'A new offline paragraph citing [@doe2021] at ±2 °C.'),
               remove='A quoted remark')
    review = preview(env, pid, doc, raw).json()
    assert review['unchanged'] is False and review['merge'] == {'status': 'not-needed'}
    kinds = sorted(c['change'] for c in review['changes'])
    assert kinds and set(kinds) <= {'edited', 'added', 'removed'}
    md = review['candidate']['markdown']
    assert 'A new offline paragraph citing [@doe2021] at ±2 °C.' in md and review['unresolvedCitations'] == []
    assert '- second bullet, revised offline' in md and '| B | 4.50 |' in md and 'A quoted remark' not in md
    # Untouched blocks keep their exact saved bytes, including the ones the converter cannot reproduce itself.
    for exact in ('Earlier work [@smith2020] and [@doe2021, p. 4; @smith2020] frame the question.',
                  '$$\n\\bar{x} = \\frac{1}{n}\\sum_{i=1}^{n} x_i\n$$', f'![SYNTHETIC mean removal by application rate](asset:{figure})',
                  '**Table: SYNTHETIC values by site** Rounded to 3 significant figures.',
                  'SYNTHETIC manuscript for **AUTHOR-02** with *emphasis*, a [link](https://example.org/a) and Unicode: CO₂ · ±0.5 °C.',
                  '## Discussion\n\nThe discussion paragraph stays exactly as saved.',
                  '## References\n\nManual, A. (2019) *A manual reference entry*. Synthetic Press.'):
        assert exact in md, exact

    r = save_return(env, pid, doc, raw, review, 1)
    assert r.status_code == 201, r.text
    saved = r.json()['document']
    assert saved['revision'] == 2 and saved['markdown'] == md
    record = saved['portableReturn']
    assert record['baseRevision'] == 1 and record['fileSha256'] == hashlib.sha256(raw).hexdigest()
    assert saved['figureSources'] == doc['figureSources']
    assert [x['key'] for x in saved['citations']['items']] == ['smith2020', 'doe2021'] and saved['citations']['unresolved'] == []
    # The returned file is kept unchanged as an immutable project artifact; revision 1 is unchanged in history.
    from app import object_store
    with env['factory']() as db:
        art = object_store.get_artifact(db, 'owner', record['fileArtifactId'])
        assert art.project_id == pid and art.sha256 == record['fileSha256']
        assert object_store.read_artifact_content(art) == raw
    hist = req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}/history').json()['versions']
    assert [(v['revision'], v['markdownSHA256']) for v in hist][0] == (1, doc['markdownSHA256'])
    assert req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}?revision=1').json()['document']['markdown'] == doc['markdown']
    for fmt in ('html', 'pdf', 'docx'):
        assert req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}/export.{fmt}').status_code == 200

    # The same returned file again: replayed, no new revision.
    before = rev(env, pid)
    again = preview(env, pid, doc, raw).json()
    assert again['alreadyReturnedAs'] == 2
    r = save_return(env, pid, doc, raw, again, 2)
    assert r.status_code == 200 and r.json()['replayed'] is True and r.json()['document']['revision'] == 2
    assert rev(env, pid) == before


def test_newer_online_revision_merges_only_after_review_and_overlaps_conflict(env):
    pid, doc, _ = setup(env)
    copy_v1 = portable(env, pid, doc)
    online = doc['markdown'].replace('The discussion paragraph stays exactly as saved.', 'Discussion revised online.')
    r = req(env, 'POST', PUB + pid + '/documents', json={
        'title': doc['title'], 'markdown': online, 'documentId': doc['documentId'], 'expectedDocumentRevision': 1,
        'expectedProjectRevision': rev(env, pid)})
    assert r.status_code == 201
    raw = edit(copy_v1, replace={'second bullet': 'second bullet, revised offline'})
    review = preview(env, pid, doc, raw).json()
    assert review['base']['revision'] == 1 and review['head']['revision'] == 2
    assert review['merge']['status'] == 'clean'
    assert 'Discussion revised online.' in review['candidate']['markdown']
    assert '- second bullet, revised offline' in review['candidate']['markdown']
    r = save_return(env, pid, doc, raw, review, 2)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'portable-newer-online'
    r = save_return(env, pid, doc, raw, review, 2, merge=True)
    assert r.status_code == 201, r.text
    assert r.json()['document']['portableReturn']['mergedOntoRevision'] == 2

    clash = edit(copy_v1, replace={'The discussion paragraph stays exactly as saved.': 'Discussion revised offline.'})
    review = preview(env, pid, doc, clash).json()
    assert review['merge']['status'] == 'conflict' and review['merge']['conflicts']
    r = save_return(env, pid, doc, clash, review, 3, merge=True)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'portable-conflict'


def test_tampered_foreign_unbound_unsafe_and_unauthorized_returns_are_refused(env):
    pid, doc, _ = setup(env)
    raw = portable(env, pid, doc)

    def prop(name, value):
        return rezip(raw, lambda n, d: d.replace(name.encode(), value.encode()) if n == pm.CUSTOM_PART else (None if n == '__add__' else d))

    tampered = prop(doc['markdownSHA256'], 'f' * 64)
    r = preview(env, pid, doc, tampered)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'portable-binding-mismatch'
    other = prop(doc['documentId'], 'publication-' + 'b' * 32)
    assert preview(env, pid, doc, other).json()['detail']['code'] == 'portable-binding-other-document'
    missing_base = prop('<vt:lpwstr>1</vt:lpwstr>', '<vt:lpwstr>9</vt:lpwstr>')
    assert preview(env, pid, doc, missing_base).status_code == 404
    unbound = rezip(raw, lambda n, d: None if n in (pm.CUSTOM_PART, '__add__') else d)
    assert preview(env, pid, doc, unbound).json()['detail']['code'] == 'portable-binding-missing'
    macro = rezip(raw, lambda n, d: ('word/vbaProject.bin', b'\0' * 16) if n == '__add__' else d)
    assert preview(env, pid, doc, macro).json()['detail']['code'] == 'portable-return-refused'
    odt = rezip(raw, lambda n, d: ('content.xml', b'<x/>') if n == '__add__' else (d if n != '[Content_Types].xml' else b'<Types/>'))
    r = preview(env, pid, doc, odt)
    assert r.status_code == 422
    assert preview(env, pid, doc, b'not a zip').status_code == 422
    foreign_fig = rezip(raw, lambda n, d: d.replace(b'sc-asset:legacy-', b'sc-asset:other-') if n == 'word/document.xml' else (None if n == '__add__' else d))
    assert preview(env, pid, doc, foreign_fig).json()['detail']['code'] == 'portable-figure-not-pinned'

    # Signed-out and other owners: no preview, no save, no portable download.
    assert preview(env, pid, doc, raw, who=None).status_code == 401
    assert preview(env, pid, doc, raw, who='intruder').status_code == 404
    assert req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}/portable.docx', who='intruder').status_code == 404
    assert req(env, 'GET', PUB + pid + f'/documents/{doc["documentId"]}/portable.docx', who=None).status_code == 401

    # A save of text other than the text reviewed is refused.
    edited = edit(raw, replace={'first bullet': 'first bullet edited'})
    review = preview(env, pid, doc, edited).json()
    review['candidate']['markdownSHA256'] = '0' * 64
    r = save_return(env, pid, doc, edited, review, 1)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'portable-review-changed'
    assert len(snapshots(head(env, pid).package, doc['documentId'])) == 1


def test_images_added_offline_are_reported_not_imported(env):
    pid, doc, _ = setup(env)
    d = Document(io.BytesIO(portable(env, pid, doc)))
    d.add_picture(io.BytesIO(png()))
    out = io.BytesIO()
    d.save(out)
    review = preview(env, pid, doc, out.getvalue()).json()
    assert review['newImages'] == 1
    assert [u['feature'] for u in review['unsupported']] == ['new images']
    assert 'Figure not converted' in review['candidate']['markdown']


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice is not installed')
def test_libreoffice_resave_without_edits_is_unchanged(env, tmp_path):
    pid, doc, _ = setup(env)
    src = tmp_path / 'portable.docx'
    src.write_bytes(portable(env, pid, doc))
    out = tmp_path / 'out'
    subprocess.run(['soffice', '--headless', f'-env:UserInstallation=file://{tmp_path}/profile', '--convert-to',
                    'docx:MS Word 2007 XML', '--outdir', str(out), str(src)], check=True, capture_output=True, timeout=180)
    review = preview(env, pid, doc, (out / 'portable.docx').read_bytes()).json()
    assert review['unchanged'] is True and review['candidate']['markdown'] == doc['markdown']


def test_reconcile_and_merge_units():
    assert pm.chunks('a\n\n```\nx\n\ny\n```\n\n$$\n1\n\n2\n$$\nb') == ['a', '```\nx\n\ny\n```', '$$\n1\n\n2\n$$\nb']
    merged, conflicts = pm.merge3('a\n\nb\n\nc\n', 'A\n\nb\n\nc\n', 'a\n\nb\n\nC\n')
    assert merged == 'A\n\nb\n\nC\n' and conflicts == []
    merged, conflicts = pm.merge3('a\n\nb\n', 'X\n\nb\n', 'Y\n\nb\n')
    assert merged is None and conflicts
    same, conflicts = pm.merge3('a\n\nb\n', 'X\n\nb\n', 'X\n\nb\n')
    assert same == 'X\n\nb\n' and conflicts == []


def test_a_corrupted_portable_copy_is_refused_not_a_server_error(env):
    """AUTHOR-06 staging finding: a damaged document part (bad CRC) gave HTTP 500."""
    pid, doc, _ = setup(env)
    raw = portable(env, pid, doc)
    info = zipfile.ZipFile(io.BytesIO(raw)).getinfo('word/document.xml')
    at = info.header_offset + 30 + len(info.filename) + len(info.extra) + info.compress_size // 2
    bad = bytearray(raw)
    bad[at] ^= 0xFF
    before = rev(env, pid)
    r = preview(env, pid, doc, bytes(bad))
    assert r.status_code == 422 and r.json()['detail']['code'] == 'portable-return-refused', r.text
    assert 'damaged' in r.json()['detail']['message'] and rev(env, pid) == before


def test_encrypted_or_oversized_portable_returns_are_refused_before_reading(env, monkeypatch):
    pid, doc, _ = setup(env)
    raw = portable(env, pid, doc)
    from tests.test_sc_author02a_scientific_workbook import _CountingZip, _zip_encrypted_flag
    for bad in (b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\0' * 4096, _zip_encrypted_flag(raw)):
        r = preview(env, pid, doc, bad)
        assert r.status_code == 422 and 'password' in r.json()['detail']['message'].lower(), r.text
    monkeypatch.setattr(pm, 'ZipFile', _CountingZip)
    bomb = rezip(raw, lambda n, d: (b'<Types/>' + b' ' * (90 * 1024 * 1024)) if n == '[Content_Types].xml' else (None if n == '__add__' else d))
    _CountingZip.opened = 0
    r = preview(env, pid, doc, bomb)
    assert r.status_code == 422 and 'expansion' in r.json()['detail']['message'] and _CountingZip.opened == 0, r.text
