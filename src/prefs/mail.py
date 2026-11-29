"""The test message by mail (ME-07-A8, MF-12, MF-40; KE-25).

One plain text mail to the verified address of the person's own token, handed
to the platform's mail relay (`PREFS_SMTP_HOST`) over plain SMTP inside the
stack network, without a login: the relay holds the credentials of the real
mail server and queues the mail, so a mail it accepted counts as sent. `prefs`
never talks to a recipient's mail exchanger and retries nothing.

The text is fixed: the sentence of MF-12 and the footer of the kit's
notification mail (installation, reason, link to "Benachrichtigungen"). Kit
0.1.0 has no message kind for a test message, so the mail is composed here
with the kit's own footer texts; nothing in it comes from the request.
"""

from __future__ import annotations

import smtplib
from email.headerregistry import Address
from email.message import EmailMessage

from papaia_kit.ui.messages import text

from prefs.config import ADDRESS, PrefsSettings

# Seconds for the connection and each reply of the relay.
TIMEOUT = 10
# The longest address SMTP carries in a path (RFC 5321 4.5.3.1.3).
MAX_ADDRESS = 254
# The name of the area in the kit's footer sentence.
AREA = {"de": "Mein Bereich", "en": "My area"}
_TEXTS = {
    "de": {
        "subject": "Testnachricht von {name}",
        "line": "Dies ist eine Testnachricht von {name}.",
    },
    "en": {
        "subject": "Test message from {name}",
        "line": "This is a test message from {name}.",
    },
}


class MailError(Exception):
    """The relay did not take the mail: refused, not reachable or no answer in time."""


def verified_address(claims: dict[str, object]) -> str | None:
    """The token's address when the token says it is verified; None otherwise.

    Only the boolean `true` counts as verified, and only a plain address is
    taken: no display name, no line break, nothing a header could be built from.
    """
    address = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(address, str):
        return None
    if len(address) > MAX_ADDRESS or not address.isascii() or not ADDRESS.fullmatch(address):
        return None
    return address


def compose(settings: PrefsSettings, recipient: str, lang: str) -> EmailMessage:
    """The test mail in `lang` (de or en): text only, one part, no attachment."""
    lang = lang if lang in _TEXTS else "de"
    name = settings.installation_name
    lines = [
        _TEXTS[lang]["line"].format(name=name),
        "",
        name,
        text("mail", lang, "reason", module=AREA[lang]),
        f"{text('mail', lang, 'settings')}: {settings.notifications_url}",
    ]
    message = EmailMessage()
    local, _, domain = settings.mail_from.partition("@")
    message["From"] = Address(display_name=name, username=local, domain=domain)
    message["To"] = recipient
    message["Subject"] = _TEXTS[lang]["subject"].format(name=name)
    message["Auto-Submitted"] = "auto-generated"
    message.set_content("\n".join(lines) + "\n", subtype="plain", charset="utf-8")
    return message


def send(settings: PrefsSettings, recipient: str, message: EmailMessage) -> None:
    """Hand the mail to the relay; MailError when it does not take it."""
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=TIMEOUT) as relay:
            refused = relay.send_message(
                message, from_addr=settings.mail_from, to_addrs=[recipient]
            )
    except (OSError, smtplib.SMTPException) as error:
        # The kind of failure only: a relay's reply may quote the address.
        raise MailError(type(error).__name__) from None
    if refused:
        raise MailError("recipient refused")
