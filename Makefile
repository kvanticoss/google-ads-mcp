# Makefile for building and deploying the Google Ads MCP server to Cloud Run.
#
# Flow: build the image locally with Docker, push it to a named Artifact
# Registry repo, then deploy that exact tagged image to Cloud Run.
# All configuration is sourced from a local .env file (see env.template).
#
# One-shot build + push + deploy:   make deploy
# See available targets:            make help

SHELL := /bin/bash
.ONESHELL:
.SHELLFLAGS := --noprofile --norc -eu -o pipefail -c

# ---------------------------------------------------------------------------
# Load .env (if present) and export every variable into recipe shells.
# ---------------------------------------------------------------------------
ifneq (,$(wildcard ./.env))
include .env
export
endif

# Deployment target (overridable via .env, but defaulted here).
PROJECT_ID   ?= gcp_project_id
REGION       ?= europe-north1
SERVICE_NAME ?= $(or $(SERVICE),google-ads-mcp)

# Artifact Registry. For gcr.io compatibility repositories, Artifact Registry
# shows the repository as `eu.gcr.io`; the GitHub-style path is the image name.
AR_HOST       ?= eu.gcr.io
AR_LOCATION   ?= europe
AR_REPO       ?= $(AR_HOST)
AR_IMAGE_PATH ?= github.com/kvanticoss/$(SERVICE_NAME)

# Image tag defaults to the current git short SHA for immutable, rollbackable
# revisions; override with `make deploy IMAGE_TAG=v1.2.3`.
IMAGE_TAG    ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo latest)
IMAGE        := $(AR_HOST)/$(PROJECT_ID)/$(AR_IMAGE_PATH)
IMAGE_REF    := $(IMAGE):$(IMAGE_TAG)

# Docker's embedded DNS can be flaky on some Linux setups. Use host networking
# for build RUN steps by default; override with DOCKER_BUILD_NETWORK=default.
DOCKER_BUILD_NETWORK ?= host
DOCKER_BUILD_NETWORK_FLAG := $(if $(strip $(DOCKER_BUILD_NETWORK)),--network $(DOCKER_BUILD_NETWORK),)

.DEFAULT_GOAL := help

# ---------------------------------------------------------------------------
# help
# ---------------------------------------------------------------------------
.PHONY: help
help:
	@echo "Google Ads MCP — Cloud Run targets"
	@echo ""
	@echo "  make deploy       Build + push + deploy the image to Cloud Run"
	@echo "  make build        Build the image locally with Docker"
	@echo "  make push         Push the built image to Artifact Registry"
	@echo "  make repo         Create the Artifact Registry repo (idempotent)"
	@echo "  make auth-docker  Configure Docker to authenticate to Artifact Registry"
	@echo "  make url          Print the deployed service URL"
	@echo "  make logs         Tail the service logs"
	@echo "  make delete       Delete the Cloud Run service"
	@echo "  make check        Verify required tooling and env vars are present"
	@echo ""
	@echo "Image: $(IMAGE_REF)"
	@echo "Docker build network: $(or $(DOCKER_BUILD_NETWORK),default)"
	@echo "Configuration is read from .env (copy env.template to .env first)."

