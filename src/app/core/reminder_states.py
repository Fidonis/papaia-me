"""The display table of the states of a reminder (d&a 2.7; MF-15, UXA-K-11, RE-68).

The one fixed mapping of the assistant's detailed state (the read-only field
`status`) onto the three groups of the page, the sentence kind of each card and
the card actions it offers. Which action is allowed on one reminder is still
the module's call: the page offers the intersection of this table and the
item's `operations`.
"""

from __future__ import annotations

from dataclasses import dataclass

PLANNED, WAITING, CLOSED = "planned", "waiting", "closed"
GROUPS = (PLANNED, WAITING, CLOSED)

# Card actions and the contract operation behind each (the reminder states of the assistant module).
OPERATION = {
    "change": "update",
    "cancel": "end",
    "done": "end",
    "snooze": "renew",
    "restore": "renew",
}


@dataclass(frozen=True)
class Row:
    group: str
    # due | held | due_now | delivered | done | cancelled | lapsed | unknown
    sentence: str
    actions: tuple[str, ...]
    warning: bool = False


TABLE: dict[str, Row] = {
    "geplant": Row(PLANNED, "due", ("change", "cancel")),
    "verschoben": Row(PLANNED, "due", ("change", "cancel")),
    "angehalten": Row(PLANNED, "held", ("renew_delegation", "cancel"), warning=True),
    "faellig": Row(WAITING, "due_now", ("done", "snooze")),
    "zugestellt": Row(WAITING, "delivered", ("done", "snooze")),
    "bestaetigt": Row(CLOSED, "done", ()),
    "abgesagt": Row(CLOSED, "cancelled", ("restore",)),
    "verfallen": Row(CLOSED, "lapsed", ()),
}
UNKNOWN = Row(PLANNED, "unknown", ())


def row(state: str) -> Row:
    """The row of a state; a state outside the table is shown as planned, without actions."""
    return TABLE.get(state, UNKNOWN)


def allowed(state: str, action: str, operations: frozenset[str]) -> bool:
    """Whether `action` is offered for a reminder in `state` the module allows `operations` on."""
    if action not in row(state).actions:
        return False
    operation = OPERATION.get(action)
    return operation is None or operation in operations
