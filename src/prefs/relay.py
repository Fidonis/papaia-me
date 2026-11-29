"""Hand-over of me-web's audit rows to `prefs` (one audit source, one outbox).

papaia Me is one audit source, `papaia-me`, and papaia-audit numbers rows per
source (`source_seq`, gapless). Two outboxes under one source would each count
from 1, so papaia-audit would take one side's rows for repeats of the other's
and drop them. Me therefore has exactly one outbox: the kit outbox in
`prefs-db`. me-web has no database and no volume (ME-36-A1); it hands each of
its rows to `prefs` over the internal call `POST /internal/v1/audit/rows`, and
`prefs` queues them in the same outbox and the same sequence as its own rows.

Authentication: me-web signs the exact request body with the private key of
the `papaia-me` source certificate (the one it already holds for the audit
reads); `prefs` verifies the signature with the public key of the same
certificate (`PREFS_AUDIT_CERT_FILE`, the one it delivers with). Only a holder
of the source key, whom papaia-audit trusts for this source anyway, can hand
over rows. A body carries a random `relay_id` and its `issued_at` time: `prefs`
refuses a body older or newer than `MAX_SKEW` seconds and stores each
`relay_id` once, so a replayed or repeated body adds no row.

The body names no secret; its rows are checked against the kit's schema on
both sides, and `prefs` accepts only the writer `papaia-me/me-web` here. The
signature, not the transport, authenticates the call, so it goes to
`ME_PREFS_URL` as it is (`http://prefs:8080` inside the platform network in
the core profile, also under `kritis`); a row carries identifiers, never a value.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa

RELAY_PATH = "/internal/v1/audit/rows"
SIGNATURE_HEADER = "X-Papaia-Audit-Signature"
# The one writer whose rows prefs takes over this call.
ME_WEB_WRITER = "papaia-me/me-web"
MAX_RELAY_BYTES = 64 * 1024
MAX_RELAY_ROWS = 50
# Seconds a body may be older or newer than the receiver's clock.
MAX_SKEW = 300
# Seconds a relay id is kept; longer than MAX_SKEW, so a replay is always a repeat.
KEEP_RELAY_IDS = 24 * 3600
_RELAY_ID = re.compile(r"[A-Za-z0-9_-]{22,64}")
_KEYS = frozenset({"relay_id", "issued_at", "rows"})
_MAX_SIGNATURE = 1024

SigningKey = ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey
VerifyingKey = ec.EllipticCurvePublicKey | rsa.RSAPublicKey | ed25519.Ed25519PublicKey


class RelayError(ValueError):
    """A body or a key that cannot be used; `reason` is a code, never a value."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Relay:
    relay_id: str
    issued_at: int
    rows: tuple[dict[str, Any], ...]


def new_relay_id() -> str:
    return secrets.token_urlsafe(24)


