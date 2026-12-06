"""The page "Konto" (WORK-P28): the profile as the sign-in service names it, and its console.

papaia-work sends its own profile page here. The area keeps only a closed set of profile
claims of the ID token, shows them as text and changes nothing; name, address, password
and sessions are changed in the account console of the sign-in service.
"""

from __future__ import annotations

import dataclasses

from fastapi.testclient import TestClient

from app.auth.profile import PROFILE_CLAIMS, profile_claims
from app.main import create_app
from conftest import PUBLIC_URL, World, sign_in


def test_only_the_closed_set_of_plain_profile_claims_is_kept() -> None:
    claims = {
        "sub": "p-1",
        "name": " Anna Beispiel ",
        "given_name": "Anna",
        "family_name": "Beispiel",
        "preferred_username": "anna",
        "email": "anna@example.org",
        "realm_access": {"roles": ["user"]},
        "phone_number": "+49 30 1234",
    }
    assert profile_claims(claims) == {
        "name": "Anna Beispiel",
        "given_name": "Anna",
        "family_name": "Beispiel",
        "preferred_username": "anna",
        "email": "anna@example.org",
    }
    assert set(PROFILE_CLAIMS) == set(profile_claims(claims))


def test_malformed_claims_are_left_out() -> None:
    claims = {
        "name": "",
        "given_name": 7,
        "family_name": "x" * 255,
        "preferred_username": "an" + chr(0x202E) + "na",
        "email": "anna@example.org\n",
    }
    assert profile_claims(claims) == {}


def test_the_account_page_shows_the_profile_and_no_console_without_https(world: World) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        page = client.get("/account")
        assert page.status_code == 200, page.text
        assert "<h1>Konto</h1>" in page.text
        assert "<dt>Name</dt><dd>Anna Beispiel</dd>" in page.text
        assert "<dt>Benutzername</dt><dd>anna</dd>" in page.text
        assert "Diese Angaben kommen vom Anmeldedienst." in page.text
        # The issuer of the test system is plain http: no link out of the area.
        assert "data-me-account-console" not in page.text
        assert 'href="/account"' in page.text


def test_the_account_page_links_the_console_of_the_sign_in_service(world: World) -> None:
    settings = dataclasses.replace(
        world.settings, account_url="https://id.example.org/realms/papaia/account"
    )
    app = create_app(settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        page = client.get("/account")
        assert page.status_code == 200, page.text
        assert 'href="https://id.example.org/realms/papaia/account"' in page.text
        assert "Konto und Sicherheit (Anmeldedienst)" in page.text


def test_the_account_page_needs_a_session(world: World) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        page = client.get("/account")
        assert page.status_code in (302, 303)
