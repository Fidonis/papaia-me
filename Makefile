# papaia Me developer entry points. CI calls the same targets, so a green
# `make lint test` locally means a green pipeline.

SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-builtin-rules

# `--locked` fails when uv.lock is out of date instead of silently rewriting it.
UV_RUN ?= uv run --locked

SHELLCHECK_IMAGE ?= docker.io/koalaman/shellcheck:v0.11.0@sha256:61862eba1fcf09a484ebcc6feea46f1782532571a34ed51fedf90dd25f925a8d
# A local shellcheck is used when installed; otherwise the pinned container.
SHELLCHECK ?= $(shell command -v shellcheck 2>/dev/null || echo 'docker run --rm -v "$(CURDIR):/mnt" -w /mnt $(SHELLCHECK_IMAGE)')
HADOLINT_IMAGE ?= docker.io/hadolint/hadolint:v2.15.1@sha256:32dac94127fd60b7b7e3fbfc65e1383b9b5e25c9bfd7b8536de7a539fe68a12d
# Image scanner (make image-scan), pinned by version and digest of the
# multi-arch index.
SCAN_IMAGE ?= docker.io/aquasec/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb
# An old image with known fixable HIGH and CRITICAL findings: the scan must
# fail on it (make image-scan-fixture), so a gate that passes everything is noticed.
SCAN_FIXTURE_IMAGE ?= docker.io/library/alpine:3.14.0@sha256:adab3844f497ab9171f070d4cae4114b5aec565ac772e2f2579405b78be67c96

.PHONY: help
help: ## List available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.PHONY: bootstrap
bootstrap: ## Install the Python tool chain
	uv sync --locked

# ---------------------------------------------------------------------------
# Lint
# ---------------------------------------------------------------------------
.PHONY: lint
lint: check-no-trace check-foreign-marks check-root-markdown check-licenses check-base-images check-reproducible check-release check-golden check-contract check-backup check-env-contract check-scan-exceptions check-traceability lint-py lint-yaml lint-shell lint-docker ## Run every check, linter and type checker

.PHONY: check-no-trace
check-no-trace: ## Vendor-neutral wording
	scripts/check-no-trace.sh

.PHONY: check-foreign-marks
check-foreign-marks: ## No foreign names, notices or claims
	$(UV_RUN) python scripts/check_foreign_marks.py

.PHONY: check-root-markdown
check-root-markdown: ## Only the listed Markdown files at the repository root
	$(UV_RUN) python scripts/check_root_markdown.py

.PHONY: check-licenses
check-licenses: ## License allowlist for the locked Python environment
	$(UV_RUN) python scripts/check_licenses.py --project . --ignore papaia-me

.PHONY: check-base-images
check-base-images: ## Base images pinned by version and digest and listed in THIRD_PARTY_LICENSES.md
	$(UV_RUN) python scripts/check_base_images.py

.PHONY: check-reproducible
check-reproducible: ## pip byte code with source hashes, SOURCE_DATE_EPOCH in every Dockerfile, make image and the release
	$(UV_RUN) python scripts/check_reproducible_build.py

.PHONY: check-release
check-release: ## One version in pyproject.toml, Makefile, Dockerfile label and compose file
	$(UV_RUN) python scripts/check_release.py

.PHONY: check-golden
# Without FLOW=, ASSIST= or CORE= only the copies are checked against their
# pins; with a checkout of that module the pins are also read at their commits.
check-golden: ## Copies of the modules' recorded answers match their pinned digests
	$(UV_RUN) python scripts/check_golden.py $(if $(FLOW),--flow "$(FLOW)") $(if $(ASSIST),--assist "$(ASSIST)") $(if $(CORE),--core "$(CORE)")

.PHONY: check-contract
check-contract: ## One contract generation and one decision record of the core in the copies and the docs (CORE=<checkout> also reads ADDON_API)
	$(UV_RUN) python scripts/check_contract.py $(if $(CORE),--core "$(CORE)")

.PHONY: check-backup
check-backup: ## Backup declaration agrees with the compose file
	$(UV_RUN) python scripts/check_backup.py

.PHONY: check-env-contract
check-env-contract: ## Compose files and .env.example agree with the variables the image reads
	$(UV_RUN) python scripts/check_env_contract.py

.PHONY: check-scan-exceptions
check-scan-exceptions: ## Every image scan exception has a reason and an expiry that has not passed
	$(UV_RUN) python scripts/check_scan_exceptions.py

.PHONY: check-traceability
check-traceability: ## Every MUSS criterion shows a passing run of the release candidate (docs/traceability.md)
	$(UV_RUN) python scripts/check_traceability.py

