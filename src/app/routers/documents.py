"""'Meine Dokumente': add, list, export and delete one's own documents (#99).

`/documents` lists the documents of the person's personal collection at the
search server with their data class, and takes a file to add: a text file
(TXT or Markdown, UTF-8), read by the area, and, when the search server
declares files for `add_personal_document`, a PDF, DOCX or ODT file, which the
area checks (type, magic bytes, size) and hands to the server as it is; the
server extracts its text. The page exists only while the catalog declares the personal
operations (`app.core.documents.source_of`); otherwise it is "Nicht gefunden"
like any unknown address.

While the catalog also declares `search_personal_documents`, `/documents/search`
searches the person's own documents by meaning and shows the nearest passages on
the same page (#106). The query comes in the body of a POST: in an address it
would reach the browser's history and the access logs.

Adding is reversible within the kit's window: "Rückgängig" deletes the
document again. Deleting one document asks first (pattern 5) and names it.
The export needs a sign-in at most five minutes old (ME-33) and streams one
JSON file built for the download only. The server checks every call itself
with the person's token; the area sends no person and no collection.

An upload is read in memory only: its size is checked before the form is
parsed and stays below the bound from which the form parser would spill to a
temporary file, so no byte of it touches a disk of the area.
"""

from __future__ import annotations

import base64
import io
import json
import time
import unicodedata
import uuid
import zipfile
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import FormData, UploadFile

from app.auth import fresh
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core import documents, states
from app.core.clock import told
from app.core.documents import Answer, Document, DocumentsClient, Findings, Listing, Source
from app.core.text import pick
from app.i18n import gettext_for
from app.web import (
    data_class_title,
    error_page,
    lang_of,
    not_found_page,
    render,
    require_session,
    time_zone_of,
    translator,
)

router = APIRouter()

PAGE = "/documents"
DELETE = "/documents/delete"
UNDO = "/documents/undo"
SEARCH = "/documents/search"
EXPORT = "/documents/export"
EXPORT_FILE = "/documents/export.json"
NO_STORE = {"Cache-Control": "no-store"}
# Final operations of this page and their dialog (MF-10, ui/write-actions.yaml).
CONFIRM = {documents.DELETE: "muster_5"}
UNDO_KEY = "documents"
# Below the form parser's 1 MiB in memory: an upload never reaches a temporary file.
MAX_FILE_BYTES = 1_000_000
# The other fields and the multipart frame around the file.
MAX_BODY_BYTES = MAX_FILE_BYTES + 16 * 1024
FIELD_MAX = 300
TITLE_MAX = 200
UPLOAD_FIELDS = frozenset({"csrf_token", "file", "title", "_idempotency"})
SEARCH_FIELDS = frozenset({"csrf_token", "q"})
DELETE_FIELDS = frozenset({"csrf_token", "_confirmed", "document"})
UNDO_FIELDS = frozenset({"csrf_token", "_action", "_etag"})
EXPORT_FIELDS = frozenset({"csrf_token", "ticket"})
# Text formats the area reads itself.
FORMATS = {".txt": "text/plain", ".md": "text/markdown", ".markdown": "text/markdown"}
# Files the search server extracts, offered only when it declares them.
FILE_FORMATS = {".pdf": documents.PDF, ".docx": documents.DOCX, ".odt": documents.ODT}
FORMAT_NAMES = {documents.PDF: "PDF", documents.DOCX: "DOCX", documents.ODT: "ODT"}
# Refusals of a file by the search server that the page explains.
FILE_REFUSALS = frozenset(
    {"no_text", "unsupported_file", "file_too_large", "extraction_unavailable", "extraction_failed"}
)
_CONTROL = {"Cc", "Cf", "Co", "Cs", "Cn"}
_ALLOWED_CONTROL = "\n\t"


def _client(request: Request) -> DocumentsClient:
    client: DocumentsClient = request.app.state.documents
    return client


def available(request: Request) -> bool:
    """The page exists: the catalog declares the personal operations (navigation row)."""
    client: DocumentsClient | None = getattr(request.app.state, "documents", None)
    return client is not None and client.source() is not None


def _source(request: Request) -> Source | None:
    return _client(request).source()


def _formats(source: Source) -> dict[str, str]:
    """File name suffix -> media type of every file the page takes for this server."""
    files = {k: v for k, v in FILE_FORMATS.items() if v in source.file_types}
    return {**files, **FORMATS}


