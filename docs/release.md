# Release and image

papaia Me ships one image, `ghcr.io/fidonis/papaia-me`, for `linux/amd64` and
`linux/arm64`. The core profile `me` pins it as
`ghcr.io/fidonis/papaia-me:<version>@sha256:<digest>`.

## One version

The version is set in `pyproject.toml` only. `make check-release` (part of
`make lint`) fails when another place names a different one:

| Place | Form |
| --- | --- |
| `pyproject.toml` | `version = "X.Y.Z"` |
| `Makefile` | `VERSION` read from `pyproject.toml`, `IMAGE ?= ghcr.io/fidonis/papaia-me:$(VERSION)` |
| `docker/me/Dockerfile` | build argument `VERSION` (required) into the label `org.opencontainers.image.version`; `REVISION` into `org.opencontainers.image.revision` |
| `docker/me/compose.yaml` | image `ghcr.io/fidonis/papaia-me:X.Y.Z` and build argument `VERSION: "X.Y.Z"` |

## Cutting a release

1. Rename `## [Unreleased]` in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD`
   (add a new empty `## [Unreleased]` above it) and check that
   `THIRD_PARTY_LICENSES.md` matches the locked versions.
2. Merge into the default branch and tag that commit with `vX.Y.Z`
   (signed tag, `git tag -s vX.Y.Z`).
3. Push the tag. `.github/workflows/release.yml` runs only for tags of the form
   `vX.Y.Z`; pushes to branches, pull requests and manual runs publish nothing.

The workflow, in this order:

1. `scripts/check_release.py --tag vX.Y.Z`: the tag names the project
   version, `CHANGELOG.md` has a dated section for it, the license list names
   the container images. Any deviation stops the release before a build.