.PHONY: check-commits
check-commits: ## DCO and Conventional Commits for RANGE=base..head
	@test -n "$(RANGE)" || { echo "usage: make check-commits RANGE=<base>..HEAD"; exit 2; }
	$(UV_RUN) python scripts/check_commits.py "$(RANGE)"

.PHONY: secrets
secrets: ## Secret scan over the full git history (needs gitleaks on PATH)
	gitleaks git --redact --verbose --exit-code 1 .

.PHONY: vulns
vulns: ## Known vulnerabilities of the locked dependencies (needs osv-scanner on PATH)
	osv-scanner scan source --lockfile uv.lock

.PHONY: lint-py
lint-py: ## ruff (lint + format check) and mypy --strict
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .
	$(UV_RUN) mypy

.PHONY: lint-yaml
lint-yaml: ## yamllint --strict
	$(UV_RUN) yamllint --strict .

.PHONY: lint-shell
lint-shell: ## shellcheck for every tracked shell script
	@files="$$(git ls-files -co --exclude-standard -- '*.sh')"; \
	if [[ -n "$$files" ]]; then $(SHELLCHECK) --severity=style $$files; else echo "lint-shell: no scripts"; fi

.PHONY: lint-docker
lint-docker: ## hadolint for every Dockerfile (container, no local install needed)
	@for f in $$(git ls-files -co --exclude-standard -- '*Dockerfile*'); do \
		echo "hadolint $$f"; docker run --rm -i $(HADOLINT_IMAGE) < "$$f"; \
	done

# ---------------------------------------------------------------------------
# Test and build
# ---------------------------------------------------------------------------
.PHONY: test
test: ## Unit, contract, rights and accessibility tests (stand-ins only, no stack)
	$(UV_RUN) pytest

# The PostgreSQL variants skip without a database; here a skip fails the run.
.PHONY: test-postgres
test-postgres: ## prefs store and migration tests on PostgreSQL, no skip allowed (PREFS_TEST_POSTGRES=host:port, PREFS_TEST_POSTGRES_PASSWORD)
	@test -n "$${PREFS_TEST_POSTGRES:-}" && test -n "$${PREFS_TEST_POSTGRES_PASSWORD:-}" || { echo "usage: PREFS_TEST_POSTGRES=<host:port> PREFS_TEST_POSTGRES_PASSWORD=<password> make test-postgres"; exit 2; }
	@mkdir -p build
	$(UV_RUN) pytest -p no:cacheprovider --junitxml=build/prefs-postgres.xml tests/test_prefs.py tests/test_prefs_migrations.py tests/test_prefs_channel_test.py
	$(UV_RUN) python scripts/check_junit_skips.py build/prefs-postgres.xml

# The kit's browser tool comes from the vendored npm package in kit.lock
# (scripts/design-tools.sh installs it with its peers and Chromium into .pk/).
.PHONY: design-tools
design-tools: ## Install pk-conform of the vendored kit, its locked peers and Chromium into .pk/
	scripts/design-tools.sh

.PHONY: design
design: design-tools ## Design check of the overview, settings pages and entry lists, both themes (optional PORT=, REPORT=)
	scripts/design-check.sh "$(or $(PORT),65460)" "$(or $(REPORT),design-report.json)"

# The suites of tests/acceptance take only addresses and test persons (see README).
.PHONY: conformance
conformance: ## Check a running module API against its declaration (URL=, DECLARATION=, tokens in the environment)
	@test -n "$(URL)" && test -n "$(DECLARATION)" || { echo "usage: make conformance URL=<module api> DECLARATION=<file>"; exit 2; }
	$(UV_RUN) python tests/acceptance/module_check.py --url "$(URL)" --declaration "$(DECLARATION)" $(if $(CA_FILE),--ca-file "$(CA_FILE)") $(if $(JUNIT),--junit "$(JUNIT)")

.PHONY: acceptance
acceptance: ## Drive the area in a running stack (ME=, PERSONS=, passwords in the environment)
	@test -n "$(ME)" && test -n "$(PERSONS)" || { echo "usage: make acceptance ME=<address> PERSONS=\"anna ben\""; exit 2; }
	$(UV_RUN) python tests/acceptance/me_suite.py --me "$(ME)" $(foreach p,$(PERSONS),--person "$(p)") $(if $(CA_FILE),--ca-file "$(CA_FILE)") $(if $(JUNIT),--junit "$(JUNIT)")

