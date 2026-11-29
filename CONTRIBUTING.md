# Contributing

Thank you for your interest in papaia Me. Every change follows the steps
below.

## Where to ask

- **Questions and ideas:** [GitHub Discussions](https://github.com/Fidonis/papaia-me/discussions)
- **Bugs, features, documentation:** [GitHub Issues](https://github.com/Fidonis/papaia-me/issues)
  with the [issue forms](https://github.com/Fidonis/papaia-me/issues/new/choose),
  not blank issues. Maintainers add the `priority:` and `stage:` labels.
- **Security vulnerabilities:** mail to `security@fidonis.de`, never a public
  issue (see [SECURITY.md](SECURITY.md)).

## Pull requests

1. Create a branch with a prefix (`feat/`, `fix/`, `docs/`, `chore/`, `ci/`,
   `refactor/`, `test/`).
2. Write the test first, then the change.
3. Run `make lint test`; both must be green. A change of a page also needs
   `make design` green (needs Node 22 or later; it installs the kit's vendored
   browser tool into `.pk/`, no credential needed).
4. Commit with Conventional Commits in English and sign off every commit
   (`git commit -s`, Developer Certificate of Origin 1.1). Author and
   committer use an `@fidonis.de` address and no `Co-authored-by:` trailer is
   allowed. Run `make check-commits RANGE=origin/main..HEAD` before you push.
5. Open the pull request against the branch you started from (`main`, or the
   open `releases/<x.y.z>` branch). Fill in the template; link the issue with
   `Closes #<n>`. The title follows Conventional Commits: it becomes the
   squash commit, drives the release notes and the version bump (`!` marks a
   breaking change). PRs are merged with Squash & Merge. An issue closed by a
   PR into `releases/<x.y.z>` gets the label `merged-to-milestone` and is
   closed when the release is published.
6. A new dependency needs an entry in
   [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) with license and reason,
   and must pass `make check-licenses`.

User interface texts are written in English in the source and translated in
`src/app/locale/de/LC_MESSAGES/messages.po`; the tests fail on a missing or
stale German entry.

## License of your contributions

The project is published under the [MIT license](LICENSE). By submitting a
contribution you agree that it is licensed under the same license ("Inbound =
Outbound"); no separate contributor license agreement is needed. Contributions
that contain or directly depend on code under a copyleft license (GPL, LGPL,
AGPL, SSPL, EUPL and the like) are not accepted without written approval from
the Fidonis management; `make check-licenses` enforces this for dependencies.
Names and logos: [TRADEMARK.md](TRADEMARK.md).