def _format_list(source: Source) -> str:
    """The formats in one line, e.g. "PDF, DOCX, ODT, TXT, Markdown"."""
    names = [FORMAT_NAMES[t] for t in documents.FILE_TYPES if t in source.file_types]
    return ", ".join([*names, "TXT", "Markdown"])


def _no_store(response: Response) -> Response:
    response.headers.update(NO_STORE)
    return response


def _too_large(request: Request) -> bool:
    if request.headers.get("transfer-encoding") is not None:
        # The server reads a chunked body to its end, whatever length it also claims.
        return True
    raw = request.headers.get("content-length")
    if raw is None or not raw.isdigit():
        # Browsers send the length of a form; a body without it is not read.
        return True
    return int(raw) > MAX_BODY_BYTES


# -- reading --------------------------------------------------------------------------


def _size(n: int | None, lang: str) -> str:
    if n is None:
        return ""
    if n < 1024:  # noqa: PLR2004
        return f"{n} B"
    kib = f"{n / 1024:.1f}"
    return (kib.replace(".", ",") if lang == "de" else kib) + " KB"


def _found(findings: Findings | None, lang: str, time_zone: str) -> list[dict[str, Any]] | None:
    """The documents a search names, each as a list row with its passages."""
    if findings is None or findings.status != "ok":
        return None
    return [
        {**_row(f.document, lang, time_zone), "passages": f.passages} for f in findings.documents
    ]


def _row(document: Document, lang: str, time_zone: str) -> dict[str, Any]:
    at = document.added_at
    known = told(at, lang=lang, time_zone=time_zone) if at is not None else None
    return {
        "document": document,
        "size": _size(document.size, lang),
        "added": known.day if known is not None else "",
    }


def _notice(
    answer: Answer | Listing | Findings, lang: str, title: str, *, writing: bool
) -> states.Notice:
    """What a refused or failed call means for the person, in the kit's words."""
    _ = gettext_for(lang)
    if answer.status == "not_released":
        return states.Notice(
            "info",
            _("My area may not yet use %(connection)s for you.") % {"connection": title},
            _("Your IT has to approve this once."),
        )
    if answer.status == "class_exceeded":
        return states.Notice(
            "error",
            _("%(connection)s does not release these documents to My area.")
            % {"connection": title},
            _("Nothing was changed."),
            _("Ask your IT to check the data class of the connection."),
            answer.correlation_id,
        )
    if (
        isinstance(answer, Answer)
        and answer.status == "refused"
        and answer.error_class in FILE_REFUSALS
    ):
        return states.Notice(
            "error",
            _file_refusal(answer.error_class, _),
            _("Nothing was changed."),
            "",
            answer.correlation_id,
        )
    if answer.status == "refused":
        return states.Notice(
            "error",
            _("%(connection)s refused the request.") % {"connection": title},
            _("Nothing was changed."),
            "",
            answer.correlation_id,
        )
    return states.stopped(lang, title, writing=writing, correlation_id=answer.correlation_id)


def _file_refusal(code: str, _: Callable[[str], str]) -> str:
    return {
        "no_text": _(
            "No text could be found in the file. A scanned document needs text recognition first."
        ),
        "unsupported_file": _(
            "The file could not be read. It may be damaged or protected by a password."
        ),
        "file_too_large": _("The file is too large for the search server."),
        "extraction_unavailable": _(
            "The search server cannot read files at the moment. Text files still work."
        ),
        "extraction_failed": _(
            "The search server cannot read files at the moment. Text files still work."
        ),
    }[code]


def _outcome(session: Session, lang: str) -> tuple[dict[str, Any] | None, states.Notice | None]:
    """What the last write of this page left: added with undo, deleted, or a notice."""
    _ = gettext_for(lang)
    flash = session.flash.pop(PAGE, None)
    if isinstance(flash, str):
        # A notice of the fresh sign-in (e.g. an export that already ran).
        return None, states.Notice("info", _(flash))
    if not isinstance(flash, Mapping):
        return None, None
    kind = flash.get("kind")
    if kind == "added":
        offered = session.undo.get(UNDO_KEY)
        undo = None
        if offered is not None and states.within_window(offered[1]):
            undo = {"action": UNDO, "label": states.pattern(lang, "undo")}
        return {"text": _("Added."), "undo": undo, "receipt": None}, None
    if kind == "deleted":
        text = _("Deleted. Reference: %(id)s") % {"id": flash.get("cid", "")}
        return {"text": text, "undo": None, "receipt": None}, None
    if kind == "undone":
        return {"text": states.pattern(lang, "undone"), "undo": None, "receipt": None}, None
    return None, None


