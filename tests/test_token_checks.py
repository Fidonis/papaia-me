"""The checks for "no token in a URL, a page or a log" (PLT-29-A2) find real tokens only.

A substring check for `eyJ` (the base64url start of every JSON object) fails at
random: `state`, `nonce` and `code_challenge` are random base64url values and
hold `eyJ` in about one run of 2000 (run 45633182430: `state=H7rgeyJE83t...`).
The helpers parse the URL or scan the text and fail on a token parameter or on a
value whose first segment decodes to a JSON header with `alg`. Every token here
is made in the test with a throwaway key.
"""

from __future__ import annotations

import base64
import json
import secrets
from urllib.parse import quote, urlencode

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from token_checks import TOKEN_PARAMETERS, assert_no_jwt_in_text, assert_no_token_in_url

# The `state` of CI run 45633182430 that failed the former substring check.
STATE_OF_RUN_45633182430 = "H7rgeyJE83tWUSSTXneYRnaI2zHR-dCbUepvZQmukdw"
AUTHORIZE = "http://idp.test/realms/papaia/protocol/openid-connect/auth"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def signed() -> str:
    """A signed JWT (RS256) with a throwaway key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {"sub": "anna", "aud": "papaia-me", "iat": 1, "exp": 2}
    return jwt.encode(claims, key, algorithm="RS256", headers={"typ": "JWT"})


@pytest.fixture(scope="module")
def encrypted() -> str:
    """The five segments of a JWE in compact form (header, key, iv, cipher text, tag)."""
    header = b64(json.dumps({"alg": "RSA-OAEP-256", "enc": "A256GCM"}).encode())
    return ".".join([header, *(b64(secrets.token_bytes(n)) for n in (256, 12, 40, 16))])


def authorize_url(**override: str) -> str:
    params = {
        "response_type": "code",
        "client_id": "papaia-me",
        "redirect_uri": "https://me.test/auth/callback",
        "scope": "openid",
        "state": STATE_OF_RUN_45633182430,
        "nonce": secrets.token_urlsafe(32),
        "code_challenge": b64(secrets.token_bytes(32)),
        "code_challenge_method": "S256",
    }
    params.update(override)
    return f"{AUTHORIZE}?{urlencode(params)}"


def fails(url_or_text: str, *, text: bool = False, issued: tuple[str, ...] = ()) -> str:
    """The failure message of the helper; the test fails when the helper passes."""
    with pytest.raises(AssertionError) as caught:
        if text:
            assert_no_jwt_in_text(url_or_text, issued=issued)
        else:
            assert_no_token_in_url(url_or_text, issued=issued)
    return str(caught.value)


def no_value_in(message: str, token: str) -> None:
    """The message names the parameter or position, never the token or a segment of it."""
    assert token not in message
    for segment in token.split("."):
        if len(segment) >= 8:
            assert segment not in message


# -- URL: regression ------------------------------------------------------------------------


def test_an_authorize_url_whose_state_holds_eyj_passes() -> None:
    url = authorize_url()
    assert "eyJ" in url  # the former check `"eyJ" not in url` fails here
    assert_no_token_in_url(url)


def test_random_values_with_json_like_starts_pass() -> None:
    # `eyJ...` single values: base64url of a JSON object, but no dots, so no token.
    nonce = b64(json.dumps({"alg": "RS256"}).encode())
    challenge = b64(b'{"x": 1}' + secrets.token_bytes(24))
    assert_no_token_in_url(authorize_url(nonce=nonce, code_challenge=challenge))


# -- URL: negative --------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["query", "fragment", "fragment-pair", "path", "encoded"])
def test_a_signed_jwt_in_the_url_fails(signed: str, where: str) -> None:
    encoded = quote(signed, safe="").replace(".", "%2E")
    url = {
        "query": f"https://me.test/auth/login?next={signed}",
        "fragment": f"https://me.test/#{signed}",
        "fragment-pair": f"https://me.test/#next={signed}&x=1",
        "path": f"https://me.test/a/{signed}/b",
        "encoded": f"https://me.test/a/{encoded}?next={encoded}",
    }[where]
    message = fails(url)
    no_value_in(message, signed)
    named = {
        "query": "query parameter 'next'",
        "fragment": "fragment parameter no. 0",
        "fragment-pair": "fragment parameter 'next'",
        "path": "path segment no. 2",
        "encoded": "query parameter 'next'",
    }
    assert named[where] in message


def test_a_jwt_inside_a_longer_value_fails(signed: str) -> None:
    message = fails(f"https://me.test/?next=/r?t%3D{signed}")
    assert "'next'" in message
    no_value_in(message, signed)


def test_a_jwe_in_the_url_fails(encrypted: str) -> None:
    message = fails(f"https://me.test/?next={encrypted}")
    no_value_in(message, encrypted)


@pytest.mark.parametrize("name", sorted(TOKEN_PARAMETERS))
def test_a_token_parameter_fails_by_name_even_when_empty(name: str) -> None:
    assert "'" + name + "'" in fails(f"https://me.test/auth/callback?code=x&{name}=")
    assert "'" + name.upper() + "'" in fails(f"https://me.test/#{name.upper()}=")
    assert name in fails(f"https://me.test/?{name}=opaque-value-1234").lower()


def test_the_token_parameters_are_the_ones_the_rule_names() -> None:
    assert {"access_token", "id_token", "refresh_token", "token", "logout_token"} == set(
        TOKEN_PARAMETERS
    )


def test_a_token_the_provider_issued_fails_wherever_it_stands() -> None:
    refresh = secrets.token_urlsafe(24)
    message = fails(f"https://me.test/?x={refresh}", issued=(refresh,))
    assert refresh not in message


@pytest.mark.parametrize(
    "url",
    [
        "https://me.test/a.b.c",
        "https://me.test/?v=a.b.c",
        "https://me.test/releases/1.10.0/notes",
        "https://me.test/?version=0.1.0&next=/x.y.z",
        "https://me.test/?x=eyJ.eyJ.eyJ",
        "https://me.test/?tokens=3&token_type=Bearer#section-1.2.3",
        # Three base64url segments whose first one is JSON without `alg`.
        "https://me.test/?x=" + b64(b'{"typ":"JWT"}') + ".eyJ4IjoxfQ.c2ln",
        # ... or valid base64url that is no JSON object.
        "https://me.test/?x=" + b64(b'["alg"]') + ".eyJ4IjoxfQ.c2ln",
    ],
)
def test_dotted_values_that_are_no_token_pass(url: str) -> None:
    assert_no_token_in_url(url)


# -- text -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    [
        '<input type="hidden" name="t" value="{}">',
        "op=exchange result=ok authorization=Bearer {}",
        '{{"detail": "x.{}"}}',
        "{}",
    ],
)
def test_a_jwt_in_a_page_or_log_line_fails(signed: str, template: str) -> None:
    message = fails(template.format(signed), text=True)
    no_value_in(message, signed)
    assert "position" in message


def test_a_jwe_in_a_log_line_fails(encrypted: str) -> None:
    no_value_in(fails(f"token={encrypted}", text=True), encrypted)


def test_an_issued_opaque_token_in_text_fails() -> None:
    refresh = secrets.token_urlsafe(24)
    message = fails(f"refresh {refresh} kept", text=True, issued=(refresh,))
    assert refresh not in message


def test_a_page_with_csrf_token_and_session_id_holding_eyj_passes() -> None:
    csrf = "Qp3eyJx" + secrets.token_urlsafe(24)
    sid = "eyJ" + secrets.token_urlsafe(32)
    page = (
        f'<form><input type="hidden" name="csrf_token" value="{csrf}"></form>'
        f"<p>Version 1.10.0, see a.b.c and session {sid}.{sid}</p>"
    )
    assert "eyJ" in page
    assert_no_jwt_in_text(page, issued=(secrets.token_urlsafe(24),))


def test_empty_issued_values_are_ignored() -> None:
    assert_no_jwt_in_text("any text", issued=("",))