# ---------------------------------------------------------------------------
# check — fail fast if prerequisites or required env vars are missing
# ---------------------------------------------------------------------------
.PHONY: check
check:
	@command -v gcloud >/dev/null || { echo "ERROR: gcloud CLI not found. Install the Google Cloud SDK."; exit 1; }
	command -v docker >/dev/null || { echo "ERROR: docker not found. Install Docker."; exit 1; }
	[ -f .env ] || { echo "ERROR: .env not found. Copy env.template to .env and fill it in."; exit 1; }
	deploy_missing=""
	for var in PROJECT_ID REGION SERVICE_NAME AR_HOST AR_LOCATION AR_REPO AR_IMAGE_PATH; do
	  if [ -z "$${!var:-}" ]; then deploy_missing="$$deploy_missing $$var"; fi
	done
	if [ -n "$$deploy_missing" ]; then
	  echo "ERROR: required deployment variable(s) missing in .env/Makefile:$$deploy_missing"
	  exit 1
	fi
	if [ "$(PROJECT_ID)" = "gcp_project_id" ]; then
	  echo "ERROR: PROJECT_ID is still set to the placeholder value."
	  exit 1
	fi
	missing=""
	for var in GOOGLE_ADS_DEVELOPER_TOKEN GOOGLE_ADS_MCP_OAUTH_CLIENT_ID GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET; do
	  if [ -z "$${!var:-}" ]; then missing="$$missing $$var"; fi
	done
	if [ -n "$$missing" ]; then
	  echo "ERROR: required variable(s) missing in .env:$$missing"
	  echo "  (the OAuth client id/secret are required — without them the server"
	  echo "   runs stdio transport and never binds a port on Cloud Run.)"
	  exit 1
	fi
	echo "OK: gcloud + docker present and required env vars set."

# ---------------------------------------------------------------------------
# repo — create the Artifact Registry Docker repo if it does not exist
# ---------------------------------------------------------------------------
.PHONY: repo
repo:
	@if gcloud artifacts repositories describe "$(AR_REPO)" \
	     --project "$(PROJECT_ID)" --location "$(AR_LOCATION)" >/dev/null 2>&1; then
	  echo ">> Artifact Registry repo '$(AR_REPO)' already exists in $(AR_LOCATION)."
	else
	  echo ">> Creating Artifact Registry repo '$(AR_REPO)' in $(AR_LOCATION) ..."
	  gcloud artifacts repositories create "$(AR_REPO)" \
	    --project "$(PROJECT_ID)" --location "$(AR_LOCATION)" \
	    --repository-format docker \
	    --description "Container images for $(SERVICE_NAME)"
	fi

# ---------------------------------------------------------------------------
# auth-docker — register gcloud as a Docker credential helper for the AR host
# ---------------------------------------------------------------------------
.PHONY: auth-docker
auth-docker:
	@gcloud auth configure-docker "$(AR_HOST)" --quiet

# ---------------------------------------------------------------------------
# verify-clean — refuse to build if ads_mcp/ has uncommitted changes, so the
# git-SHA image tag always corresponds to the code that was built. Changes
# elsewhere (Makefile, README, .env, ...) do not count. Override: ALLOW_DIRTY=1
# ---------------------------------------------------------------------------
.PHONY: verify-clean
verify-clean:
	@if [ -n "$(ALLOW_DIRTY)" ]; then
	  echo ">> ALLOW_DIRTY set — skipping ads_mcp/ clean check."
	elif [ -n "$$(git status --porcelain -- ads_mcp 2>/dev/null)" ]; then
	  echo "ERROR: uncommitted changes in ads_mcp/ — refusing to build a dirty image."
	  echo "       The image is tagged with the git SHA ($(IMAGE_TAG)), which would"
	  echo "       not match what is built. Commit/stash, or set ALLOW_DIRTY=1 to override."
	  git status --short -- ads_mcp
	  exit 1
	else
	  echo "OK: ads_mcp/ is clean."
	fi

# ---------------------------------------------------------------------------
# build — build the image locally (forced linux/amd64 for Cloud Run)
# ---------------------------------------------------------------------------
.PHONY: build
build: check verify-clean
	@echo ">> Building $(IMAGE_REF) ..."
	docker build --platform linux/amd64 $(DOCKER_BUILD_NETWORK_FLAG) -t "$(IMAGE_REF)" -t "$(IMAGE):latest" .

# ---------------------------------------------------------------------------
# push — push the built image to Artifact Registry
# ---------------------------------------------------------------------------
.PHONY: push
push: repo auth-docker build
	@echo ">> Pushing $(IMAGE_REF) ..."
	docker push "$(IMAGE_REF)"
	docker push "$(IMAGE):latest"

