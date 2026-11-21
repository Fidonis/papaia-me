# papaia Me

The personal settings area of the Fidonis AI Plattform. A person signs in once
and sees, in one place, the settings that each connected module keeps about
them: notification channels, quiet hours, deputies, the name of their
assistant. They change them there, and they see what the platform knows about
them under "Meine Daten", with an export as a ZIP archive.

The area keeps nothing itself. Every module stores and checks its own values;
the area reads the declaration of each module from a registry, renders a safe
form for it, and talks to the module with a token that is valid for that one
module only.

## How it works

1. **Sign-in.** Authorisation code flow with PKCE against the platform's
   sign-in service, confidential client `papaia-me`. Tokens stay on the server;
   the browser holds one random session cookie, signed with `ME_SESSION_SECRET`
   (at least 32 bytes; `me-web` does not start without it).
2. **Registry.** The core renders `personal-settings/registry.yaml` (JSON) with
   the modules, their groups and fields; the area mounts it read-only and
   re-reads it when it changes. Field types form a closed set: `boolean`, `choice`, `multi_choice`,
   `ordered_multi_choice`, `integer`, `text`, `time_range`, `date`, `person`.
3. **One token per module.** For each call the area exchanges its token
   through the platform kit's exchange client (`audience` and
   `scope=aud-<audience>`, never two audiences) for a token with exactly the
   module's audience (at most 300 s) and checks the issued token (signature,
   issuer, audience, `azp`, `sub`, `sid`, lifetime) before it is used. The
   module takes the person from `sub`.
4. **Forms.** A module may narrow the declared options and bounds at runtime;
   an entry that would widen them is dropped. Pages work without JavaScript and follow WCAG 2.1 AA.
5. **Partial operation.** A module that does not answer within two seconds is
   shown as "derzeit nicht erreichbar"; nothing can be saved there, the other
   modules work as usual.
6. **Writes.** Saving sends `If-Match`; a change made elsewhere in between is
   reported and the current version reloaded. Sensitive groups may ask for a
   fresh sign-in, which the module checks. A writing request whose `Origin` or
   `Sec-Fetch-Site` names another site is refused, in addition to the form token.
8. **Sensitive operations.** The full export (`/data/export`) and the export
   of the memory (`/memory/export`) need a sign-in of at most 300 seconds. Both
   start from a confirmation form, never from a plain link. With an older
   sign-in the area shows "Bestätigen Sie, dass Sie es sind" and leads through
   a fresh sign-in (`prompt=login`, `max_age=300`); back from it the person
   confirms the same operation once more, and one confirmation runs it once.
   Cancelling, here or at the sign-in service, changes nothing and returns to
   the page the operation started from. The module's own check of `auth_time`
   in the exchanged token stays the control: its `step_up_required` leads
   through the same fresh sign-in.
7. **Sign-out.** Signing out here ends the session, drops the exchanged tokens
   and ends the session at the sign-in service. The sign-in service ends
   sessions here through `POST /auth/backchannel-logout` (OpenID Connect
   Back-Channel Logout 1.0); the realm client `papaia-me` names
   `http://me-web:8000/auth/backchannel-logout` as its back-channel logout URL.
   Sign-outs and refusals are written as `papaia.audit/1` lines to the log
   `papaia.audit`.

## Glossary

| Term | Meaning |
|---|---|
| area | this module, papaia Me |
| module | a platform service that keeps personal settings (e.g. papaia Flow) |
| registry | the read-only list of declarations of all modules |
| declaration | groups and fields a module offers, with types and bounds |
| runtime offer | options and bounds a module sends with its values; may only narrow |
| group | settings saved together, with one version (`etag`) |
| collection | a group of entries with create, end and renew (e.g. deputies) |
| fresh sign-in | sign-in with `prompt=login` and `max_age=300`, asked for before a sensitive write or export |
| Meine Daten | summary of categories per module and the ZIP export |

## Development

```
make bootstrap   # uv sync --locked
make lint test   # every check; tests run against stand-ins only
make assets      # rebuild CSS and fonts (Docker)
make image       # ghcr.io/fidonis/papaia-me:<version>, local only; listens on 8000
```

The version is set in `pyproject.toml` only. A tag `vX.Y.Z` publishes the
signed multi-arch image with SBOM; nothing else publishes. Release steps and
how to check a published image: [docs/release.md](docs/release.md).

The tests use a stand-in sign-in service and stand-in modules in process
(`tests/standins/`); no stack is needed. The recorded answers of the other
modules are copies under `tests/golden/<module>/`, each pinned by digest and
source commit in the file `PIN` there; `make lint` fails when a copy differs
from its pin (`make check-golden FLOW=<checkout>` also reads the pinned commits).

CI runs `make lint` (wording, licenses, base images, one version, pinned recordings, ruff,
mypy, yamllint, shellcheck, hadolint), `make test`, the image build, a secret
scan of the full history (`make secrets`), a vulnerability scan of `uv.lock`
(`make vulns`) and, on pull requests, the sign-off, commit and title checks. Settings are read from the
environment, see [`.env.example`](.env.example).

## License

MIT, see [LICENSE](LICENSE). Names and marks: [TRADEMARK.md](TRADEMARK.md).
Dependencies: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
