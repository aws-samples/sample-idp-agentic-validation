# SPDX-License-Identifier: Apache-2.0
# doc-validator: project commands.
#   make help                 lists the targets
#   make <target> ENV=<env>   uses infra/config/<env>.yaml (default: dev)
ENV ?= dev
UV  := uv run --all-packages
# CDK CLI pinned and always fetched from the public registry (not from a private npmrc)
NPM_REGISTRY ?= https://registry.npmjs.org
CDK := npm_config_registry=$(NPM_REGISTRY) npx --yes aws-cdk@2.1148.0

# The AWS profile is only resolved in the targets that use AWS (AWS_PROFILE wins over the YAML)
define resolve_profile
$(or $(AWS_PROFILE),$(shell $(UV) python scripts/config_get.py $(ENV) aws_profile 2>/dev/null))
endef
AWS_ENV = AWS_PROFILE=$(call resolve_profile) JSII_SILENCE_WARNING_DEPRECATED_NODE_VERSION=1

# Files under version control (tracked + new, without ignored ones), relative to this folder.
# Works whether doc-validator is its own repo or a subfolder of another one.
FILES = $(shell git ls-files --cached --others --exclude-standard . 2>/dev/null)
DETECT_SECRETS := uvx --from detect-secrets==1.5.0

.DEFAULT_GOAL := help
.PHONY: help install precommit secrets-baseline lint format test check dataset dataset-verify \
	eval-fastgate eval-adversarial build-lambdas synth preflight diff bootstrap deploy destroy audit-deps portal-audit \
	require-admin-email portal-install portal-check portal-dev portal admin-user smoke-api gate pipeline-push check-all demo demo-files demo-seed demo-curl

help: ## Lists the available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Installs the dependencies (uv)
	uv sync --all-packages

precommit: ## detect-secrets + block of real infra/config/<env>.yaml
	@test -n "$(FILES)" || { echo "precommit needs a git checkout"; exit 1; }
	$(DETECT_SECRETS) detect-secrets-hook --baseline .secrets.baseline \
		$(filter-out uv.lock %package-lock.json .secrets.baseline,$(FILES))
	@bad=$$(printf '%s\n' $(FILES) | grep -E '^infra/config/[^/]+\.ya?ml$$' \
		| grep -v '^infra/config/example\.yaml$$' || true); \
	if [ -n "$$bad" ]; then echo "Only infra/config/example.yaml can be versioned: $$bad"; exit 1; fi

secrets-baseline: ## Regenerates .secrets.baseline from the versioned files (review the diff)
	$(DETECT_SECRETS) detect-secrets scan \
		$(filter-out uv.lock %package-lock.json .secrets.baseline,$(FILES)) > .secrets.baseline

lint: ## Ruff (lint + format check)
	$(UV) ruff check .
	$(UV) ruff format --check .

format: ## Applies ruff format and autofixes
	$(UV) ruff format .
	-$(UV) ruff check --fix --quiet .
	$(UV) ruff format --quiet .

test: ## Unit tests (excludes the ones marked @aws)
	$(UV) pytest -m "not aws"

check: precommit lint test ## precommit + lint + test

dataset: ## Generates the generic synthetic dataset (dev + test) in eval/dataset (no AWS)
	$(UV) python -m eval.generator --split all --out eval/dataset

dataset-verify: ## Regenerates in a temp dir and checks that the sha256 match
	@tmp=$$(mktemp -d); trap 'rm -rf $$tmp' EXIT; \
	$(UV) python -m eval.generator --split all --out $$tmp >/dev/null && \
	for s in dev test; do \
		diff -q $$tmp/$$s/manifest.jsonl eval/dataset/$$s/manifest.jsonl >/dev/null \
			&& echo "OK $$s reproducible" || { echo "FAIL $$s differs"; exit 1; }; \
	done

SPLIT ?= test
OCR ?= oracle
eval-fastgate: ## FastGate eval + gate (SPLIT=test, OCR=oracle|textract). Fails below 95%
	@test -f eval/dataset/$(SPLIT)/manifest.jsonl || $(MAKE) dataset
	$(UV) python -m eval.runner --split $(SPLIT) --ocr $(OCR)

eval-adversarial: ## Adversarial FastGate eval (informational, never a gate)
	$(UV) python -m eval.generator --split adversarial --out eval/dataset
	$(UV) python -m eval.runner --split adversarial

build-lambdas: ## Packages the Lambdas (ARM64, no Docker) in infra/build/lambda/
	$(UV) python scripts/build_lambdas.py

synth: build-lambdas ## cdk synth (cdk-nag included: unacknowledged findings fail)
	cd infra && $(AWS_ENV) $(CDK) synth -c env=$(ENV) --quiet

preflight: ## Read-only checks: account guard, Node 22/24, CDK bootstrap
	$(AWS_ENV) $(UV) python scripts/preflight.py $(ENV)

diff: build-lambdas ## Changes a deploy would make in ENV (read-only)
	cd infra && $(AWS_ENV) $(CDK) diff -c env=$(ENV)