# ---------------------------------------------------------------------------
# deploy — deploy the pushed image to Cloud Run, then heal BASE_URL
# ---------------------------------------------------------------------------
.PHONY: deploy
deploy: push
	@# Build the env var string for Cloud Run.
	# Use @ as the gcloud delimiter so JSON values can contain commas.
	envs="^@^GOOGLE_ADS_DEVELOPER_TOKEN=$$GOOGLE_ADS_DEVELOPER_TOKEN"
	envs="$$envs@GOOGLE_ADS_MCP_OAUTH_CLIENT_ID=$$GOOGLE_ADS_MCP_OAUTH_CLIENT_ID"
	envs="$$envs@GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET=$$GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET"
	if [ -n "$${GOOGLE_ADS_LOGIN_CUSTOMER_ID:-}" ]; then
	  envs="$$envs@GOOGLE_ADS_LOGIN_CUSTOMER_ID=$$GOOGLE_ADS_LOGIN_CUSTOMER_ID"
	fi
	if [ -n "$${GOOGLE_ADS_MCP_BASE_URL:-}" ]; then
	  envs="$$envs@GOOGLE_ADS_MCP_BASE_URL=$$GOOGLE_ADS_MCP_BASE_URL"
	fi
	if [ -n "$${GOOGLE_ADS_MCP_ALLOWED_DOMAINS:-}" ]; then
	  envs="$$envs@GOOGLE_ADS_MCP_ALLOWED_DOMAINS=$$GOOGLE_ADS_MCP_ALLOWED_DOMAINS"
	fi

	echo ">> Deploying $(IMAGE_REF) to $(PROJECT_ID)/$(REGION) ..."
	gcloud run deploy "$(SERVICE_NAME)" \
	  --image "$(IMAGE_REF)" \
	  --project "$(PROJECT_ID)" \
	  --region "$(REGION)" \
	  --platform managed \
	  --allow-unauthenticated \
	  --min-instances 0 \
	  --max-instances 1 \
	  --port 8080 \
	  --set-env-vars "$$envs"

	# Resolve the real service URL and ensure BASE_URL matches (needed for OAuth).
	url="$$(gcloud run services describe "$(SERVICE_NAME)" \
	  --project "$(PROJECT_ID)" --region "$(REGION)" \
	  --format 'value(status.url)')"
	if [ "$${GOOGLE_ADS_MCP_BASE_URL:-}" != "$$url" ]; then
	  echo ">> Setting GOOGLE_ADS_MCP_BASE_URL=$$url (was '$${GOOGLE_ADS_MCP_BASE_URL:-<unset>}')"
	  gcloud run services update "$(SERVICE_NAME)" \
	    --project "$(PROJECT_ID)" --region "$(REGION)" \
	    --update-env-vars "GOOGLE_ADS_MCP_BASE_URL=$$url"
	  echo ">> Persist this in your .env so future deploys skip the extra revision:"
	  echo "     GOOGLE_ADS_MCP_BASE_URL=$$url"
	fi
	echo ">> Done. Image: $(IMAGE_REF)  URL: $$url"

# ---------------------------------------------------------------------------
# url / logs / delete — operational helpers
# ---------------------------------------------------------------------------
.PHONY: url
url:
	gcloud run services describe "$(SERVICE_NAME)" \
	  --project "$(PROJECT_ID)" --region "$(REGION)" \
	  --format 'value(status.url)'

.PHONY: logs
logs:
	gcloud run services logs tail "$(SERVICE_NAME)" \
	  --project "$(PROJECT_ID)" --region "$(REGION)"

.PHONY: delete
delete:
	gcloud run services delete "$(SERVICE_NAME)" \
	  --project "$(PROJECT_ID)" --region "$(REGION)" --quiet
