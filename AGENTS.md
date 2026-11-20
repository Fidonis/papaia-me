# Engineering Reference — papaia Me

> Read this document in full before making any change to this repository. It
> applies to every contributor and to every tool a contributor uses to read,
> write or generate code.

## Project overview

papaia Me is the personal settings area of the Fidonis AI Plattform: one place
where a person sees and changes the settings that every connected module keeps
about them, and sees what the platform knows about them ("Meine Daten"). The
module runs as the optional core profile `me` (service `me-web`). It stores
nothing: every module keeps and checks its own values; the area renders the
declared forms, exchanges one token per module and passes the values on.

The binding contract v1 is section 3 of the concept
`konzept-persoenliche-einstellungen.md` (variant A, decision of 20.11.2026).
Shapes the concept leaves open are listed in
[`docs/vertragsannahmen.md`](docs/vertragsannahmen.md).

## Hard constraints

Non-negotiable. A change that violates one of them is rejected and undone.

### Write boundary

1. **Only this repository is written to** — also not through scripts or shell
   commands. Other repositories of the platform are never modified.
2. A change needed elsewhere is written up as a proposal with a patch under
   `docs/upstream/<repo>/`.

### Secrets

3. **Never open or commit `.env` files or key files** of any repository. Only
   [`.env.example`](.env.example) with `CHANGE_ME` placeholders is tracked.

### Nothing leaves the machine

4. No push, no remote, no pull request, no publication, no messages to real
   recipients, no registration with third-party services. Such steps are
   prepared and reported.

### Rights

5. **The person comes from the token, never from the request.** The area sends
   no person id to a module; it sends a token exchanged for exactly one
   audience. A test that would let person A see data of person B is a release
   blocker.
6. **The area stores nothing** of the values: no database, no cache on disk,
   no export kept after the download.
7. **The registry is read-only.** Declarations come from the rendered
   registry (`ME_REGISTRY_FILE`, mounted read-only); runtime answers of a
   module may only narrow them. A widening entry is dropped and never offered.

### Clean room

8. **Own terminology only** (see the glossary in the README). Products of
   others are not named in this repository, and no claim of compatibility
   with, or replacement of, another product is made. `make lint` runs
   `scripts/check_foreign_marks.py`.
9. **Dependencies only per the dependency policy** of papaia Flow
   ([`license-allowlist.toml`](license-allowlist.toml)): check the license at
   the source and list the dependency with license and reason in
   [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). GPL and AGPL libraries
   are excluded.

### Commits and language

10. **Conventional Commits**, English, small, every commit signed off
    (`git commit -s`, DCO 1.1). No reference to tools or to the way a change
    was produced, in commits, files or comments; no co-author trailers.
11. Source code, identifiers, commits and README in English. User interface
    and error texts in German and English through the gettext catalogues
    (`src/app/locale/`); German is the default. ADRs and reports in German.
12. In prose the platform is called "Fidonis AI Plattform"; `papaia` appears
    only in technical identifiers.

### Evidence

13. **No invented measurements.** A value comes only from a run that took
    place, with the command and the location of its output. What was checked
    only against a stand-in of an interface is reported as "checked against a
    stand-in, not on a live system".
14. **Tests first.** The acceptance test of a behaviour is written before its
    implementation.

## Layout

```
src/app/auth/        sign-in (code flow, PKCE), session, token exchange, CSRF
src/app/core/        registry, field rules and narrowing, module client, export
src/app/routers/     auth, pages (start, settings, search), data (Meine Daten)
src/app/templates/   Jinja2 templates; one template per field type
src/app/static/      app.css, fonts, theme.js (built, with SHA256SUMS)
src/app/i18n/        translation helpers
src/app/locale/      gettext catalogues (de)
tests/               unit, flow, rights and accessibility tests
tests/standins/      stand-in sign-in service, stand-in modules, network
docker/              service image, asset build
docs/adr/            decision records
docs/cra/            technical file (Cyber Resilience Act)
scripts/             repository checks (make lint)
```

## Tool chain

| Language | Tool | Requirement |
|---|---|---|
| Python | ruff, mypy (strict), pytest | `make lint test` green |
| Shell | shellcheck | `--severity=style` |
| YAML | yamllint | `--strict` with `.yamllint` |
| Dockerfiles | hadolint | `make lint-docker` |

Shell scripts start with `set -euo pipefail`, prefer `[[`, quote variables.
Comments explain *why*, not *what*. LF line endings, no trailing whitespace.

## Branches and commits

`feat/`, `fix/`, `docs/`, `chore/`, `ci/`, `refactor/`, `test/` prefixes;
squash-merge; subject lowercase, imperative, no trailing period.
