"""'Meine Dokumente': the person's own documents at the search server (#99).

The search server of the platform keeps one personal collection per person.
It derives the collection from the token alone: no tool takes a collection,
and no call of the area names a person. The area offers the collection only
when the platform catalog declares the personal operations on an entry of
kind `mcp` that accepts persons (`OPERATIONS`); without such an entry the
page and its row in the navigation do not exist and nothing is called, not
even the exchange.

When the declaration of `add_personal_document` has a `file` property, the
search server takes PDF, DOCX and ODT files itself and extracts their text
(`Source.file_types`, the declared media types Me offers); otherwise only
text files, read by Me, are offered.

When the entry also declares `search_personal_documents`, the area offers a
search (`Source.searchable`, #106). The server compares meanings and answers
with the nearest passages, however far they are; the area shows them by
document and takes off the fence that marks stored text for a model.

Every call uses the person's token exchanged for exactly the entry's
audience, never a service identity. The tools `export_personal_data` and
`erase_personal_data`, which name a subject and need global management
rights, are never called. Each call sends the class of its operation from the
catalog as route class (`X-Papaia-Route-Class`): the answer goes to the
person herself, to no model.

Of every answer the area keeps only what the page shows (title, file name,
size, time added, number of pieces), bounded in length and number; an export
is put together for the download and not kept, and passages of a search are
shown once. A write leaves one `papaia.audit/1` row with the correlation id
the server receives too, never a title or a text.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import httpx
from papaia_kit.catalog import Catalog
from papaia_kit.correlation import new_correlation_id
from papaia_kit.errors import ErrorClass

from app.audit import AuditLog
from app.auth.oidc import ModuleTokenError, OIDCError
from app.auth.session import Session
from app.auth.tokens import TokenKeeper
from app.config import Settings
from app.core.mcp import FORBIDDEN, Unanswered, call_tool

access_log = logging.getLogger("app.access")

ADD = "add_personal_document"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ODT = "application/vnd.oasis.opendocument.text"
# Files Me hands to the search server as they are, when it declares them.
FILE_TYPES = (PDF, DOCX, ODT)
LIST = "list_personal_documents"
EXPORT = "export_personal_documents"
DELETE = "delete_personal_document"
SEARCH = "search_personal_documents"
# The operations the page needs; the search is offered when it is declared too.
OPERATIONS = (ADD, LIST, EXPORT, DELETE)
ROUTE_CLASS_HEADER = "X-Papaia-Route-Class"
CLASS_EXCEEDED = "class_exceeded"
# Documents per page of the list, and pages read at most to find one by its id.
PAGE_SIZE = 50
LOOKUP_PAGES = 20
# Documents per call of the export: one, so each answer stays within its bound.
EXPORT_PAGE = 1
# Adding embeds the text on the server (and extracts a file first), which
# takes longer than a read.
ADD_TIMEOUT = 180.0
EXPORT_TIMEOUT = 30.0
# Searching embeds the query first; a model that is not loaded yet takes seconds.
SEARCH_TIMEOUT = 30.0
# Each passage brings the metadata of its document, and the answer comes twice (text
# and structured), so it may exceed the bound of the other answers.
SEARCH_MAX_BYTES = 2 * 1024 * 1024
SEARCH_LIMIT = 10
MAX_QUERY = 500
MAX_PASSAGE = 2000
# Passages shown per document.
MAX_PASSAGES = 3
MAX_DOCUMENTS = 1000
MAX_TITLE = 500
MAX_FILE_NAME = 200
MAX_TIME = 40
MAX_OFFSET = 128
MAX_CHUNKS = 1_000_000
DOCUMENT_ID = re.compile(r"^[^\x00-\x1f\x7f]{1,255}$")
OFFSET = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
# The random marker of one answer, between whose lines the server puts stored text.
FENCE_MARKER = re.compile(r"^retrieved-data-[0-9a-f]{32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True)
class Source:
    """The catalog entry that offers the personal collection."""

    entry_id: str
    title: Mapping[str, str]
    url: str
    audience: str
    running: bool
    # Class of each operation as the catalog declares it (`data_class_max`).
    classes: Mapping[str, str]
    # Media types of `FILE_TYPES` the server takes as a file (empty: text only).
    file_types: frozenset[str] = frozenset()

    @property
    def data_class(self) -> str:
        return self.classes[LIST]

    @property
    def searchable(self) -> bool:
        return SEARCH in self.classes


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    file_name: str
    size: int | None
    added_at: datetime | None
    chunks: int | None

    @property
    def name(self) -> str:
        """The document in one line, as the list and the dialog name it."""
        return self.title or self.file_name or self.id


@dataclass
class Answer:
    # ok | not_released | unreachable | forbidden | class_exceeded | refused | invalid
    status: str
    correlation_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    error_class: str = ""


@dataclass
class Listing:
    status: str
    documents: list[Document] = field(default_factory=list)
    next_offset: str | None = None
    data_class: str | None = None
    correlation_id: str = ""


@dataclass
class Found:
    """A document a search names, with its passages, the nearest first."""

    document: Document
    passages: list[str] = field(default_factory=list)


@dataclass
class Findings:
    status: str
    documents: list[Found] = field(default_factory=list)
    correlation_id: str = ""


def _text(value: object, limit: int) -> str:
    """One line of at most `limit` characters; anything else is empty."""
    if not isinstance(value, str):
        return ""
    return " ".join(_CONTROL.sub(" ", value).split())[:limit]


def file_types_of(operation: object) -> frozenset[str]:
    """The media types of `FILE_TYPES` the declared `add_personal_document` takes as a file.

    A declaration without a `file` property takes none; one without a list of
    media types takes all of `FILE_TYPES`.
    """
    if not isinstance(operation, Mapping):
        return frozenset()
    schema = operation.get("input_schema")
    properties = schema.get("properties") if isinstance(schema, Mapping) else None
    file = properties.get("file") if isinstance(properties, Mapping) else None
    if not isinstance(file, Mapping):
        return frozenset()
    inner = file.get("properties")
    media = inner.get("media_type") if isinstance(inner, Mapping) else None
    declared = media.get("enum") if isinstance(media, Mapping) else None
    # The catalog reader hands lists on as tuples.
    if not isinstance(declared, (list, tuple)):
        return frozenset(FILE_TYPES)
    return frozenset(t for t in FILE_TYPES if t in declared)


def source_of(catalog: Catalog | None) -> Source | None:
    """The first entry (by id) of kind `mcp` for persons that declares every operation."""
    if catalog is None:
        return None
    for entry in sorted(catalog.entries.values(), key=lambda e: e.id):
        data = entry.data
        address, audience = data.get("address"), data.get("audience")
        if entry.kind != "mcp" or "person" not in (data.get("identity") or ()):
            continue
        if not isinstance(address, str) or not isinstance(audience, str):
            continue
        declared = {
            op.get("name"): op
            for op in data.get("operations") or ()
            if isinstance(op, Mapping) and op.get("via") == "tools"
        }
        classes = {name: op.get("data_class_max") for name, op in declared.items()}
        if not all(isinstance(classes.get(name), str) for name in OPERATIONS):
            continue
        return Source(
            entry_id=entry.id,
            title=dict(data["title"]),
            url=address,
            audience=audience,
            running=entry.state is None or entry.state.value == "running",
            classes={
                name: str(classes[name])
                for name in (*OPERATIONS, SEARCH)
                if isinstance(classes.get(name), str)
            },
            file_types=file_types_of(declared.get(ADD)),
        )
    return None


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > MAX_TIME:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _count(value: object, limit: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        return None
    return value


def parse_document(raw: object) -> Document | None:
    """One document of a listing in the area's shape, or None when it does not fit."""
    if not isinstance(raw, Mapping):
        return None
    did = raw.get("document_id")
    if not isinstance(did, str) or not DOCUMENT_ID.match(did):
        return None
    meta = raw.get("metadata")
    meta = meta if isinstance(meta, Mapping) else {}
    return Document(
        id=did,
        title=_text(raw.get("title"), MAX_TITLE),
        file_name=_text(meta.get("file_name"), MAX_FILE_NAME),
        size=_count(meta.get("bytes"), 1 << 40),
        added_at=_moment(raw.get("added_at")),
        chunks=_count(raw.get("chunks"), MAX_CHUNKS),
    )


