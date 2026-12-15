"""The kit's frame around every page of the area (MF-04, ME-41; interface spec 2.1-2.3).

The area renders no frame of its own: each page is the content of `main`
inside `papaia_kit.ui.render_shell()`, with the input checked by
`parse_shell_input()` (schema, own links only, catalog reader). Module names,
symbols and the switcher come from the platform catalog, the fixed texts and
the stylesheet from the kit, so the frame reads and looks like the manager's.

The frame is display only. A module left out of the switcher or shown greyed
on the overview grants or withholds nothing; every module checks rights on
every request, and the area itself only ever acts with the person's token.

`python -m app.shell --input <file>` prints the document for one shell input
as this module renders it (the module command `render-shell` of the markup
contract, K3).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from markupsafe import Markup
from papaia_kit.catalog import Catalog
from papaia_kit.ui import ShellInput, ShellInputError, parse_shell_input, render_shell
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.shell import INPUT_FORMAT, MAX_INPUT_BYTES, shell_texts

from app.version import own_version

log = logging.getLogger(__name__)

SURFACE_ID = "me"
ICON = "me"
THEMES = ("light", "dark", "system")
SIDEBARS = ("pinned", "collapsed")
LANGUAGE_SETTINGS = ("browser", "de", "en")
MAX_LABEL = 200
MAX_ROLES = 256
MAX_ROLE = 128
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def own_module() -> dict[str, Any]:
    """The area as the frame names it: the display name is the glossary's (E-14), the
    version its own release, which the catalog does not carry (shell.md section 13)."""
    titles = load_glossary().fixed.modules[SURFACE_ID]
    module = {"id": SURFACE_ID, "title": {"de": titles["de"], "en": titles["en"]}, "icon": ICON}
    version = own_version()
    return {**module, "version": version} if version else module


def label(text: object, fallback: str) -> str:
    """A text of the frame: one line, at most 200 characters, never empty."""
    cleaned = _CONTROL.sub(" ", str(text or "")).strip()[:MAX_LABEL].strip()
    return cleaned or fallback


def roles_of(*claim_sets: Mapping[str, Any]) -> tuple[str, ...]:
    """The person's roles for display (switcher, tiles): `roles` and the realm roles of
    every given token, together.

    Keycloak's `roles` scope writes `realm_access` into the access token alone, so the ID
    token by itself names no role. Anything that is not a short plain string is dropped;
    the list grants nothing.
    """
    out: list[str] = []
    for claims in claim_sets:
        realm = claims.get("realm_access")
        for raw in (
            claims.get("roles"),
            realm.get("roles") if isinstance(realm, Mapping) else None,
        ):
            if not isinstance(raw, list):
                continue
            for role in raw:
                if (
                    isinstance(role, str)
                    and 0 < len(role) <= MAX_ROLE
                    and not _CONTROL.search(role)
                    and role not in out
                ):
                    out.append(role)
    return tuple(out[:MAX_ROLES])


def plain(value: Any) -> Any:
    """A catalog read by the kit (read-only mappings, tuples) as plain JSON data."""
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    return value


def document(
    *,
    catalog: Catalog | None,
    installation: str,
    person: str,
    roles: Sequence[str],
    lang: str,
    language_setting: str,
    theme: str,
    sidebar: str,
    csrf: str,
    page: Mapping[str, Any],
    nav: Mapping[str, Any],
) -> dict[str, Any]:
    """A `papaia.shell-input/1` document for one page of the area."""
    doc: dict[str, Any] = {
        "format": INPUT_FORMAT,
        "module": own_module(),
        "catalog": plain(catalog.data) if catalog is not None else None,
        "person": {"display_name": person, "roles": list(roles)},
        "locale": lang,
        "language_setting": language_setting
        if language_setting in LANGUAGE_SETTINGS
        else "browser",
        "theme": theme if theme in THEMES else "system",
        "sidebar": sidebar if sidebar in SIDEBARS else "pinned",
        "csrf_token": csrf,
        "page": dict(page),
        "nav": dict(nav),
    }
    if catalog is None or catalog.branding is None:
        doc["branding"] = {"name": installation}
    return doc


def checked(doc: dict[str, Any], installation: str) -> ShellInput:
    """The checked input; a catalog the shell refuses is left out, never half used."""
    try:
        return parse_shell_input(doc)
    except ShellInputError as exc:
        if doc.get("catalog") is None:
            raise
        log.warning("shell input refused with the catalog: %s", "; ".join(exc.problems[:5]))
    fallback = {**doc, "catalog": None, "branding": {"name": installation}}
    page = dict(fallback["page"])
    page.pop("back", None)
    fallback["page"] = page
    nav = dict(fallback["nav"])
    nav["groups"] = [
        {**g, "items": [{k: v for k, v in i.items() if k != "module"} for i in g["items"]]}
        for g in nav["groups"]
    ]
    fallback["nav"] = nav
    return parse_shell_input(fallback)


def frame(shell_input: ShellInput, content: Markup | str = "") -> str:
    """The HTML document: the kit's frame with `content` in `main` (a str is escaped)."""
    return render_shell(shell_input, content)


def texts(lang: str) -> dict[str, str]:
    return shell_texts(lang)


def render_input(doc: Mapping[str, Any]) -> str:
    """K3: render a reference input as this module, the way every page is rendered."""
    own = {**doc, "module": own_module()}
    return frame(parse_shell_input(own))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="render-shell", description=__doc__.splitlines()[0])
    parser.add_argument("--input", type=Path, required=True, help="papaia.shell-input/1 file")
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as handle:
            raw = handle.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("input too large")
        sys.stdout.write(render_input(json.loads(raw.decode("utf-8"))))
    except ShellInputError as exc:
        for problem in exc.problems:
            print(f"  {problem}", file=sys.stderr)
        print("shell input rejected", file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
