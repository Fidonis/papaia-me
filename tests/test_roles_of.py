"""The person's roles for display come from the ID token and the access token together.

Keycloak's `roles` scope writes `realm_access` into the access token alone; a sign-in that
read the ID token only showed no module that needs a role (switcher, tiles).
"""

from __future__ import annotations

from app.shell import roles_of


def test_the_realm_roles_of_the_access_token_count() -> None:
    id_claims = {"sub": "p-1", "name": "Anna"}
    access = {"sub": "p-1", "realm_access": {"roles": ["work-user", "flow-member"]}}
    assert roles_of(id_claims, access) == ("work-user", "flow-member")


def test_flat_roles_and_realm_roles_are_joined_without_repeats() -> None:
    assert roles_of(
        {"roles": ["work-user"]},
        {"roles": ["work-user"], "realm_access": {"roles": ["work-user", "espocrm-user"]}},
    ) == ("work-user", "espocrm-user")


def test_malformed_entries_are_dropped() -> None:
    access = {"realm_access": {"roles": ["ok", 7, "", "x" * 129, "bad\nrole"]}, "roles": "flat"}
    assert roles_of({}, access) == ("ok",)


def test_without_any_token_claim_there_is_no_role() -> None:
    assert roles_of({}, {}) == ()
    assert roles_of({"realm_access": []}) == ()
