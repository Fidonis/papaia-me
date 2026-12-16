"""The image of docker/me/Dockerfile carries the fixed pam, zstd, zlib, glibc,
util-linux and shadow packages.

The digest 935c3c5b... of python:3.12.16-slim-bookworm ships libpam-modules,
libpam-modules-bin, libpam-runtime and libpam0g 1.5.2-6+deb12u2 with
CVE-2025-6020 (HIGH, fixed in 1.5.2-6+deb12u3) and libzstd1 1.5.4+dfsg2-5 with
CVE-2026-124851 (HIGH, fixed in 1.5.4+dfsg2-5+deb12u1) and zlib1g
1:1.2.13.dfsg-1 with CVE-2026-85091 (HIGH, fixed in 1:1.2.13.dfsg-1+deb12u1),
libc6 and libc-bin 2.36-9+deb12u14 with CVE-2026-136270 (HIGH, fixed in
2.36-9+deb12u15), the util-linux packages 2.38.1-5+deb12u3 with
CVE-2026-53613 (HIGH, fixed in 2.38.1-5+deb12u4) and login and passwd
1:4.13+dfsg1-1+deb12u2 with CVE-2026-150246 (HIGH, fixed in
1:4.13.1+dfsg1-0+deb12u1). The image scan fails on
them. Either the base is pinned to a later digest of the same tag, or, while
no such digest carries the fixes, the image upgrades exactly these eighteen
packages to the fixed versions in one apt step that leaves no package lists
behind.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "docker" / "me" / "Dockerfile"
TAG = "python:3.12.16-slim-bookworm"
VULNERABLE = "sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df"
PAM = ("libpam-modules", "libpam-modules-bin", "libpam-runtime", "libpam0g")
FIXED = "1.5.2-6+deb12u3"
ZSTD = ("libzstd1", "1.5.4+dfsg2-5+deb12u1")
ZLIB = ("zlib1g", "1:1.2.13.dfsg-1+deb12u1")
GLIBC = (("libc6", "2.36-9+deb12u15"), ("libc-bin", "2.36-9+deb12u15"))
UTIL_LINUX = (
    ("bsdutils", "1:2.38.1-5+deb12u4"),
    ("libblkid1", "2.38.1-5+deb12u4"),
    ("libmount1", "2.38.1-5+deb12u4"),
    ("libsmartcols1", "2.38.1-5+deb12u4"),
    ("libuuid1", "2.38.1-5+deb12u4"),
    ("mount", "2.38.1-5+deb12u4"),
    ("util-linux", "2.38.1-5+deb12u4"),
    ("util-linux-extra", "2.38.1-5+deb12u4"),
)
SHADOW = (("login", "1:4.13.1+dfsg1-0+deb12u1"), ("passwd", "1:4.13.1+dfsg1-0+deb12u1"))
UPGRADED = (
    *PAM,
    ZSTD[0],
    ZLIB[0],
    *(name for name, _ in (*GLIBC, *UTIL_LINUX, *SHADOW)),
)
FROM = re.compile(r"^FROM\s+(?P<image>[^\s@]+)@(?P<digest>sha256:[0-9a-f]{64})\s*$", re.MULTILINE)


def text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def base() -> tuple[str, str]:
    found = [(match["image"], match["digest"]) for match in FROM.finditer(text())]
    assert len(found) == 1, found
    return found[0]


def runs() -> list[str]:
    """Every RUN instruction with its continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text())
    return [line for line in joined.splitlines() if line.startswith("RUN ")]


def upgrade_step() -> str | None:
    steps = [step for step in runs() if "apt-get install" in step and "--only-upgrade" in step]
    assert len(steps) <= 1, steps
    return steps[0] if steps else None


def test_the_base_keeps_the_python_tag() -> None:
    image, _ = base()
    assert image == TAG


def test_the_image_does_not_keep_the_vulnerable_pam_packages() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the pam upgrade step"
    packages = re.findall(r"\b(libpam[\w.+-]*)=(\S+)", step)
    assert sorted(packages) == sorted((name, FIXED) for name in PAM)


def test_the_image_does_not_keep_the_vulnerable_zstd_package() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the zstd upgrade step"
    assert re.findall(r"\b(libzstd1)=(\S+)", step) == [ZSTD]


def test_the_image_does_not_keep_the_vulnerable_zlib_package() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the zlib upgrade step"
    assert re.findall(r"\b(zlib1g)=(\S+)", step) == [ZLIB]


def test_the_image_does_not_keep_the_vulnerable_glibc_packages() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the glibc upgrade step"
    assert sorted(re.findall(r"\s(libc6|libc-bin)=(\S+)", step)) == sorted(GLIBC)


def test_the_image_does_not_keep_the_vulnerable_util_linux_packages() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the util-linux upgrade step"
    names = {name for name, _ in UTIL_LINUX}
    packages = [p for p in re.findall(r"\s([a-z0-9][a-z0-9.+-]*)=(\S+)", step) if p[0] in names]
    assert sorted(packages) == sorted(UTIL_LINUX)


def test_the_image_does_not_keep_the_vulnerable_shadow_packages() -> None:
    _, digest = base()
    if digest != VULNERABLE:
        return
    step = upgrade_step()
    assert step is not None, "the vulnerable base needs the shadow upgrade step"
    assert sorted(re.findall(r"\s(login|passwd)=(\S+)", step)) == sorted(SHADOW)


def test_the_upgrade_step_installs_nothing_else_and_cleans_up() -> None:
    step = upgrade_step()
    if step is None:
        return
    assert "--no-install-recommends" in step
    named = re.findall(r"\s([a-z0-9][a-z0-9.+-]*)=", step)
    assert sorted(named) == sorted(UPGRADED)
    assert "rm -rf /var/lib/apt/lists/*" in step
    # Each has the time of the build in it, so two builds would differ.
    for log in ("/var/log/apt", "/var/log/dpkg.log", "/var/log/alternatives.log"):
        assert log in step.split("rm -rf", 1)[1], log


def test_the_upgrade_step_names_the_cve_and_goes_with_the_next_re_pin() -> None:
    if upgrade_step() is None:
        return
    source = text()
    index = source.index("--only-upgrade")
    comment = source[: source.rindex("RUN ", 0, index)].rsplit("\n\n", 1)[-1]
    assert "CVE-2025-6020" in comment
    assert "CVE-2026-124851" in comment
    assert "CVE-2026-85091" in comment
    assert "CVE-2026-136270" in comment
    assert "CVE-2026-53613" in comment
    assert "CVE-2026-150246" in comment
    assert "re-pin" in comment