def encode(rows: Sequence[dict[str, Any]], *, relay_id: str, issued_at: int) -> bytes:
    if not 1 <= len(rows) <= MAX_RELAY_ROWS:
        raise RelayError("relay.rows")
    body = {"relay_id": relay_id, "issued_at": issued_at, "rows": list(rows)}
    return json.dumps(
        body, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ValueError("non-standard JSON constant")


def decode(body: bytes, *, now: float) -> Relay:
    """The relay in `body`; `RelayError` names what is wrong, never a value."""
    if len(body) > MAX_RELAY_BYTES:
        raise RelayError("relay.too_large")
    try:
        data = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise RelayError("relay.not_json") from None
    if not isinstance(data, dict) or set(data) != _KEYS:
        raise RelayError("relay.shape")
    relay_id, issued_at, rows = data["relay_id"], data["issued_at"], data["rows"]
    if not isinstance(relay_id, str) or not _RELAY_ID.fullmatch(relay_id):
        raise RelayError("relay.relay_id")
    if not isinstance(issued_at, int) or isinstance(issued_at, bool):
        raise RelayError("relay.issued_at")
    if abs(now - issued_at) > MAX_SKEW:
        raise RelayError("relay.stale")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_RELAY_ROWS:
        raise RelayError("relay.rows")
    if not all(isinstance(row, dict) for row in rows):
        raise RelayError("relay.rows")
    return Relay(relay_id, issued_at, tuple(rows))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    if len(text) > _MAX_SIGNATURE or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise RelayError("relay.signature")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise RelayError("relay.signature") from None


def sign(key: SigningKey, body: bytes) -> str:
    """Signature of `body` (ECDSA or RSA-PSS with SHA-256, or Ed25519), base64url."""
    if isinstance(key, ec.EllipticCurvePrivateKey):
        return _b64(key.sign(body, ec.ECDSA(hashes.SHA256())))
    if isinstance(key, rsa.RSAPrivateKey):
        return _b64(key.sign(body, _pss(), hashes.SHA256()))
    return _b64(key.sign(body))


def verify(key: VerifyingKey, body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    try:
        raw = _unb64(signature)
        if isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(raw, body, ec.ECDSA(hashes.SHA256()))
        elif isinstance(key, rsa.RSAPublicKey):
            key.verify(raw, body, _pss(), hashes.SHA256())
        else:
            key.verify(raw, body)
    except (InvalidSignature, RelayError, ValueError):
        return False
    return True


def _pss() -> padding.PSS:
    return padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH)


def load_signing_key(key_file: Path, cert_file: Path) -> SigningKey:
    """The source key, checked against its certificate; `RelayError` names the kind only."""
    try:
        key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        raise RelayError("relay.key_unreadable") from None
    if not isinstance(
        key, ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey
    ):
        raise RelayError("relay.key_type")
    public = load_verifying_key(cert_file)
    raw = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    if key.public_key().public_bytes(*raw) != public.public_bytes(*raw):
        raise RelayError("relay.key_mismatch")
    return key


def load_verifying_key(cert_file: Path) -> VerifyingKey:
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        key = cert.public_key()
    except (OSError, ValueError, UnsupportedAlgorithm):
        raise RelayError("relay.certificate_unreadable") from None
    if not isinstance(key, ec.EllipticCurvePublicKey | rsa.RSAPublicKey | ed25519.Ed25519PublicKey):
        raise RelayError("relay.key_type")
    return key


class _Reloading:
    """Re-reads its files when they change (`papaia-ctl audit cert` replaces them)."""

    def __init__(self, *paths: Path) -> None:
        self._paths = paths
        self._lock = threading.Lock()
        self._stamp: tuple[tuple[int, int], ...] | None = None

    def _changed(self) -> tuple[tuple[int, int], ...] | None:
        try:
            stats = tuple(p.stat() for p in self._paths)
        except OSError:
            raise RelayError("relay.files_unreadable") from None
        stamp = tuple((s.st_mtime_ns, s.st_size) for s in stats)
        return None if stamp == self._stamp else stamp


class Signer(_Reloading):
    """me-web's side: the private key of the source certificate in `folder`."""

    def __init__(self, folder: Path) -> None:
        self.key_file, self.cert_file = folder / "client.key", folder / "client.crt"
        super().__init__(self.key_file, self.cert_file)
        self._key = self._load()

    def _load(self) -> SigningKey:
        stamp = self._changed()
        key = load_signing_key(self.key_file, self.cert_file)
        self._stamp = stamp
        return key

    def sign(self, body: bytes) -> str:
        with self._lock:
            if self._changed() is not None:
                self._key = self._load()
            return sign(self._key, body)


class Verifier(_Reloading):
    """prefs' side: the public key of its source certificate."""

    def __init__(self, cert_file: Path) -> None:
        self.cert_file = cert_file
        super().__init__(cert_file)
        self._key = self._load()

    def _load(self) -> VerifyingKey:
        stamp = self._changed()
        key = load_verifying_key(self.cert_file)
        self._stamp = stamp
        return key

    def verify(self, body: bytes, signature: str | None) -> bool:
        with self._lock:
            if self._changed() is not None:
                self._key = self._load()
            return verify(self._key, body, signature)