def _listing(payload: Mapping[str, Any]) -> Listing:
    raw = payload.get("documents")
    if not isinstance(raw, list):
        return Listing("invalid")
    documents = [d for d in (parse_document(r) for r in raw[:MAX_DOCUMENTS]) if d is not None]
    offset = payload.get("next_offset")
    data_class = payload.get("data_class")
    return Listing(
        "ok",
        documents,
        offset if isinstance(offset, str) and OFFSET.match(offset) else None,
        data_class if isinstance(data_class, str) and len(data_class) <= 32 else None,  # noqa: PLR2004
    )


def _marker(payload: Mapping[str, Any]) -> str | None:
    fence = payload.get("fence")
    marker = fence.get("marker") if isinstance(fence, Mapping) else None
    return marker if isinstance(marker, str) and FENCE_MARKER.match(marker) else None


def _passage(value: object, marker: str | None) -> str:
    """The stored text of a hit without its fence, one line, shortened with an ellipsis."""
    if not isinstance(value, str):
        return ""
    if marker is not None:
        value = value.strip().removeprefix(f"<{marker}>").removesuffix(f"</{marker}>")
    text = _text(value, MAX_PASSAGE + 1)
    return text if len(text) <= MAX_PASSAGE else text[:MAX_PASSAGE].rstrip() + "…"


