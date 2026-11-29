"""Byte code and start of the built image.

`image` checks a built image (needs Docker):

1. every `.pyc` under the image's site-packages is hash-based (PEP 552 flags
   0b01 unchecked or 0b11 checked in header bytes 4-7), none carries a source
   modification time, and `/srv/app` and `/srv/prefs` hold no byte code;
2. `me-web` starts with its default entry point and `/healthz` answers;
3. `prefs` starts with `python -m prefs` (SQLite in the container's /tmp) and
   `/healthz` answers. It refuses to start without the audit client
   certificate, so a CA and a client certificate are generated for the run
   (ECDSA P-256, valid one day) and mounted read-only at /run/secrets; no
   audit service answers, rows stay in its outbox.

The containers run without network, read-only, without capabilities and are
removed at the end, also after a failure. The values the services need to
start are generated per run and exist only in the containers' environment.

`scan` is the part that runs inside the image (standard library only; the
script is passed on stdin): it reads the headers and prints a JSON report.

Usage:
    uv run python scripts/check_image_bytecode.py image --image REF [--name PREFIX]
    python check_image_bytecode.py scan [--site-packages DIR] [--no-bytecode DIR ...]
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

HEADER_BYTES = 16
FLAG_HASH = 0b01
FLAG_CHECK_SOURCE = 0b10
HASH_FLAGS = {FLAG_HASH, FLAG_HASH | FLAG_CHECK_SOURCE}
LISTED = 20
SOURCE_DIRS = ("/srv/app", "/srv/prefs")
START_SECONDS = 60
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,60}$")
_REF = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_./:@-]{0,254}$")

Runner = Callable[[Sequence[str], str | None], subprocess.CompletedProcess[str]]


def classify(header: bytes) -> str:
    """`unchecked-hash`, `checked-hash`, `timestamp` or `invalid` for a .pyc header."""
    if len(header) < HEADER_BYTES or header[2:4] != b"\r\n":
        return "invalid"
    flags = int.from_bytes(header[4:8], "little")
    if flags == FLAG_HASH:
        return "unchecked-hash"
    if flags == FLAG_HASH | FLAG_CHECK_SOURCE:
        return "checked-hash"
    if flags == 0:
        return "timestamp"
    return "invalid"


def scan(site_packages: Path, no_bytecode: Sequence[Path]) -> dict[str, object]:
    counts: dict[str, int] = {}
    bad: list[str] = []
    for path in sorted(site_packages.rglob("*.pyc")):
        with path.open("rb") as handle:
            kind = classify(handle.read(HEADER_BYTES))
        counts[kind] = counts.get(kind, 0) + 1
        if kind not in ("unchecked-hash", "checked-hash"):
            bad.append(f"{path}: {kind}")
    stray = [str(p) for d in no_bytecode if d.is_dir() for p in sorted(d.rglob("*.pyc"))]
    total = sum(counts.values())
    return {
        "site_packages": str(site_packages),
        "pyc": total,
        "counts": counts,
        "not_hash_based": bad[:LISTED],
        "not_hash_based_total": len(bad),
        "bytecode_in_sources": stray[:LISTED],
        "ok": total > 0 and not bad and not stray,
    }


def _run(args: Sequence[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argument list, no shell
        list(args), input=stdin, capture_output=True, text=True, check=False, timeout=300
    )


SANDBOX = (
    "--network", "none", "--read-only", "--cap-drop", "ALL",
    "--security-opt", "no-new-privileges:true",
    "--tmpfs", "/tmp:size=16m,mode=1777,noexec,nosuid,nodev",  # noqa: S108 - the container's own /tmp
)  # fmt: skip
HEALTH = "import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=2)"


def _wait_healthy(run: Runner, name: str, url: str, sleep: Callable[[float], None]) -> bool:
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if run(["docker", "exec", name, "python", "-c", HEALTH, url], None).returncode == 0:
            return True
        sleep(1)
    return False


def throwaway_pki(folder: Path) -> None:
    """A CA and a client certificate of the source `papaia-me` for one run only.

    Written as prefs reads them by default (/run/secrets/...). The key exists
    only in the temporary folder and is readable by the container user.
    """
    import datetime  # noqa: PLC0415 - not needed by the part that runs in the image

    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    now = datetime.datetime.now(datetime.UTC)

    def certificate(
        subject: str,
        key: ec.EllipticCurvePrivateKey,
        issuer: str,
        signer: ec.EllipticCurvePrivateKey,
        ca: bool,
    ) -> bytes:
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .sign(signer, hashes.SHA256())
        )
        return cert.public_bytes(serialization.Encoding.PEM)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    client_key = ec.generate_private_key(ec.SECP256R1())
    files = {
        "platform-ca.crt": certificate("image check CA", ca_key, "image check CA", ca_key, True),
        "audit-client.crt": certificate("papaia-me", client_key, "image check CA", ca_key, False),
        "audit-client.key": client_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    }
    folder.chmod(0o755)
    for file_name, data in files.items():
        path = folder / file_name
        path.write_bytes(data)
        path.chmod(0o644)


def check_image(
    image: str, name: str, run: Runner = _run, sleep: Callable[[float], None] = time.sleep
) -> list[str]:
    """Problems found in the image; empty when byte code and both starts pass."""
    problems: list[str] = []
    script = Path(__file__).read_text(encoding="utf-8")
    result = run(
        ["docker", "run", "--rm", "-i", "--name", f"{name}-scan", *SANDBOX,
         "--entrypoint", "python", image, "-", "scan"],
        script,
    )  # fmt: skip
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        report = {}
    if result.returncode != 0 or not report.get("ok"):
        problems.append(f"byte code: {json.dumps(report) if report else result.stderr.strip()}")
    else:
        print(f"byte code: {report['pyc']} .pyc files, {report['counts']}")
    with tempfile.TemporaryDirectory(prefix="image-check-") as secrets_dir:
        throwaway_pki(Path(secrets_dir))
        problems.extend(_start_services(image, name, Path(secrets_dir), run, sleep))
    return problems


def _start_services(
    image: str, name: str, secrets_dir: Path, run: Runner, sleep: Callable[[float], None]
) -> list[str]:
    problems: list[str] = []
    issuer = "https://auth.example.test/realms/papaia"
    services = {
        "me-web": (
            ["-e", f"ME_OIDC_ISSUER={issuer}", "-e", "ME_PUBLIC_URL=https://me.example.test",
             "-e", f"ME_OIDC_CLIENT_SECRET={secrets.token_urlsafe(24)}",
             "-e", f"ME_SESSION_SECRET={secrets.token_urlsafe(32)}", image],
            "http://127.0.0.1:8000/healthz",
        ),
        "prefs": (
            ["-e", f"OIDC_ISSUER={issuer}", "-e", "PREFS_DB_DIALECT=sqlite",
             "-e", "PREFS_SQLITE_FILE=/tmp/prefs.sqlite",
             "-v", f"{secrets_dir}:/run/secrets:ro",
             "--entrypoint", "python", image, "-m", "prefs"],
            "http://127.0.0.1:8080/healthz",
        ),
    }  # fmt: skip
    for service, (args, url) in services.items():
        container = f"{name}-{service}"
        try:
            started = run(["docker", "run", "-d", "--name", container, *SANDBOX, *args], None)
            if started.returncode != 0:
                problems.append(f"{service}: did not start: {started.stderr.strip()}")
            elif not _wait_healthy(run, container, url, sleep):
                logs = run(["docker", "logs", "--tail", "20", container], None)
                problems.append(f"{service}: /healthz did not answer; log: {logs.stderr.strip()}")
            else:
                print(f"{service}: /healthz answered")
        finally:
            run(["docker", "rm", "-f", "-v", container], None)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    inside = sub.add_parser("scan", help="read the .pyc headers (runs inside the image)")
    inside.add_argument("--site-packages", type=Path)
    inside.add_argument("--no-bytecode", type=Path, action="append")
    outside = sub.add_parser("image", help="check a built image (needs Docker)")
    outside.add_argument("--image", required=True)
    outside.add_argument("--name", default="me-image-check")
    args = parser.parse_args(argv)
    if args.command == "scan":
        site = args.site_packages or Path(sysconfig.get_paths()["purelib"])
        dirs = args.no_bytecode if args.no_bytecode is not None else [Path(d) for d in SOURCE_DIRS]
        report = scan(site, dirs)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["ok"] else 1
    if not _REF.match(args.image) or not _NAME.match(args.name):
        parser.error("--image and --name must be plain image and container names")
    problems = check_image(args.image, args.name)
    for problem in problems:
        print(problem)
    print(f"check-image-bytecode: {'ok' if not problems else f'{len(problems)} finding(s)'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
