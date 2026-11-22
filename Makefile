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
lint: check-no-trace check-foreign-marks check-licenses check-assets lint-py lint-yaml lint-shell lint-docker ## Run every check, linter and type checker

.PHONY: check-no-trace
check-no-trace: ## Vendor-neutral wording
	scripts/check-no-trace.sh

.PHONY: check-foreign-marks
check-foreign-marks: ## No foreign names, notices or claims
	$(UV_RUN) python scripts/check_foreign_marks.py

.PHONY: check-licenses
check-licenses: ## License allowlist for the locked Python environment
	$(UV_RUN) python scripts/check_licenses.py --project . --ignore papaia-me

.PHONY: check-assets
check-assets: ## Vendored front end assets match their SHA-256 sums
	cd src/app/static && shasum -a 256 -c --quiet SHA256SUMS

.PHONY: check-golden
check-golden: ## Copies of the modules' recorded answers match their checkouts (FLOW=, ASSIST=, CORE= dirs)
	$(UV_RUN) python scripts/check_golden.py $(if $(FLOW),--flow "$(FLOW)") $(if $(ASSIST),--assist "$(ASSIST)") $(if $(CORE),--core "$(CORE)")

.PHONY: check-commits
check-commits: ## DCO and Conventional Commits for RANGE=base..head
	@test -n "$(RANGE)" || { echo "usage: make check-commits RANGE=<base>..HEAD"; exit 2; }
	$(UV_RUN) python scripts/check_commits.py "$(RANGE)"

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

.PHONY: requirements
requirements: ## Export the hashed runtime requirements of the image
	uv export --frozen --no-dev --no-emit-project --format requirements-txt -o docker/me/requirements.txt

.PHONY: assets
assets: ## Rebuild the front end assets into src/app/static (needs Docker)
	scripts/build_assets.sh

IMAGE ?= ghcr.io/fidonis/papaia-me:0.1.0

.PHONY: image
image: ## Build the image ghcr.io/fidonis/papaia-me:0.1.0 (local only, never pushed)
	docker build -f docker/me/Dockerfile -t $(IMAGE) .
