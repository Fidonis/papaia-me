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
   `make image-scan`). A fixable HIGH or CRITICAL finding that is not an
   unexpired exception in `docker/me/scan-exceptions.yaml` stops the release
   before anything is pushed.
3. Builds both architectures and pushes the multi-arch index with an SPDX SBOM
   and a minimal provenance attestation per architecture.
4. Signs the index digest with the release key (`cosign sign --key`, cosign
   2.4.1). The signature is stored in `ghcr.io/fidonis/papaia-signatures`
   (`COSIGN_REPOSITORY`), the repository the core reads image signatures from.
5. Checks the signature twice, with `cosign verify` and with
   `scripts/verify_signature.py`, and checks that both architectures carry an
   SBOM.
6. Writes the pin `ghcr.io/fidonis/papaia-me:X.Y.Z@sha256:<digest>` and the
   key fingerprint into the job summary. The core takes this pin into the
   profile `me` and the suite bill of materials.

Repository settings the workflow needs: the secrets `COSIGN_PRIVATE_KEY` and
`COSIGN_PASSWORD` (the release key of the suite, never in the repository), and
write access of this repository to the packages `papaia-me` and
`papaia-signatures`.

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