bootstrap: ## cdk bootstrap of the ENV account/region (CREATES resources, once)
	cd infra && $(AWS_ENV) $(CDK) bootstrap -c env=$(ENV) \
		aws://$$($(UV) python ../scripts/config_get.py $(ENV) account)/$$($(UV) python ../scripts/config_get.py $(ENV) region)

# The portal administrator comes from the environment (never versioned). Fails if it is missing.
require-admin-email:
	@test -n "$(ADMIN_EMAIL)" || { echo "ERROR: set ADMIN_EMAIL (e.g. make deploy ENV=$(ENV) ADMIN_EMAIL=admin@example.com)"; exit 1; }

deploy: require-admin-email preflight build-lambdas ## Deploys every stack in ENV and creates the admin (ADMIN_EMAIL required)
	cd infra && $(AWS_ENV) $(CDK) deploy -c env=$(ENV) --all
	$(AWS_ENV) ADMIN_EMAIL="$(ADMIN_EMAIL)" $(UV) python scripts/admin_user.py $(ENV)

destroy: build-lambdas ## Deletes the ENV stacks (with removal=retain the data is kept)
	cd infra && $(AWS_ENV) $(CDK) destroy -c env=$(ENV) --all

audit-deps: ## pip-audit over uv.lock (fails on known CVEs; needs network)
	$(UV) python scripts/audit_deps.py

PORTAL_NPM := cd portal && npm_config_registry=$(NPM_REGISTRY) npm
portal-install: ## Installs the admin portal dependencies (exact versions, package-lock)
	$(PORTAL_NPM) ci --no-audit --no-fund

portal-check: ## Portal: typecheck + lint + tests (vitest, simulated API)
	$(PORTAL_NPM) run typecheck
	$(PORTAL_NPM) run lint
	$(PORTAL_NPM) test

portal-audit: ## npm audit of the portal production dependencies (needs network, not part of check)
	$(PORTAL_NPM) audit --omit=dev --audit-level=high
portal-dev: ## Portal on http://127.0.0.1:5173 with the simulated API (loopback only)
	$(PORTAL_NPM) run dev

check-all: check portal-check ## Everything the pipeline checks before synth

portal: ## Builds the portal with the deployed config and publishes it (S3 + CloudFront)
	$(AWS_ENV) $(UV) python scripts/deploy_portal.py $(ENV)

admin-user: require-admin-email ## Creates the portal administrator from ADMIN_EMAIL (temporary password by email)
	$(AWS_ENV) ADMIN_EMAIL="$(ADMIN_EMAIL)" $(UV) python scripts/admin_user.py $(ENV)

smoke-api: ## Deployed API: 401 on every route without a token; 200 with the IdP test client
	$(AWS_ENV) $(UV) python scripts/smoke_api.py $(ENV)

gate: ## Eval gate as in the pipeline (negatives + samples of ENV)
	$(AWS_ENV) $(UV) python scripts/ci_eval_gate.py $(ENV)

pipeline-push: ## Uploads the current commit and the config to the pipeline and starts it
	$(AWS_ENV) $(UV) python scripts/pipeline_push.py $(ENV)

demo: ## Local walkthrough without AWS: FastGate + simulated agent + events, then the FastGate eval
	$(UV) python scripts/demo.py
	@$(MAKE) --no-print-directory eval-fastgate

demo-files: ## Synthetic PDFs of the curl demo (an SME credit application) in examples/curl-demo/files
	$(UV) python scripts/demo_files.py

demo-seed: demo-files ## Loads the demo catalog and samples in ENV (invokes the admin Lambda)
	$(AWS_ENV) $(UV) python scripts/demo_seed.py $(ENV)

# API_URL, AUTH0_DOMAIN and AUTH0_AUDIENCE come from the deployment if not set;
# AUTH0_CLIENT_ID and AUTH0_CLIENT_SECRET must be in the environment (the script fails otherwise)
demo-curl: ## 7 documents in one request with curl (needs AUTH0_CLIENT_ID and AUTH0_CLIENT_SECRET)
	@export $(AWS_ENV); \
	export API_URL=$${API_URL:-$$(aws cloudformation describe-stacks --region $$($(UV) python scripts/config_get.py $(ENV) region) \
		--stack-name $$($(UV) python scripts/config_get.py $(ENV) prefix)-api \
		--query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)}; \
	auth=$$(aws ssm get-parameter --region $$($(UV) python scripts/config_get.py $(ENV) region) \
		--name /$$($(UV) python scripts/config_get.py $(ENV) prefix)/auth/service --query Parameter.Value --output text); \
	export AUTH0_DOMAIN=$${AUTH0_DOMAIN:-$$(echo "$$auth" | jq -r .domain)}; \
	export AUTH0_AUDIENCE=$${AUTH0_AUDIENCE:-$$(echo "$$auth" | jq -r .audience)}; \
	./examples/curl-demo/run.sh
