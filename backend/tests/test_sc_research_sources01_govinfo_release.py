"""SC-RESEARCH-SOURCES-01 GovInfo release track: Codex Phase A A08/A09, Workspace side. Offline (fake opener)."""
from __future__ import annotations

import io
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException

from app import citation_studio as cite

ORIGIN = 'https://library.sustainablecatalyst.com'


class _Response(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}


class Opener:
    def __init__(self, outcome):
        self.outcome, self.urls = outcome, []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _http_error(code, retry=None):
    return HTTPError(ORIGIN + '/x', code, 'x', {'Retry-After': retry} if retry else {}, io.BytesIO(b'{}'))


@pytest.fixture(autouse=True)
def _origin(monkeypatch):
    monkeypatch.setenv('SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN', ORIGIN)


def test_success_returns_the_library_json():
    opener = Opener(_Response(b'{"item": {"record_id": "rsr:1"}}'))
    assert cite.external_fetch('/api/library/v1/external/records/rsr:1', opener=opener) == {'item': {'record_id': 'rsr:1'}}
    assert opener.urls == [ORIGIN + '/api/library/v1/external/records/rsr:1']


@pytest.mark.parametrize('code,retry,status,retry_out', [(404, None, 404, None), (429, '120', 429, '120'),
                                                         (429, 'soon', 429, '60'), (503, '30', 503, '30'),
                                                         (502, None, 503, '60'), (500, None, 502, None)])
def test_library_failures_stay_distinct(code, retry, status, retry_out):
    with pytest.raises(HTTPException) as exc:
        cite.external_fetch('/api/library/v1/external/records/rsr:1', opener=Opener(_http_error(code, retry)))
    assert exc.value.status_code == status
    assert (exc.value.headers or {}).get('Retry-After') == retry_out


def test_unreachable_is_503_and_oversized_or_invalid_is_502():
    with pytest.raises(HTTPException) as exc:
        cite.external_fetch('/x', opener=Opener(OSError('connection refused')))
    assert exc.value.status_code == 503
    with pytest.raises(HTTPException) as exc:
        cite.external_fetch('/x', opener=Opener(_Response(b'x' * 1_000_001)))
    assert exc.value.status_code == 502
    with pytest.raises(HTTPException) as exc:
        cite.external_fetch('/x', opener=Opener(_Response(b'[1, 2]')))
    assert exc.value.status_code == 502


def test_uncertified_origin_is_refused_before_any_request(monkeypatch):
    monkeypatch.setenv('SC_WORKSPACE_LIBRARY_PUBLIC_API_ORIGIN', 'https://evil.example')
    opener = Opener(_Response(b'{}'))
    with pytest.raises(HTTPException) as exc:
        cite.external_fetch('/x', opener=opener)
    assert exc.value.status_code == 503 and opener.urls == []


@pytest.mark.parametrize('flag,expected', [('', ['harvard', 'apa', 'harvard-erw-v132']),
                                           ('true', ['harvard', 'apa', 'harvard-erw-v132', 'bluebook'])])
def test_openapi_style_enum_matches_what_validation_accepts(monkeypatch, flag, expected):
    from app.reporting_publication import Draft
    monkeypatch.setenv('SC_WORKSPACE_CITATION_EXTERNAL_SOURCES', flag)
    schema = Draft.model_json_schema()['properties']['citationStyle']
    assert schema['enum'] == expected
    ok = Draft(title='t', markdown='m', citationStyle=expected[-1])
    assert ok.citationStyle == expected[-1]
    if not flag:
        with pytest.raises(ValueError):
            Draft(title='t', markdown='m', citationStyle='bluebook')