def _list_page(  # noqa: PLR0913
    request: Request,
    session: Session,
    source: Source,
    listing: Listing,
    *,
    status_code: int = 200,
    notice: states.Notice | None = None,
    error: str = "",
    typed_title: str = "",
    offset: str | None = None,
    query: str = "",
    findings: Findings | None = None,
    search_error: str = "",
) -> Response:
    lang, zone = lang_of(request, session), time_zone_of(request, session)
    title = pick(source.title, lang)
    outcome = None
    if notice is None:
        outcome, notice = _outcome(session, lang)
    if notice is None and listing.status != "ok":
        notice = _notice(listing, lang, title, writing=False)
    data_class = listing.data_class or source.data_class
    more = None
    if listing.status == "ok" and listing.next_offset:
        more = PAGE + "?" + "after=" + listing.next_offset
    response = render(
        request,
        "documents.html",
        session,
        status_code,
        connection=title,
        data_class=pick(data_class_title(data_class), lang),
        rows=[_row(d, lang, zone) for d in listing.documents],
        loaded=listing.status == "ok",
        more=more,
        continued=offset is not None,
        notice=notice,
        outcome=outcome,
        error=error,
        typed_title=typed_title,
        idempotency_key=str(uuid.uuid4()),
        # The undo form of the kit's toast posts a version; adding has none.
        form_etag="",
        max_kb=MAX_FILE_BYTES // 1000,
        files=bool(source.file_types),
        formats=_format_list(source),
        accept=",".join([*_formats(source), *sorted(set(_formats(source).values()))]),
        writable=listing.status == "ok",
        # Kept beside a failed search, so the person can send the query again.
        searchable=source.searchable and (listing.status == "ok" or bool(query)),
        search_max=documents.MAX_QUERY,
        query=query,
        found=_found(findings, lang, zone),
        search_error=search_error,
    )
    return _no_store(response)


@router.get(PAGE)
async def documents_page(request: Request) -> Response:
    session = require_session(request)
    source = _source(request)
    if source is None:
        return not_found_page(request)
    params = request.query_params
    if set(params.keys()) - {"after"} or len(params.getlist("after")) > 1:
        return not_found_page(request)
    offset = params.get("after")
    if offset is not None and not documents.OFFSET.match(offset):
        return not_found_page(request)
    listing = await _client(request).listing(session, source, offset)
    status = _read_status(listing.status)
    return _list_page(request, session, source, listing, status_code=status, offset=offset)


def _read_status(status: str) -> int:
    """The page's status for the result of a read."""
    if status in ("ok", "not_released"):
        return 200
    return {"forbidden": 403, "class_exceeded": 502, "refused": 502}.get(status, 503)


# -- searching ------------------------------------------------------------------------


@router.get(SEARCH)
async def search_again(request: Request) -> Response:
    """The address of a result page opened again: the query is not in it, so the list."""
    require_session(request)
    source = _source(request)
    if source is None or not source.searchable:
        return not_found_page(request)
    return RedirectResponse(PAGE, 303)


