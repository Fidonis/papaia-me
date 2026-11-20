# Reporting obligations (CRA Art. 14) and vulnerability handling

Applies to papaia Me. It follows the process of papaia Flow and papaia Assist
so that one team runs one process for the whole Fidonis AI Plattform.

## Roles

| Role | Task | Deputy |
|---|---|---|
| Security contact | receives reports, runs triage, owns the clock | named deputy |
| Product owner papaia Me | decides on fix and release | managing director |
| Reporting officer | files early warning, notification and final report | security contact |

Names are kept in the internal roster, not in this repository.

## Intake

Reports arrive through the channels in [SECURITY.md](../../SECURITY.md). Each
report gets an internal case id and a UTC timestamp: this is the start of every
deadline below.

## Triage (within 2 working days)

1. Reproduce against the latest release candidate.
2. Classify: severity (CVSS 4.0) and whether the vulnerability is actively
   exploited or there is a severe incident (Art. 14 (1) and (3)).
3. A finding that lets one person see or change data of another person, or
   lets a module token reach another audience, counts as at least "high".

## Deadlines when Art. 14 applies

| Step | Deadline from awareness | Content |
|---|---|---|
| Early warning | 24 hours | product, whether exploited, member states affected if known |
| Notification | 72 hours | nature of the vulnerability, measures taken, measures for users |
| Final report | 14 days after a fix is available (vulnerability) or 1 month (incident) | description, severity, root cause, fix |

## Fix and release

A fix is released as a patch version with a CHANGELOG entry and a security
advisory. Operators are informed through the release notes of the platform.