2. Builds the image for the runner's architecture and scans it (`make image`,
   `make image-scan`). A HIGH or CRITICAL finding with a fix stops the release
   before anything is pushed; the ones without a fix are listed (see
   [Image scan](#image-scan)). The report is kept as the artifact
   `image-scan-report` of the run, also when the scan failed.
3. Builds both architectures and pushes the multi-arch index with an SPDX SBOM
   and a minimal provenance attestation per architecture.
4. Compares the digest the build recorded with the one the registry serves for
   the tag (`docker buildx imagetools inspect`); a difference stops the
   release before anything is signed.
5. Signs the index digest with the release key (`cosign sign --key`, cosign
   2.4.1). The signature is stored in `ghcr.io/fidonis/papaia-signatures`
   (`COSIGN_REPOSITORY`), the repository the core reads image signatures from.
6. Checks the signature twice, with `cosign verify` and with
   `scripts/verify_signature.py`, and checks that both architectures carry an
   SBOM.
7. Writes the pin `ghcr.io/fidonis/papaia-me:X.Y.Z@sha256:<digest>` and the
   key fingerprint into the job summary. The core takes this pin into the
   profile `me` and the suite bill of materials.

Repository settings the workflow needs: the secrets `COSIGN_PRIVATE_KEY` and
`COSIGN_PASSWORD` (the release key of the suite, never in the repository), and
write access of this repository to the packages `papaia-me` and
`papaia-signatures`.

## Image scan

`make image-scan` scans the built image with the scanner pinned by version and
digest in the `Makefile` (`SCAN_IMAGE`). The scanner writes its complete JSON
report: every severity, with and without a fix, nothing ignored or filtered.
`scripts/image_scan.py` decides from that report:

| Finding | Effect |
| --- | --- |
| CRITICAL or HIGH with a fix (`FixedVersion` set: one version or a list such as `1.26.19, 2.2.2`) | fails the scan, unless a third-party entry below covers it |
| CRITICAL or HIGH without a fix | passes; listed in the output, in `no-fix.txt` and in the step summary |
| MEDIUM, LOW, UNKNOWN | counted in the step summary, not gated |

The same gate runs in the job "Image build" of `ci.yml` on every push and pull
request and in the release before anything is pushed.

### Report

Every run keeps the artifact `image-scan-report` for 90 days, also when the
scan failed:

- `papaia-me.json`: the complete JSON report of the scanner;
- `no-fix.txt`: one line per CRITICAL or HIGH finding without a fix, with the
  scanned image, platform, id, package, installed version and severity.

The step summary of the run shows the counts per image: failing, excepted,
without fix, medium, low and unknown. Titles and descriptions of the report are
never printed. Locally: `make image-scan REPORT=<file> NO_FIX=<file>`.

The gate itself is checked twice before the real scan: `make scan-gate-selftest`
runs the seeded reports in `tests/fixtures/scan/` through it (the report with a
fixable CRITICAL and HIGH finding must fail and name both, the one without a fix
must pass and list both), and `make image-scan-fixture` must fail on an old
image with known fixable findings. Either step fails the job when the gate
passes what it should block.

### Exceptions

A finding with a fix in the own image `ghcr.io/fidonis/papaia-me` is fixed by
a rebuild or a re-pin of the base image, never excepted. Findings without a fix
need no entry; an entry that covers only such findings fails the scan.

The only exception `docker/me/scan-exceptions.yaml` accepts is for a
third-party image whose distribution already ships the fixed package while the
upstream image is not rebuilt yet. It is scoped to one digest and lasts at most
14 days:

```yaml
vulnerabilities:
  - id: CVE-2026-12345
    image: docker.io/library/postgres:18.3@sha256:<digest pinned by this repository>
    package: libexample1
    statement: distribution fix available, upstream image not rebuilt yet
    added: 2026-12-01
    expires: 2026-12-15        # at most 14 days after added
    countersignature: pending  # "signed YYYY-MM-DD" once the security officer signs
```

`make lint` and the scan refuse an entry without a digest, for a digest the
repository no longer pins (`Makefile`, `docker/me/Dockerfile`,
`docker/me/compose*.yaml`), for the own image, with a longer term, with
unknown fields or twice; an expired entry fails both until it is removed or the
image is re-pinned. Like every entry, it needs the security officer's
countersignature (`pending` until signed).

An entry takes effect only for an image the gate actually scans: the scan
applies it when the scanned image or a registry digest of its report matches
the entry. Today only the own image and the fixture are scanned, so an entry
for the pinned postgres image has no effect until a scan of that image is added
(follow-up work); until then a fixable finding there is not gated at all.

### Monthly review

On the first working day of each month a maintainer:

1. opens the latest run of `ci.yml` on the milestone branch, or on the default
   branch when there is none, and downloads `no-fix.txt` from its artifact
   `image-scan-report`;
2. checks for each listed finding whether a fix has appeared; where it has,
   rebuilds the image or re-pins the base or third-party image (the next run
   then blocks on it until that is done);
3. adds one row to the table below.

| Date | Run | Counts per image | Actions |
| --- | --- | --- | --- |

## Pinning a published image

The core profile `me` runs exactly the image the release workflow signed. After
a release:

1. Take the pin `ghcr.io/fidonis/papaia-me:X.Y.Z@sha256:<digest>` and the key
   fingerprint from the summary of the release run. Only this digest is
   signed; a digest built anywhere else (a local `make image`, a dry run) is
   never pinned.
2. Check it as in [Checking a published image](#checking-a-published-image):
   pull by digest on a host without a local build, verify the signature with
   the suite's release key, read the version label.
3. Move the pins of the core (its compose file of the profile `me`, its list
   of service images and the suite bill of materials) to this pin with the
   core's re-pin procedure, and run the core's pin check, which resolves every
   pinned digest against the registry.

A pin that names a digest the registry does not serve, or a tag that points
at another digest, fails the core's pin check; nothing is pinned by tag
alone.

## Dry run on a test tag

`make release-dry-run` takes the steps of the release workflow on this host,
for its architecture, without the release key and without ghcr.io:

```sh
make release-dry-run TAG=v0.1.0 PROJECT=<name> PORT=<free port> [SUBNET=<cidr>] \
  [EXPECT_DIGEST=sha256:<digest>] [NO_SCAN=1]
```

1. The tag check of step 1 above (`TAG` must name the project version; the tag
   itself is not created).
2. `make image` with the version and revision labels, then the image scan with
   the pinned scanner (`NO_SCAN=1` skips it; the report then says so).
3. A registry (`registry:2.8.3`, pinned by digest) under the Compose project
   `PROJECT`, on `127.0.0.1:PORT` only, read-only, with its own network and
   volume.
4. Push to `127.0.0.1:PORT/fidonis/papaia-me:<version>`, then the same digest
   comparison as the workflow: the digest the push reported must be the one
   the registry serves for the tag, and with `EXPECT_DIGEST` also the recorded
   one.
5. The version label of the image.
6. A signature by digest in the payload format of cosign 2, made with a key
   that exists only in memory for this run, checked with
   `scripts/verify_signature.py`.
7. The publish step is reported as skipped: the multi-arch push to ghcr.io and
   the signature with the release key need the owner's secrets.

The registry, its network and volume and the images of the run are removed at
the end, also after a failure. The JSON report names the steps, the local pin
and the fingerprint of the run's key, never key material; the release key and
its password are not read.

## Checking a published image

The public key is the release key of the suite, published by the core as
`compat/release-key.pub`. Obtain it from there (or out of band) and compare its
fingerprint with the one in the release notes.

```sh
IMAGE=ghcr.io/fidonis/papaia-me
DIGEST=sha256:<digest of the pin>

docker pull "${IMAGE}@${DIGEST}"

# Signature with cosign
COSIGN_REPOSITORY=ghcr.io/fidonis/papaia-signatures \
  cosign verify --key release-key.pub "${IMAGE}@${DIGEST}"

# The same check without cosign on the checking host: download the signature
# anywhere, then verify it here with Python and the repository's lock file.
COSIGN_REPOSITORY=ghcr.io/fidonis/papaia-signatures \
  cosign download signature "${IMAGE}@${DIGEST}" > signatures.jsonl
uv run --locked python scripts/verify_signature.py --key release-key.pub \
  --digest "${DIGEST}" --reference "${IMAGE}" --download signatures.jsonl

# SBOM of each architecture
docker buildx imagetools inspect "${IMAGE}@${DIGEST}" --format '{{ json .SBOM }}'

# Version label
docker image inspect "${IMAGE}@${DIGEST}" \
  --format '{{ index .Config.Labels "org.opencontainers.image.version" }}'
```

`scripts/verify_signature.py` accepts only an ECDSA P-256 public key, a
payload that names exactly the given digest and repository, and a signature
over the exact payload bytes; it exits 0 when at least one downloaded
signature is valid.
