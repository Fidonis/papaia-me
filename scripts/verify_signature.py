"""Check a cosign signature of the image with the release key, without cosign.

cosign 2 (`cosign sign --key`) signs a simple signing payload that names the
image repository and the manifest digest; the signature is ECDSA P-256 over
SHA-256 of the exact payload bytes. This check reads that payload, requires the
expected digest and repository, and verifies the signature with the public key.
It is the second, independent check of the release workflow after `cosign
verify`, and lets an operator check a downloaded signature on a host without
cosign (docs/release.md).

Usage:
    uv run python scripts/verify_signature.py --key KEY --digest sha256:<hex>
        --reference ghcr.io/fidonis/papaia-me
        (--download FILE | --payload FILE --signature BASE64)

`--download` reads the output of `cosign download signature <image>@<digest>`
(one JSON object per line); the check passes when at least one entry is a valid
signature by the key. Exit code 0 when verified, 1 otherwise.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import sys
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_SIGNATURE_CHARS = 1024
MAX_REFERENCE_CHARS = 255
MAX_KEY_BYTES = 16 * 1024
MAX_DOWNLOAD_BYTES = 1024 * 1024
SIGNATURE_TYPE = "cosign container image signature"

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# A repository without tag or digest, as cosign writes it into the payload.
_REFERENCE = re.compile(r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)+")
_BASE64 = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_DOWNLOAD_FIELDS = frozenset(
    {"Base64Signature", "Payload", "Cert", "Chain", "Bundle", "RFC3161Timestamp"}
)


class SignatureError(Exception):
    """The signature, its payload or an input is not acceptable."""


def load_public_key(pem: bytes) -> ec.EllipticCurvePublicKey:
    """The release key: an ECDSA P-256 public key in PEM, as `cosign generate-key-pair` writes."""
    if len(pem) > MAX_KEY_BYTES:
        raise SignatureError("public key: file too large")
    try:
        key = serialization.load_pem_public_key(pem)
    except ValueError as exc:
        raise SignatureError("public key: not a PEM public key") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise SignatureError("public key: only ECDSA P-256 keys are accepted")
    return key


def _exact_keys(obj: Any, keys: set[str], where: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise SignatureError(f"payload: {where} is not an object")
    unknown = set(obj) - keys
    if unknown:
        raise SignatureError(f"payload: unknown field {sorted(unknown)[0]!r} in {where}")
    missing = keys - set(obj)
    if missing:
        raise SignatureError(f"payload: missing field {sorted(missing)[0]!r} in {where}")
    return obj


def check_payload(payload: bytes, digest: str, reference: str) -> None:
    """The payload names exactly this digest and this repository."""
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise SignatureError("payload: too large")
    try:
        body = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SignatureError("payload: not JSON") from exc
    top = _exact_keys(body, {"critical", "optional"}, "payload")
    if top["optional"] is not None and not isinstance(top["optional"], dict):
        raise SignatureError("payload: optional is not an object")
    critical = _exact_keys(top["critical"], {"identity", "image", "type"}, "critical")
    if critical["type"] != SIGNATURE_TYPE:
        raise SignatureError("payload: wrong type, not an image signature")
    identity = _exact_keys(critical["identity"], {"docker-reference"}, "identity")
    image = _exact_keys(critical["image"], {"docker-manifest-digest"}, "image")
    if image["docker-manifest-digest"] != digest:
        raise SignatureError("payload: signs another digest")
    if identity["docker-reference"] != reference:
        raise SignatureError("payload: signs another reference")


def verify(
    key: ec.EllipticCurvePublicKey,
    payload: bytes,
    signature_b64: str,
    digest: str,
    reference: str,
) -> None:
    """Raise SignatureError unless the key signed this payload for this digest and repository."""
    if not _DIGEST.fullmatch(digest):
        raise SignatureError("digest: expected sha256:<64 lowercase hex>")
    if len(reference) > MAX_REFERENCE_CHARS or not _REFERENCE.fullmatch(reference):
        raise SignatureError("reference: expected a repository without tag or digest")
    if len(signature_b64) > MAX_SIGNATURE_CHARS or not _BASE64.fullmatch(signature_b64):
        raise SignatureError("signature: not base64")
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except binascii.Error as exc:
        raise SignatureError("signature: not base64") from exc
    check_payload(payload, digest, reference)
    try:
        key.verify(signature, payload, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise SignatureError("signature: does not verify with the key") from exc


def parse_download(text: str) -> list[tuple[bytes, str]]:
    """(payload, base64 signature) of every line `cosign download signature` printed."""
    entries: list[tuple[bytes, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise SignatureError(f"download line {number}: not JSON") from exc
        if not isinstance(obj, dict):
            raise SignatureError(f"download line {number}: not an object")
        unknown = set(obj) - _DOWNLOAD_FIELDS
        if unknown:
            raise SignatureError(f"download line {number}: unknown field {sorted(unknown)[0]!r}")
        signature, payload = obj.get("Base64Signature"), obj.get("Payload")
        if not isinstance(signature, str) or not isinstance(payload, str):
            raise SignatureError(f"download line {number}: Base64Signature and Payload required")
        if len(payload) > 2 * MAX_PAYLOAD_BYTES or not _BASE64.fullmatch(payload):
            raise SignatureError(f"download line {number}: Payload is not base64")
        try:
            entries.append((base64.b64decode(payload, validate=True), signature))
        except binascii.Error as exc:
            raise SignatureError(f"download line {number}: Payload is not base64") from exc
    return entries


def _read(path: Path, limit: int, what: str) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError as exc:
        raise SignatureError(f"{what}: cannot read {path}") from exc
    if len(data) > limit:
        raise SignatureError(f"{what}: file too large")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--key", type=Path, required=True, help="release public key (PEM)")
    parser.add_argument("--digest", required=True, help="manifest digest, sha256:<hex>")
    parser.add_argument("--reference", required=True, help="image repository without tag")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--download", type=Path, help="output of `cosign download signature`")
    source.add_argument("--payload", type=Path, help="simple signing payload (with --signature)")
    parser.add_argument("--signature", help="base64 signature over --payload")
    args = parser.parse_args(argv)
    if args.payload is not None and args.signature is None:
        parser.error("--payload needs --signature")
    if args.download is not None and args.signature is not None:
        parser.error("--signature belongs to --payload")

    try:
        key = load_public_key(_read(args.key, MAX_KEY_BYTES, "public key"))
        if args.payload is not None:
            entries = [(_read(args.payload, MAX_PAYLOAD_BYTES, "payload"), args.signature)]
        else:
            raw = _read(args.download, MAX_DOWNLOAD_BYTES, "download")
            entries = parse_download(raw.decode("utf-8", errors="strict"))
    except (SignatureError, UnicodeDecodeError) as exc:
        print(f"verify-signature: {exc}", file=sys.stderr)
        return 1

    valid = 0
    for payload, signature in entries:
        try:
            verify(key, payload, signature, args.digest, args.reference)
        except SignatureError as exc:
            print(f"verify-signature: entry refused: {exc}", file=sys.stderr)
            continue
        valid += 1
    if valid == 0:
        print(
            f"verify-signature: no valid signature for {args.reference}@{args.digest}",
            file=sys.stderr,
        )
        return 1
    print(f"verify-signature: {args.reference}@{args.digest} verified ({valid} of {len(entries)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