@router.post(SEARCH)
async def search(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    source = _source(request)
    if source is None or not source.searchable:
        return not_found_page(request)
    form = await request.form(max_files=0, max_fields=len(SEARCH_FIELDS))
    items = form.multi_items()
    values = {k: v for k, v in items if isinstance(v, str)}
    if not csrf_ok(request, session, values.get("csrf_token", "")):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if set(form.keys()) - SEARCH_FIELDS or len(values) != len(items):
        return error_page(request, 400, _("Error"), _("The request failed."))
    client = _client(request)
    query = " ".join(values.get("q", "").split())
    if not query or len(query) > documents.MAX_QUERY:
        error = (
            _("At most %(max)s characters.") % {"max": documents.MAX_QUERY}
            if query
            else _("Please enter what you are looking for.")
        )
        listing = await client.listing(session, source)
        return _list_page(
            request,
            session,
            source,
            listing,
            status_code=422,
            query=query[: documents.MAX_QUERY],
            search_error=error,
        )
    findings = await client.search(session, source, query)
    listing = await client.listing(session, source)
    notice = None
    if findings.status != "ok":
        notice = _notice(findings, lang, pick(source.title, lang), writing=False)
    return _list_page(
        request,
        session,
        source,
        listing,
        status_code=_read_status(findings.status),
        notice=notice,
        query=query,
        findings=findings,
    )


# -- adding ---------------------------------------------------------------------------


def _file_name(raw: str | None) -> str:
    """The last part of the name the browser sent, one line, bounded; never a path."""
    name = PureWindowsPath(PurePosixPath(raw or "").name).name
    cleaned = "".join(ch for ch in name if unicodedata.category(ch) not in _CONTROL)
    return " ".join(cleaned.split())[: documents.MAX_FILE_NAME]


def _suffix(name: str) -> str:
    dot = name.rfind(".")
    return name[dot:].lower() if dot > 0 else ""


def _plain(data: bytes) -> tuple[str, str | None]:
    """The file as text and the error code, or None when it is a text the area takes."""
    if not data:
        return "", "empty"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "", "encoding"
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Control characters mark a binary file; format characters (soft hyphen, joiners)
    # belong to ordinary text and stay.
    if any(ch not in _ALLOWED_CONTROL and unicodedata.category(ch) == "Cc" for ch in text):
        return "", "binary"
    if not text.strip():
        return "", "empty"
    return text, None


def _matches(data: bytes, mime: str) -> bool:
    """Whether a file the server extracts is of its type (magic bytes, read in memory)."""
    if mime == documents.PDF:
        return b"%PDF-" in data[:1024]
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if mime == documents.DOCX:
                return "[Content_Types].xml" in names and "word/document.xml" in names
            return _odt_mimetype(archive) == documents.ODT.encode()
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        KeyError,
        ValueError,
        RuntimeError,  # an encrypted entry
    ):
        return False


def _odt_mimetype(archive: zipfile.ZipFile) -> bytes:
    """The content of the `mimetype` entry, empty when it is not stored as ODF demands.

    A packed entry is never unpacked: some methods unpack without bound, whatever
    size the archive claims for the entry.
    """
    if "mimetype" not in archive.namelist():
        return b""
    entry = archive.getinfo("mimetype")
    if entry.compress_type != zipfile.ZIP_STORED or entry.compress_size > 64:  # noqa: PLR2004
        return b""
    return archive.read(entry).strip()


