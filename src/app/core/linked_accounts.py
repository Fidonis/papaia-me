"""What the pages show of the person's linked accounts at the connection registry (MF-16, MF-17).

The registry answers with ids (accounts, modules) and times; this turns one
answer into rows of the page "Zugangskonten" and of "In meinem Namen". Modules
are named by their display name in the platform catalog; a module the catalog
does not name is "another module of the installation", never its id. A
delegation counts only for an account the registry lists as the person's own,
so a row can never name an account of someone else.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote

from papaia_kit.catalog import Catalog
from papaia_kit.ui.formats import format_moment

from app.core.clock import offset_note
from app.core.connection_registry import Account, Mandate, Overview
from app.core.registry import catalog_title
from app.core.text import pick

PAGE = "/integrations/connections"
# The uses shown below the accounts, newest first.
MAX_USES_SHOWN = 20


@dataclass(frozen=True)
class ModuleRow:
    module: str
    granted: str | None
    used: str | None
    valid_until: str | None
    end: str


@dataclass(frozen=True)
class AccountView:
    label: str
    target: str | None
    rows: tuple[ModuleRow, ...]


@dataclass(frozen=True)
class UseRow:
    module: str
    at: str
    account: str


def end_path(account: str, service: str) -> str:
    return f"{PAGE}/{quote(account, safe='')}/{quote(service, safe='')}/end"


def module_name(catalog: Catalog | None, service: str, lang: str, other: str) -> str:
    """The display name of the module `service` in the catalog, else `other`."""
    title = catalog_title(catalog, service)
    return pick(title, lang) if title is not None else other


def _day(value: dt.datetime | None, lang: str, time_zone: str) -> str | None:
    if value is None:
        return None
    return format_moment(value, kind="log", lang=lang, time_zone=time_zone).date


def _stamp(value: dt.datetime, lang: str, time_zone: str) -> str:
    shown = format_moment(value, kind="log", lang=lang, time_zone=time_zone).stamp
    return shown + offset_note(value, time_zone)


def held(overview: Overview) -> tuple[Mandate, ...]:
    """The delegations on accounts the registry lists as the person's own."""
    own = {a.id for a in overview.accounts}
    return tuple(m for m in overview.mandates if m.account in own)


def find(overview: Overview, account: str, service: str) -> tuple[Account, Mandate] | None:
    """The person's account and its delegation to `service`, or None."""
    for a in overview.accounts:
        if a.id != account:
            continue
        for m in held(overview):
            if (m.account, m.service) == (account, service):
                return a, m
    return None


def account_label(account: Account, _: Callable[[str], str]) -> str:
    return account.label or _("Linked account without a name")


def views(
    overview: Overview,
    catalog: Catalog | None,
    lang: str,
    _: Callable[[str], str],
    *,
    time_zone: str,
) -> tuple[list[AccountView], list[UseRow]]:
    """Per account its delegations by module name, and the last uses of all accounts."""
    other = _("Another module of the installation")
    mandates = held(overview)
    accounts: list[AccountView] = []
    for a in overview.accounts:
        rows = [
            ModuleRow(
                module=module_name(catalog, m.service, lang, other),
                granted=_day(m.granted_at, lang, time_zone),
                used=_stamp(m.last_used_at, lang, time_zone)
                if m.last_used_at is not None
                else None,
                valid_until=_day(m.ends_at, lang, time_zone),
                end=end_path(m.account, m.service),
            )
            for m in mandates
            if m.account == a.id
        ]
        rows.sort(key=lambda r: r.module.casefold())
        accounts.append(AccountView(account_label(a, _), a.target, tuple(rows)))
    labels = {a.id: account_label(a, _) for a in overview.accounts}
    uses = sorted(
        (u for u in overview.uses if u.account in labels), key=lambda u: u.at, reverse=True
    )
    shown = [
        UseRow(
            module_name(catalog, u.service, lang, other),
            _stamp(u.at, lang, time_zone),
            labels[u.account],
        )
        for u in uses[:MAX_USES_SHOWN]
    ]
    return accounts, shown


@dataclass(frozen=True)
class Acting:
    """One line of "In meinem Namen": a module that may use one of the person's accounts."""

    module: str
    account: str


def acting(
    overview: Overview, catalog: Catalog | None, lang: str, _: Callable[[str], str]
) -> list[Acting]:
    other = _("Another module of the installation")
    labels = {a.id: account_label(a, _) for a in overview.accounts}
    rows = [
        Acting(module_name(catalog, m.service, lang, other), labels[m.account])
        for m in held(overview)
    ]
    return sorted(rows, key=lambda r: (r.module.casefold(), r.account.casefold()))
