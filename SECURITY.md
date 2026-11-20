# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately: through the private vulnerability
reporting of the repository host, or by mail to `security@fidonis.de`. Do not
open a public issue. Include the version or commit, the steps to reproduce and
the impact you expect.

We confirm receipt within two working days and keep you informed until the fix
is released. The process, including the reporting obligations of the Cyber
Resilience Act, is described in [docs/cra/reporting.md](docs/cra/reporting.md).

## Scope

In scope: the service `me-web` and its image. Of special interest:

- one person seeing or changing settings of another person;
- a token reaching a module other than its audience, or the browser;
- a module declaration or runtime answer that injects markup or widens a form;
- requests that change settings without the person's intent (CSRF);
- the export keeping data after the download.

The sign-in service and the modules have their own policies.
