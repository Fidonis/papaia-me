"""scripts/verify_signature.py: cosign signatures of the image, checked with the release key."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

import verify_signature as vs

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/verify_signature.py"
FIXTURE = ROOT / "tests/fixtures/cosign"
FIXTURE_DIGEST = "sha256:d82c2ab94640ded77cf76514ce6a84870761105058a4a9e51b05a8a79be97a6c"
FIXTURE_REFERENCE = "registry:5000/test/busybox"
ME_REFERENCE = "ghcr.io/fidonis/papaia-me"
ME_DIGEST = "sha256:" + "4e" * 32


def fixture_signature() -> str:
    manifest = json.loads((FIXTURE / "signature-manifest.json").read_text())
    annotation: str = manifest["layers"][0]["annotations"]["dev.cosignproject.cosign/signature"]
    return annotation


def fixture_payload() -> bytes:
    return (FIXTURE / "payload.json").read_bytes()


def fixture_key() -> bytes:
    return (FIXTURE / "cosign.pub").read_bytes()


def simple_signing(digest: str, reference: str) -> bytes:
    body = {
        "critical": {
            "identity": {"docker-reference": reference},
            "image": {"docker-manifest-digest": digest},
            "type": "cosign container image signature",
        },
        "optional": None,
    }
    return json.dumps(body, separators=(",", ":")).encode()


def new_key() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return key, pem


def sign(key: ec.EllipticCurvePrivateKey, payload: bytes) -> str:
    return base64.b64encode(key.sign(payload, ec.ECDSA(hashes.SHA256()))).decode()


def download_line(payload: bytes, signature: str) -> str:
    """One line as `cosign download signature` prints it."""
    return json.dumps(
        {
            "Base64Signature": signature,
            "Payload": base64.b64encode(payload).decode(),
            "Cert": None,
            "Chain": None,
            "Bundle": None,
            "RFC3161Timestamp": None,
        }
    )


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


# --- real cosign output ----------------------------------------------------


def test_the_real_cosign_signature_verifies() -> None:
    key = vs.load_public_key(fixture_key())
    vs.verify(key, fixture_payload(), fixture_signature(), FIXTURE_DIGEST, FIXTURE_REFERENCE)


def test_one_changed_payload_byte_fails() -> None:
    key = vs.load_public_key(fixture_key())
    payload = fixture_payload().replace(b'"optional":null', b'"optional": null')
    with pytest.raises(vs.SignatureError, match="signature"):
        vs.verify(key, payload, fixture_signature(), FIXTURE_DIGEST, FIXTURE_REFERENCE)


def test_another_key_fails() -> None:
    _, pem = new_key()
    with pytest.raises(vs.SignatureError, match="signature"):
        vs.verify(
            vs.load_public_key(pem),
            fixture_payload(),
            fixture_signature(),
            FIXTURE_DIGEST,
            FIXTURE_REFERENCE,
        )


def test_a_signature_for_another_digest_fails() -> None:
    key = vs.load_public_key(fixture_key())
    with pytest.raises(vs.SignatureError, match="digest"):
        vs.verify(key, fixture_payload(), fixture_signature(), ME_DIGEST, FIXTURE_REFERENCE)


def test_a_signature_for_another_repository_fails() -> None:
    key = vs.load_public_key(fixture_key())
    with pytest.raises(vs.SignatureError, match="reference"):
        vs.verify(key, fixture_payload(), fixture_signature(), FIXTURE_DIGEST, ME_REFERENCE)


def test_the_command_accepts_the_real_signature() -> None:
    result = run(
        "--key",
        str(FIXTURE / "cosign.pub"),
        "--digest",
        FIXTURE_DIGEST,
        "--reference",
        FIXTURE_REFERENCE,
        "--payload",
        str(FIXTURE / "payload.json"),
        "--signature",
        fixture_signature(),
    )
    assert result.returncode == 0, result.stderr
    assert "verified" in result.stdout


# --- the format `cosign download signature` prints ---------------------------


def test_a_download_with_one_valid_entry_passes(tmp_path: Path) -> None:
    key, pem = new_key()
    good = simple_signing(ME_DIGEST, ME_REFERENCE)
    other, _ = new_key()
    lines = [download_line(good, sign(other, good)), download_line(good, sign(key, good))]
    (tmp_path / "sig.json").write_text("\n".join(lines) + "\n")
    (tmp_path / "cosign.pub").write_bytes(pem)
    result = run(
        "--key",
        str(tmp_path / "cosign.pub"),
        "--digest",
        ME_DIGEST,
        "--reference",
        ME_REFERENCE,
        "--download",
        str(tmp_path / "sig.json"),
    )
    assert result.returncode == 0, result.stderr
    assert "1 of 2" in result.stdout


def test_a_download_without_a_valid_entry_fails(tmp_path: Path) -> None:
    _, pem = new_key()
    other, _ = new_key()
    payload = simple_signing(ME_DIGEST, ME_REFERENCE)
    (tmp_path / "sig.json").write_text(download_line(payload, sign(other, payload)) + "\n")
    (tmp_path / "cosign.pub").write_bytes(pem)
    result = run(
        "--key",
        str(tmp_path / "cosign.pub"),
        "--digest",
        ME_DIGEST,
        "--reference",
        ME_REFERENCE,
        "--download",
        str(tmp_path / "sig.json"),
    )
    assert result.returncode == 1
    assert "no valid signature" in result.stderr


def test_an_empty_download_fails(tmp_path: Path) -> None:
    _, pem = new_key()
    (tmp_path / "sig.json").write_text("")
    (tmp_path / "cosign.pub").write_bytes(pem)
    result = run(
        "--key",
        str(tmp_path / "cosign.pub"),
        "--digest",
        ME_DIGEST,
        "--reference",
        ME_REFERENCE,
        "--download",
        str(tmp_path / "sig.json"),
    )
    assert result.returncode == 1


def test_a_download_entry_with_an_unknown_field_is_refused() -> None:
    line = json.loads(download_line(b"{}", "AA=="))
    line["Extra"] = "x"
    with pytest.raises(vs.SignatureError, match="unknown field"):
        vs.parse_download(json.dumps(line))


# --- inputs at the boundary --------------------------------------------------


@pytest.mark.parametrize(
    "digest",
    ["sha256:" + "A" * 64, "sha256:" + "a" * 63, "sha512:" + "a" * 64, "", "latest"],
)
def test_a_malformed_digest_is_refused(digest: str) -> None:
    key, pem = new_key()
    payload = simple_signing(ME_DIGEST, ME_REFERENCE)
    with pytest.raises(vs.SignatureError, match="digest"):
        vs.verify(vs.load_public_key(pem), payload, sign(key, payload), digest, ME_REFERENCE)


def test_a_reference_with_tag_is_refused() -> None:
    key, pem = new_key()
    payload = simple_signing(ME_DIGEST, ME_REFERENCE)
    with pytest.raises(vs.SignatureError, match="reference"):
        vs.verify(
            vs.load_public_key(pem), payload, sign(key, payload), ME_DIGEST, ME_REFERENCE + ":0.1.0"
        )


def test_a_payload_with_an_unknown_field_is_refused() -> None:
    key, pem = new_key()
    body = json.loads(simple_signing(ME_DIGEST, ME_REFERENCE))
    body["critical"]["extra"] = "x"
    payload = json.dumps(body).encode()
    with pytest.raises(vs.SignatureError, match="unknown field"):
        vs.verify(vs.load_public_key(pem), payload, sign(key, payload), ME_DIGEST, ME_REFERENCE)


def test_a_payload_of_another_type_is_refused() -> None:
    key, pem = new_key()
    body = json.loads(simple_signing(ME_DIGEST, ME_REFERENCE))
    body["critical"]["type"] = "attestation"
    payload = json.dumps(body).encode()
    with pytest.raises(vs.SignatureError, match="type"):
        vs.verify(vs.load_public_key(pem), payload, sign(key, payload), ME_DIGEST, ME_REFERENCE)


def test_a_payload_that_is_not_json_is_refused() -> None:
    key, pem = new_key()
    payload = b"not json"
    with pytest.raises(vs.SignatureError, match="payload"):
        vs.verify(vs.load_public_key(pem), payload, sign(key, payload), ME_DIGEST, ME_REFERENCE)


def test_an_oversized_payload_is_refused() -> None:
    key, pem = new_key()
    payload = b" " * (vs.MAX_PAYLOAD_BYTES + 1)
    with pytest.raises(vs.SignatureError, match="too large"):
        vs.verify(vs.load_public_key(pem), payload, sign(key, payload), ME_DIGEST, ME_REFERENCE)


def test_a_signature_that_is_not_base64_is_refused() -> None:
    _, pem = new_key()
    payload = simple_signing(ME_DIGEST, ME_REFERENCE)
    with pytest.raises(vs.SignatureError, match="base64"):
        vs.verify(vs.load_public_key(pem), payload, "not*base64", ME_DIGEST, ME_REFERENCE)


def test_a_key_that_is_not_p256_is_refused() -> None:
    pem = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    with pytest.raises(vs.SignatureError, match="P-256"):
        vs.load_public_key(pem)


def test_a_private_key_file_is_refused() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(vs.SignatureError, match="public key"):
        vs.load_public_key(pem)


def test_the_command_names_the_error_without_a_traceback(tmp_path: Path) -> None:
    (tmp_path / "cosign.pub").write_text("no key")
    result = run(
        "--key",
        str(tmp_path / "cosign.pub"),
        "--digest",
        ME_DIGEST,
        "--reference",
        ME_REFERENCE,
        "--payload",
        str(FIXTURE / "payload.json"),
        "--signature",
        fixture_signature(),
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "public key" in result.stderr
