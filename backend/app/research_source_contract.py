"""SC-RESEARCH-SOURCES-01: the Core research-source record contract, vendored VERBATIM into Workspace (A04, Codex
Phase A). Source: Platform Core ``backend/app/services/research_sources.py`` at 8a114c291ce3e18d488dc191b07e8b1e1a100530 (contract
``sc.core.research-source-record.v1`` revision 1.1), the span from ``class RecordClass`` to ``validate_record``.

Do not edit by hand: re-vendor from Core. Parity is enforced by tests that run Core's exported valid/invalid
vectors (``contracts/research-source-record-v1.vectors.json``, byte-identical to Core's export) and by a digest of
the vendored span recorded below.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

RECORD_CONTRACT = "sc.core.research-source-record.v1"
RECORD_CONTRACT_REVISION = "1.1"
VENDORED_FROM_CORE_COMMIT = "8a114c291ce3e18d488dc191b07e8b1e1a100530"
VENDORED_SPAN_SHA256 = "a93b879320d207936bfc43698e1eb63f47c84407898a516730d594dae44dcefb"


class RecordClass(str, Enum):
    bibliographic_work = "bibliographic-work"
    bibliographic_edition = "bibliographic-edition"
    judicial_opinion = "judicial-opinion"
    court_docket = "court-docket"
    court_filing = "court-filing"
    legislation = "legislation"
    regulation = "regulation"
    official_document = "official-document"


class AccessState(str, Enum):
    """What a reader can open, independent of what metadata exists."""
    metadata_only = "metadata-only"                    # catalogue/registry record only
    full_text_public = "full-text-public"              # complete text openly readable
    full_text_borrowable = "full-text-borrowable"      # controlled digital lending (account/loan)
    full_text_restricted = "full-text-restricted"      # print-disabled or otherwise restricted
    filing_available_free = "filing-available-free"    # court filing already in a free archive (RECAP)
    filing_not_in_archive = "filing-not-in-archive"    # exists only behind PACER fees; never fetched or linked
    unknown = "unknown"


OPENABLE = {AccessState.full_text_public, AccessState.full_text_borrowable, AccessState.full_text_restricted,
            AccessState.filing_available_free}

# Identifier precedence used for deduplication, per record class (first present wins).
DEDUP_PRECEDENCE: dict[RecordClass, tuple[str, ...]] = {
    RecordClass.bibliographic_edition: ("isbn13", "oclc", "lccn", "openlibrary_edition"),
    RecordClass.bibliographic_work: ("openlibrary_work",),
    RecordClass.judicial_opinion: ("courtlistener_cluster", "reporter_citation", "govinfo_granule", "govinfo_package"),
    RecordClass.court_docket: ("courtlistener_docket",),
    RecordClass.court_filing: ("courtlistener_recap_document", "pacer_doc_id"),
    RecordClass.legislation: ("public_law", "private_law", "statutes_at_large", "usc_section", "bill", "govinfo_granule",
                              "govinfo_package"),
    RecordClass.regulation: ("cfr_section", "fr_citation", "fr_doc_number", "govinfo_granule", "govinfo_package"),
    RecordClass.official_document: ("govinfo_granule", "govinfo_package", "doi"),
}

# Class-specific metadata keys that must be present (non-empty) for a record to conform.
REQUIRED_METADATA: dict[RecordClass, tuple[str, ...]] = {
    RecordClass.bibliographic_work: (),
    RecordClass.bibliographic_edition: (),
    RecordClass.judicial_opinion: ("court",),
    RecordClass.court_docket: ("court", "docket_number"),
    RecordClass.court_filing: ("court", "docket_number"),
    RecordClass.legislation: (),
    RecordClass.regulation: (),
    RecordClass.official_document: ("issuing_body",),
}

# Hosts that sell documents (PACER/CM-ECF). No record may link to them: SC never incurs or invites PACER fees.
_FEE_HOSTS = re.compile(r"(^|\.)(pacer\.uscourts\.gov|pacer\.gov|ecf\.[a-z0-9-]+\.uscourts\.gov|pcl\.uscourts\.gov)$", re.I)
_ID_KEY = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def is_fee_bearing_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(_FEE_HOSTS.search(host))


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _https(url: str | None) -> bool:
    return bool(url) and urlparse(url).scheme == "https" and bool(urlparse(url).hostname)


class Contributor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["author", "editor", "judge", "court", "party", "sponsor", "agency", "issuing-body", "contributor"] = "author"
    family: str | None = Field(default=None, max_length=200)
    given: str | None = Field(default=None, max_length=200)
    literal: str | None = Field(default=None, max_length=400)
    identifiers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _named(self):
        if not (self.family or self.literal):
            raise ValueError("contributor needs family or literal name")
        return self


class Access(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: AccessState
    url: str | None = Field(default=None, max_length=2000)
    checked_at: datetime
    basis: str = Field(min_length=3, max_length=300)  # provider field(s) the state was derived from

    @model_validator(mode="after")
    def _consistent(self):
        if self.state in OPENABLE and not _https(self.url):
            raise ValueError(f"access state {self.state.value} requires an https url")
        if self.state == AccessState.filing_not_in_archive and self.url:
            raise ValueError("a filing not in a free archive carries no url (PACER is never linked)")
        if self.url and is_fee_bearing_url(self.url):
            raise ValueError("fee-bearing PACER/CM-ECF urls are prohibited")
        return self


class Rights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    license_label: str = Field(min_length=1, max_length=300)
    attribution: str = Field(min_length=1, max_length=500)
    redistribution: Literal["allowed", "metadata-only", "link-only", "restricted", "unknown"]
    terms_reference: str = Field(min_length=3, max_length=1000)


def _no_credentials(endpoint: str) -> None:
    lowered = endpoint.lower()
    if any(f"{k}=" in lowered for k in ("api_key", "token", "apikey", "key")) or "@" in (urlparse(endpoint).netloc or ""):
        raise ValueError("provenance endpoint must not carry credentials")


class SupportingLookup(BaseModel):
    """A04: a further provider response that supplied part of the record (author names, access), with its own digest."""
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["author-names", "access", "author-names-and-access"]
    endpoint: str = Field(min_length=8, max_length=2000)
    retrieved_at: datetime
    response_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _no_secrets(self):
        _no_credentials(self.endpoint)
        return self


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=3, max_length=120)
    executor: Literal["core-live-data", "library-backend"]
    executor_version: str = Field(min_length=1, max_length=80)
    endpoint: str = Field(min_length=8, max_length=2000)  # the final endpoint that returned the body
    retrieved_at: datetime                                # when that body was retrieved (not when it was served)
    response_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")  # sha256 of that body
    connector_run_id: str | None = Field(default=None, max_length=80)
    cache_status: Literal["network", "fresh-cache", "stale-cache"] | None = None
    supporting_lookups: list[SupportingLookup] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _no_secrets(self):
        if not _https(self.endpoint):
            raise ValueError("provenance endpoint must be an https url")
        _no_credentials(self.endpoint)
        return self


class Relationship(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relation: Literal["edition-of", "has-edition", "authored-by", "about-subject", "cites", "cited-by", "filed-in",
                      "decided-in", "amends", "codified-at", "implements", "same-as"]
    target_class: RecordClass | Literal["person", "subject", "court", "publication"]
    target_identifier: str = Field(min_length=1, max_length=300)


class ResearchSourceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: Literal[RECORD_CONTRACT] = Field(default=RECORD_CONTRACT, alias="schema")
    record_id: str = Field(pattern=r"^rsr:[0-9a-f]{40}$")
    record_class: RecordClass
    provider_id: str = Field(min_length=3, max_length=120)
    title: str = Field(min_length=1, max_length=2000)
    contributors: list[Contributor] = Field(default_factory=list, max_length=200)
    issued: str | None = Field(default=None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")
    identifiers: dict[str, str] = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    subjects: list[str] = Field(default_factory=list, max_length=60)
    access: Access
    rights: Rights
    provenance: Provenance
    relationships: list[Relationship] = Field(default_factory=list, max_length=200)
    record_is_not_evidence: Literal[True] = True
    metadata_availability_is_not_full_text: Literal[True] = True

    @model_validator(mode="after")
    def _conform(self):
        for key, value in self.identifiers.items():
            if not _ID_KEY.fullmatch(key) or not str(value).strip():
                raise ValueError(f"invalid identifier {key!r}")
        missing = [k for k in REQUIRED_METADATA[self.record_class] if not self.metadata.get(k)]
        if missing:
            raise ValueError(f"{self.record_class.value} requires metadata: {', '.join(missing)}")
        if self.provenance.provider_id != self.provider_id:
            raise ValueError("provenance provider must match record provider")
        if self.record_id != make_record_id(self.provider_id, self.record_class, self.identifiers):
            raise ValueError("record_id is not the deterministic id for provider, class and identifiers")
        for url in _urls(self.metadata):
            if is_fee_bearing_url(url):
                raise ValueError("fee-bearing PACER/CM-ECF urls are prohibited")
        if self.record_class == RecordClass.bibliographic_edition and "edition_status" in self.metadata:
            if self.metadata["edition_status"] not in ("verified", "unverified"):
                raise ValueError("edition_status must be verified or unverified")
        return self


def _urls(value: Any):
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from _urls(item)


def dedup_key(record_class: RecordClass | str, identifiers: dict[str, str]) -> str | None:
    rc = RecordClass(record_class)
    for name in DEDUP_PRECEDENCE[rc]:
        value = str(identifiers.get(name) or "").strip()
        if value:
            return f"{rc.value}|{name}|{value.lower()}"
    return None


def make_record_id(provider_id: str, record_class: RecordClass | str, identifiers: dict[str, str]) -> str:
    """Deterministic: the same provider object always gets the same id, wherever it was retrieved."""
    rc = RecordClass(record_class)
    basis = dedup_key(rc, identifiers) or canonical_json(sorted(identifiers.items()))
    return "rsr:" + hashlib.sha1(f"{provider_id}|{basis}".encode("utf-8")).hexdigest()


def validate_record(payload: dict[str, Any]) -> ResearchSourceRecord:
    return ResearchSourceRecord.model_validate(payload)