def findings_of(payload: Mapping[str, Any]) -> Findings:
    """The hits of a search by document, in the server's order (nearest first)."""
    raw = payload.get("results")
    if not isinstance(raw, list):
        return Findings("invalid")
    marker = _marker(payload)
    found: dict[str, Found] = {}
    for hit in raw[:SEARCH_LIMIT]:
        stored = hit.get("payload") if isinstance(hit, Mapping) else None
        document = parse_document(stored)
        if document is None or not isinstance(stored, Mapping):
            continue
        passage = _passage(stored.get("text"), marker)
        if not passage:
            continue
        entry = found.setdefault(document.id, Found(document))
        if len(entry.passages) < MAX_PASSAGES and passage not in entry.passages:
            entry.passages.append(passage)
    return Findings("ok", list(found.values()))


class DocumentsClient:
    """The person's own documents through the tools of the catalog entry, nothing kept."""

    def __init__(
        self,
        settings: Settings,
        http_for: Callable[[str], httpx.AsyncClient],
        keeper: TokenKeeper,
        audit: AuditLog,
        catalog: Callable[[], Catalog | None],
    ) -> None:
        self.s = settings
        self.http_for = http_for
        self.keeper = keeper
        self.audit = audit
        self.catalog = catalog

    def source(self) -> Source | None:
        return source_of(self.catalog())

    def _reachable(self, source: Source) -> bool:
        if source.url.startswith("https://"):
            return True
        return self.s.security_profile != "kritis" and source.url.startswith("http://")

    async def call(
        self,
        session: Session,
        source: Source,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        wait: float | None = None,
        max_bytes: int | None = None,
    ) -> Answer:
        cid = new_correlation_id()
        answer = await self._call(
            session, source, tool, arguments, cid=cid, wait=wait, max_bytes=max_bytes
        )
        # Who, which entry, which tool, which result; never a token, a title or a text.
        access_log.info(
            "sub=%s connection=%s op=%s result=%s",
            session.sub,
            source.entry_id,
            tool,
            answer.status,
        )
        return answer

    async def _call(  # noqa: PLR0911, PLR0913
        self,
        session: Session,
        source: Source,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        cid: str,
        wait: float | None,
        max_bytes: int | None,
    ) -> Answer:
        if not source.running or not self._reachable(source):
            return Answer("unreachable", cid)
        try:
            token = await self.keeper.module_token(session, source.audience)
        except ModuleTokenError as exc:
            if exc.error_class == ErrorClass.FORBIDDEN_OR_NOT_FOUND:
                # No pairing of the area with the entry's audience approved yet.
                return Answer("not_released", cid)
            return Answer("unreachable", cid)
        except OIDCError:
            return Answer("unreachable", cid)
        limit = wait or self.s.module_timeout
        try:
            payload, refused = await asyncio.wait_for(
                call_tool(
                    self.http_for(source.entry_id),
                    source.url,
                    token,
                    tool,
                    arguments,
                    correlation_id=cid,
                    max_bytes=max_bytes or self.s.max_response_bytes,
                    extra_headers={ROUTE_CLASS_HEADER: source.classes[tool]},
                    wait=limit,
                ),
                limit,
            )
        except (Unanswered, TimeoutError, httpx.HTTPError):
            return Answer("unreachable", cid)
        if refused == FORBIDDEN:
            return Answer("forbidden", cid, error_class=refused)
        if refused == CLASS_EXCEEDED:
            return Answer("class_exceeded", cid, error_class=refused)
        if refused is not None:
            return Answer("refused", cid, error_class=refused)
        if not isinstance(payload, dict):
            return Answer("invalid", cid)
        return Answer("ok", cid, payload)

    async def listing(
        self, session: Session, source: Source, offset: str | None = None, limit: int = PAGE_SIZE
    ) -> Listing:
        arguments: dict[str, Any] = {"limit": limit}
        if offset is not None:
            arguments["offset"] = offset
        answer = await self.call(session, source, LIST, arguments)
        if answer.status != "ok":
            return Listing(answer.status, correlation_id=answer.correlation_id)
        listing = _listing(answer.payload)
        listing.correlation_id = answer.correlation_id
        return listing

    async def search(self, session: Session, source: Source, query: str) -> Findings:
        """The nearest passages of the person's own documents; the query is never logged."""
        answer = await self.call(
            session,
            source,
            SEARCH,
            {"query": query, "limit": SEARCH_LIMIT},
            wait=SEARCH_TIMEOUT,
            max_bytes=SEARCH_MAX_BYTES,
        )
        findings = findings_of(answer.payload) if answer.status == "ok" else Findings(answer.status)
        findings.correlation_id = answer.correlation_id
        return findings

    async def find(self, session: Session, source: Source, document_id: str) -> Document | Listing:
        """The person's document with this id, read page by page; else the page answer."""
        offset: str | None = None
        for _ in range(LOOKUP_PAGES):
            page = await self.listing(session, source, offset, limit=100)
            if page.status != "ok":
                return page
            for document in page.documents:
                if document.id == document_id:
                    return document
            offset = page.next_offset
            if offset is None:
                break
        return Listing("missing")

    def _row(
        self,
        session: Session,
        source: Source,
        answer: Answer,
        *,
        operation: str,
        effect: Literal["write", "delete"],
    ) -> None:
        if answer.status == "not_released":
            # Nothing was sent; the refused exchange has its own row.
            return
        result: Literal["allowed", "denied", "error"] = "error"
        if answer.status == "ok":
            result = "allowed"
        elif answer.status in ("forbidden", "class_exceeded"):
            result = "denied"
        self.audit.operation(
            operation=operation,
            effect=effect,
            result=result,
            sub=session.sub,
            role="caller",
            correlation_id=answer.correlation_id,
            # A class outside the kit's shape is no code for the row.
            error_code=(answer.error_class if ERROR_CODE.match(answer.error_class) else "error")
            if answer.error_class
            else None,
            catalog_id=source.entry_id,
        )

    async def add(  # noqa: PLR0913
        self,
        session: Session,
        source: Source,
        *,
        document_id: str,
        title: str,
        metadata: Mapping[str, Any],
        text: str | None = None,
        file: Mapping[str, str] | None = None,
    ) -> Answer:
        """Add a text, or a file the server extracts (only one of the two)."""
        content: dict[str, Any] = {"text": text} if file is None else {"file": dict(file)}
        arguments = {
            **content,
            "document_id": document_id,
            "title": title or None,
            "metadata": dict(metadata),
        }
        answer = await self.call(session, source, ADD, arguments, wait=ADD_TIMEOUT)
        if answer.status == "ok" and answer.payload.get("document_id") != document_id:
            answer.status = "invalid"
        self._row(session, source, answer, operation="add_personal_document", effect="write")
        return answer

    async def delete(self, session: Session, source: Source, document_id: str) -> Answer:
        answer = await self.call(session, source, DELETE, {"document_id": document_id})
        if answer.status == "ok" and not isinstance(answer.payload.get("deleted"), bool):
            answer.status = "invalid"
        self._row(session, source, answer, operation="delete_personal_document", effect="delete")
        return answer

    async def export(self, session: Session, source: Source) -> dict[str, Any] | Answer:
        """Every document with its full text, page by page, within the export bound."""
        documents: list[dict[str, Any]] = []
        offset: str | None = None
        total = 0
        data_class: str | None = None
        limit = self.s.max_export_bytes
        while True:
            arguments: dict[str, Any] = {"limit": EXPORT_PAGE}
            if offset is not None:
                arguments["offset"] = offset
            answer = await self.call(
                session, source, EXPORT, arguments, wait=EXPORT_TIMEOUT, max_bytes=limit
            )
            if answer.status != "ok":
                return answer
            raw = answer.payload.get("documents")
            if not isinstance(raw, list):
                return Answer("invalid", answer.correlation_id)
            for item in raw:
                document = parse_document(item)
                text = item.get("text") if isinstance(item, Mapping) else None
                if document is None or not isinstance(text, str):
                    continue
                total += len(text.encode("utf-8"))
                if total > limit or len(documents) >= MAX_DOCUMENTS:
                    return Answer("too_large", answer.correlation_id)
                documents.append(
                    {
                        "document_id": document.id,
                        "title": document.title or None,
                        "file_name": document.file_name or None,
                        "added_at": document.added_at.isoformat() if document.added_at else None,
                        "text": text,
                    }
                )
            cls = answer.payload.get("data_class")
            data_class = cls if isinstance(cls, str) and len(cls) <= 32 else data_class  # noqa: PLR2004
            nxt = answer.payload.get("next_offset")
            if not isinstance(nxt, str) or not OFFSET.match(nxt) or nxt == offset:
                break
            offset = nxt
        return {
            "format": "papaia-me.personal-documents/1",
            "source": source.entry_id,
            "data_class": data_class or source.data_class,
            "documents": documents,
        }
