# Contributing

Thank you for your interest in papaia Me. Every change follows the steps
below.

1. Create a branch with a prefix (`feat/`, `fix/`, `docs/`, `chore/`, `ci/`,
   `refactor/`, `test/`).
2. Write the test first, then the change.
3. Run `make lint test`; both must be green. A change of a page also needs
   `make design` green (needs Node 22 or later; it installs the kit's vendored
   browser tool into `.pk/`, no credential needed).
4. Commit with Conventional Commits in English and sign off every commit
   (`git commit -s`, Developer Certificate of Origin 1.1).
5. A new dependency needs an entry in
   [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) with license and reason,
   and must pass `make check-licenses`.

User interface texts are written in English in the source and translated in
`src/app/locale/de/LC_MESSAGES/messages.po`; the tests fail on a missing or
stale German entry.