.PHONY: backup-check
backup-check: ## Dump and load prefs-db with the declared commands (needs Docker; PROJECT=, PORT= or PORT=0 for a free one, optional SUBNET=, PYTEST=1)
	@test -n "$(PROJECT)" && test -n "$(PORT)" || { echo "usage: make backup-check PROJECT=<compose project> PORT=<host port>"; exit 2; }
	$(UV_RUN) python scripts/live_backup_check.py --project "$(PROJECT)" --port "$(PORT)" $(if $(SUBNET),--subnet "$(SUBNET)") $(if $(PYTEST),--pytest)

.PHONY: requirements
requirements: ## Export the hashed runtime requirements of the image
	uv export --frozen --no-dev --no-emit-project --format requirements-txt -o docker/me/requirements.txt

# The version lives in pyproject.toml only (scripts/check_release.py).
VERSION := $(shell sed -n 's/^version = "\([^"]*\)"$$/\1/p' pyproject.toml)
IMAGE ?= ghcr.io/fidonis/papaia-me:$(VERSION)

.PHONY: image
# SOURCE_DATE_EPOCH is the commit time: every step that writes a date uses it
# (docs/release.md, "Reproducible build").
image: ## Build the image ghcr.io/fidonis/papaia-me:<version> (local only, never pushed)
	docker build -f docker/me/Dockerfile --build-arg VERSION=$(VERSION) \
		--build-arg REVISION=$$(git rev-parse HEAD) \
		--build-arg SOURCE_DATE_EPOCH=$$(git log -1 --format=%ct) -t $(IMAGE) .

.PHONY: image-check
image-check: ## Byte code of the built image is hash-based; me-web and prefs start (optional NAME= container name prefix)
	$(UV_RUN) python scripts/check_image_bytecode.py image --image "$(IMAGE)" $(if $(NAME),--name "$(NAME)")

# Two cold builds of a clean `git archive` export, both platforms, into two OCI
# layouts; fails when the index digests differ. Optional BUILDER=<buildx
# builder> (a fresh one for an independent check), REF=<commit>, WORK=<empty dir>.
.PHONY: image-repro
image-repro: ## Build the image twice from HEAD and compare the index digests (local only, never pushed)
	$(UV_RUN) python scripts/image_repro.py --ref "$(or $(REF),HEAD)" $(if $(BUILDER),--builder "$(BUILDER)") $(if $(WORK),--work "$(WORK)")

# Scanner database cache and container name are optional: SCAN_CACHE=<dir>,
# SCAN_NAME=<container name>. `make image-scan` keeps the complete JSON report
# with REPORT=<file> and appends the HIGH and CRITICAL findings without a fix to
# NO_FIX=<file> (docs/release.md, "Image scan").
SCAN_ARGS = --scanner "$(SCAN_IMAGE)" $(if $(SCAN_CACHE),--cache "$(SCAN_CACHE)") $(if $(SCAN_NAME),--name "$(SCAN_NAME)")
SCAN_OUT_ARGS = $(if $(REPORT),--report "$(REPORT)") $(if $(NO_FIX),--no-fix "$(NO_FIX)")

.PHONY: image-scan
image-scan: ## Scan the built image; fails on HIGH and CRITICAL findings with a fix, lists the rest
	$(UV_RUN) python scripts/image_scan.py $(SCAN_ARGS) $(SCAN_OUT_ARGS) --image "$(IMAGE)"

.PHONY: scan-gate-selftest
scan-gate-selftest: ## The gate fails the seeded fixable report and passes and lists the seeded one without a fix
	$(UV_RUN) python scripts/scan_gate_selftest.py

# Release dry run (docs/release.md): TAG=vX.Y.Z PROJECT=<name> PORT=<registry port>,
# optional SUBNET=<cidr>, EXPECT_DIGEST=sha256:<hex>, NO_SCAN=1.
.PHONY: release-dry-run
release-dry-run: ## Release steps on a test tag against a local registry; publishes nothing
	@test -n "$(TAG)" -a -n "$(PROJECT)" -a -n "$(PORT)" || { echo "usage: make release-dry-run TAG=vX.Y.Z PROJECT=<name> PORT=<port>"; exit 2; }
	$(UV_RUN) python scripts/release_dry_run.py --tag "$(TAG)" --project "$(PROJECT)" --port "$(PORT)" \
		$(if $(SUBNET),--subnet "$(SUBNET)") $(if $(EXPECT_DIGEST),--expect-digest "$(EXPECT_DIGEST)") \
		$(if $(NO_SCAN),--no-scan,--scanner "$(SCAN_IMAGE)")

.PHONY: image-scan-fixture
image-scan-fixture: ## The scan must find fixable HIGH and CRITICAL findings in the fixture image
	$(UV_RUN) python scripts/image_scan.py $(SCAN_ARGS) --image "$(SCAN_FIXTURE_IMAGE)" --pull --expect-findings