def _upload_error(code: str, _: Callable[[str], str], formats: str = "") -> str:
    return {
        "missing": _("Please choose a file."),
        "format": _("Only these files can be added: %(formats)s.") % {"formats": formats}
        if formats
        else _("Only text files (TXT or Markdown) can be added here for now."),
        "mismatch": _("The content of the file does not match its type."),
        "too_large": _("The file is larger than %(kb)s KB.") % {"kb": MAX_FILE_BYTES // 1000},
        "encoding": _("The file is not a text in UTF-8."),
        "binary": _("The file contains characters that do not belong in a text."),
        "empty": _("The file is empty."),
        "title": _("At most %(max)s characters.") % {"max": TITLE_MAX},
    }[code]


def _upload(
    request: Request, session: Session, form: FormData
) -> tuple[dict[str, str], UploadFile | None] | Response:
    """The form's fields and its file; 403 without the form token, 400 for a form that
    is not this one."""
    _ = translator(request)
    items = form.multi_items()
    values = {k: v for k, v in items if isinstance(v, str)}
    files = [v for k, v in items if k == "file" and isinstance(v, UploadFile)]
    if not csrf_ok(request, session, values.get("csrf_token", "")):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if (
        set(form.keys()) - UPLOAD_FIELDS
        or len(values) + len(files) != len(items)
        or len(files) > 1
        or any(len(v) > FIELD_MAX for v in values.values())
    ):
        return error_page(request, 400, _("Error"), _("The request failed."))
    return values, files[0] if files else None


def _document_id(raw: str) -> str:
    """The form's own id, so a second submit of the same form replaces, never doubles."""
    try:
        if str(uuid.UUID(raw)) == raw:
            return raw
    except ValueError:
        pass
    return str(uuid.uuid4())


@router.post(PAGE)
async def add(request: Request) -> Response:  # noqa: PLR0911
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    source = _source(request)
    if source is None:
        return not_found_page(request)
    client = _client(request)

    async def again(code: str, title: str = "", status: int = 422) -> Response:
        listing = await client.listing(session, source)
        return _list_page(
            request,
            session,
            source,
            listing,
            status_code=status,
            error=_upload_error(code, _, _format_list(source) if source.file_types else ""),
            typed_title=title,
        )

    if _too_large(request):
        return await again("too_large", status=413)
    form = await request.form(max_files=1, max_fields=len(UPLOAD_FIELDS) + 2)
    try:
        parsed = _upload(request, session, form)
        if isinstance(parsed, Response):
            return parsed
        values, upload = parsed
        title = " ".join(values.get("title", "").split())
        if len(title) > TITLE_MAX:
            return await again("title", title[:TITLE_MAX])
        if upload is None or not upload.filename:
            return await again("missing", title)
        name = _file_name(upload.filename)
        mime = _formats(source).get(_suffix(name))
        if mime is None:
            return await again("format", title)
        data = await upload.read(MAX_FILE_BYTES + 1)
    finally:
        await form.close()
    if len(data) > MAX_FILE_BYTES:
        return await again("too_large", title, status=413)
    content: dict[str, Any]
    if mime in FORMATS.values():
        text, code = _plain(data)
        if code is not None:
            return await again(code, title)
        content = {"text": text}
    else:
        if not data:
            return await again("empty", title)
        if not _matches(data, mime):
            return await again("mismatch", title)
        # The search server extracts the text; the area keeps nothing of the file.
        encoded = base64.b64encode(data).decode("ascii")
        content = {"file": {"name": name, "content_base64": encoded, "media_type": mime}}
    document_id = _document_id(values.get("_idempotency", ""))
    answer = await client.add(
        session,
        source,
        document_id=document_id,
        title=title or name,
        metadata={"source": "me", "file_name": name, "mime": mime, "bytes": len(data)},
        **content,
    )
    if answer.status == "ok":
        session.undo[UNDO_KEY] = ({"document_id": document_id}, states.now())
        session.flash[PAGE] = {"kind": "added"}
        return RedirectResponse(PAGE, 303)
    if answer.status == "forbidden":
        return not_found_page(request)
    listing = await client.listing(session, source)
    notice = _notice(answer, lang, pick(source.title, lang), writing=True)
    return _list_page(
        request, session, source, listing, status_code=502, notice=notice, typed_title=title
    )


@router.post(UNDO)
async def undo(request: Request) -> Response:
    """'Rückgängig' after adding: deletes the document again within the window (MF-21)."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    source = _source(request)
    if source is None:
        return not_found_page(request)
    form = await request.form(max_files=0, max_fields=len(UNDO_FIELDS))
    values = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    if not csrf_ok(request, session, values.get("csrf_token", "")):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if set(form.keys()) - UNDO_FIELDS or values.get("_action") != "undo":
        return error_page(request, 400, _("Error"), _("The request failed."))
    offered = session.undo.pop(UNDO_KEY, None)
    client = _client(request)
    if offered is None or not states.within_window(offered[1]):
        listing = await client.listing(session, source)
        notice = states.undo_expired(lang, _)
        return _list_page(request, session, source, listing, status_code=409, notice=notice)
    answer = await client.delete(session, source, str(offered[0]["document_id"]))
    if answer.status == "ok":
        session.flash[PAGE] = {"kind": "undone"}
        return RedirectResponse(PAGE, 303)
    listing = await client.listing(session, source)
    notice = _notice(answer, lang, pick(source.title, lang), writing=True)
    return _list_page(request, session, source, listing, status_code=502, notice=notice)


# -- deleting -------------------------------------------------------------------------


async def _document(
    request: Request, session: Session, document_id: str
) -> tuple[Source, Document] | Response:
    """The person's document by its id, or "Nicht gefunden" alike for unknown and foreign."""
    source = _source(request)
    if source is None or not documents.DOCUMENT_ID.match(document_id):
        return not_found_page(request)
    found = await _client(request).find(session, source, document_id)
    if isinstance(found, Document):
        return source, found
    if found.status in ("missing", "forbidden"):
        return not_found_page(request)
    lang = lang_of(request, session)
    notice = _notice(found, lang, pick(source.title, lang), writing=False)
    status = 200 if found.status == "not_released" else 503
    return _list_page(request, session, source, found, status_code=status, notice=notice)


@router.get(DELETE)
async def delete_confirm(request: Request) -> Response:
    """Pattern 5 as its own page: the document named by its title (MF-10)."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    params = request.query_params
    if set(params.keys()) != {"document"} or len(params.getlist("document")) != 1:
        return not_found_page(request)
    found = await _document(request, session, params["document"])
    if isinstance(found, Response):
        return found
    _source_, document = found
    sentence = _(
        "“%(document)s” will be deleted for good. Searches in your name no longer find it."
    )
    response = render(
        request,
        "confirm.html",
        session,
        title=_("Delete document?"),
        final="muster_5",
        integration="",
        function="",
        object=document.name,
        sentence=sentence % {"document": document.name},
        action=DELETE,
        back=PAGE,
        hidden={"document": document.id},
        labels={
            "integration": states.pattern(lang, "confirm_integration"),
            "function": states.pattern(lang, "confirm_function"),
            "object": states.pattern(lang, "confirm_object"),
            "cancel": states.pattern(lang, "cancel"),
            "submit": _("Delete for good"),
        },
    )
    return _no_store(response)


@router.post(DELETE)
async def delete(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = await request.form(max_files=0, max_fields=len(DELETE_FIELDS))
    items = form.multi_items()
    values = {k: v for k, v in items if isinstance(v, str)}
    if not csrf_ok(request, session, values.get("csrf_token", "")):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if set(form.keys()) - DELETE_FIELDS or len(values) != len(items):
        return error_page(request, 400, _("Error"), _("The request failed."))
    document_id = values.get("document", "")
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(DELETE + "?" + _query(document_id), 303)
    found = await _document(request, session, document_id)
    if isinstance(found, Response):
        return found
    source, document = found
    answer = await _client(request).delete(session, source, document.id)
    if answer.status == "ok":
        session.flash[PAGE] = {"kind": "deleted", "cid": answer.correlation_id}
        return RedirectResponse(PAGE, 303)
    if answer.status == "forbidden":
        return not_found_page(request)
    listing = await _client(request).listing(session, source)
    notice = _notice(answer, lang, pick(source.title, lang), writing=True)
    return _list_page(request, session, source, listing, status_code=502, notice=notice)


def _query(document_id: str) -> str:
    return urlencode({"document": document_id[:255]})


# -- export ---------------------------------------------------------------------------


@router.get(EXPORT)
async def export_page(request: Request, ticket: str = "") -> Response:
    session = require_session(request)
    if _source(request) is None:
        return not_found_page(request)
    action = fresh.ACTIONS["export_documents"]
    ticket = ticket[:128]
    waiting = bool(ticket) and fresh.waiting(session, action.id, ticket)
    _ = gettext_for(lang_of(request, session))
    return render(
        request,
        "confirm_export.html",
        session,
        crumbs=[{"label": _("My documents"), "href": PAGE}, {"label": _(action.label)}],
        action_label=action.label,
        run=EXPORT_FILE,
        cancel=action.origin,
        ticket=ticket if waiting else "",
        documents=True,
    )


@router.post(EXPORT_FILE)
async def export_file(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    source = _source(request)
    if source is None:
        return not_found_page(request)
    form = await request.form(max_files=0, max_fields=len(EXPORT_FIELDS))
    values = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    if (
        set(form.keys()) - EXPORT_FIELDS
        or any(len(v) > 128 for v in values.values())  # noqa: PLR2004
        or not csrf_ok(request, session, values.get("csrf_token", ""))
    ):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    stand_in = fresh.gate(request, session, "export_documents", values.get("ticket", ""))
    if stand_in is not None:
        return stand_in
    document = await _client(request).export(session, source)
    if isinstance(document, Answer):
        listing = await _client(request).listing(session, source)
        if document.status == "too_large":
            notice = states.Notice(
                "error",
                _("The export is larger than this area may deliver at once."),
                _("Nothing was exported."),
                _("Delete documents you no longer need, or ask your IT."),
                document.correlation_id,
            )
        else:
            notice = _notice(document, lang, pick(source.title, lang), writing=False)
        return _list_page(request, session, source, listing, status_code=502, notice=notice)
    fresh.carried_out(request, session, "export_documents")
    name = time.strftime("meine-dokumente-%Y-%m-%d.json")
    return Response(
        json.dumps(document, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"', **NO_STORE},
    )
