# Cyber Resilience Act — technical file

Started with the first version so that the file grows with the product.
Working assumption: Fidonis GmbH is the manufacturer of papaia Me; the customer
operates it as the core profile `me`. To be confirmed by counsel.

| Section | Content | Status |
|---|---|---|
| Product description and intended use | README, section "How it works"; the area stores no values, it renders declared forms and forwards them to the modules | draft |
| Risk assessment | see below; tests in `tests/test_rights.py`, `tests/test_exchange.py`, `tests/test_render.py` | draft |
| Vulnerability handling | [SECURITY.md](../../SECURITY.md) | draft |
| Reporting obligations | [reporting.md](reporting.md) | draft; roles and authority channel open |
| SBOM | SPDX per architecture, attached to every released image ([release.md](../release.md)) | in place from the first tag |
| Support period | `SUPPORT.md` with end dates | open (first release candidate) |
| Conformity assessment and declaration | Annex II and VII checklists | open (needs counsel) |

## Risk assessment (draft)

| Threat | Measure | Evidence |
|---|---|---|
| Person A reads or changes settings of person B | no person id is sent; one token per module, issued for the session's `sub` and checked | `tests/test_rights.py` (against stand-ins) |
| Token reaches the wrong module or the browser | exactly one audience per exchange; check of `aud`, `azp`, `sub`, `iss`, lifetime ≤ 300 s, signature; tokens only in the server-side session | `tests/test_exchange.py`, `tests/test_auth.py` |
| Cross-site request forgery | per-session token in every form, `SameSite=Lax` cookie, `form-action` in the content security policy | `tests/test_auth.py`, `tests/test_modules.py` |
| Markup injection through declarations or runtime answers | closed field types, plain option values, length bounds, autoescape, no inline script | `tests/test_render.py`, `tests/test_registry.py` |
| Module widens its own form at runtime | the widening entry is dropped and never offered; the declaration holds | `tests/test_fields.py`, `tests/test_modules.py` |
| Slow or hostile module blocks the area | 2 s time limit, response size limit, isolated failure per module | `tests/test_modules.py` |
| Export kept after the download | archive is streamed and not stored | `tests/test_data.py` |
| Sensitive change without fresh sign-in | module answers `step_up_required`; the area signs in again with `max_age=0` and checks person and `auth_time` | `tests/test_auth.py`, `tests/test_collections.py` |

All evidence above was checked against stand-ins, not on a live system.
