# VoiceOps AI developer commands. Every target is a thin wrapper around a command you can
# run directly; scripts/dev.ps1 provides the same commands on Windows without make.

COMPOSE ?= docker compose
SEED_DAYS ?= 14
SEED_CALLS ?= 300
SEED ?= 42

.DEFAULT_GOAL := help
.PHONY: help setup up down reset migrate seed stream scenario logs ps test test-backend test-web \
        lint fmt typecheck build e2e load screenshots tf-validate

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

setup: ## Install backend (uv) and dashboard (npm) dependencies for local development
	cd apps/backend && uv sync
	cd apps/web && npm ci

up: ## Build and start the full local stack
	$(COMPOSE) up -d --build

down: ## Stop the stack (keeps data)
	$(COMPOSE) down

reset: ## Stop the stack and delete all local data volumes
	$(COMPOSE) down -v

migrate: ## Apply database migrations
	$(COMPOSE) run --rm migrate

seed: ## Backfill deterministic synthetic history (SEED_DAYS, SEED_CALLS, SEED)
	$(COMPOSE) run --rm sim seed --days $(SEED_DAYS) --calls-per-day $(SEED_CALLS) --seed $(SEED)

stream: ## Stream live synthetic calls for 10 minutes
	$(COMPOSE) run --rm sim stream --duration-minutes 10

scenario: ## Run a failure scenario: make scenario NAME=error_spike
	$(COMPOSE) run --rm sim scenario $(NAME)

logs: ## Follow API and worker logs
	$(COMPOSE) logs -f api worker

ps: ## Show service health
	$(COMPOSE) ps

test: test-backend test-web ## Run all unit and integration tests

test-backend: ## Backend unit + integration tests (needs postgres and elasticmq from `make up`)
	cd apps/backend && uv run pytest

test-web: ## Dashboard unit tests
	cd apps/web && npm test

lint: ## Lint backend and dashboard
	cd apps/backend && uv run ruff check . && uv run ruff format --check .
	cd apps/web && npm run lint

fmt: ## Format backend code
	cd apps/backend && uv run ruff format . && uv run ruff check --fix .

typecheck: ## Type-check backend (mypy strict) and dashboard (tsc)
	cd apps/backend && uv run mypy voiceops
	cd apps/web && npm run typecheck

build: ## Build container images
	$(COMPOSE) build

e2e: ## End-to-end smoke test against the running stack
	cd apps/backend && uv run python ../../tests/e2e/smoke.py

load: ## k6 load test of the webhook gateway (Docker; no local k6 needed)
	$(COMPOSE) --profile load run --rm k6

screenshots: ## Capture dashboard screenshots from the running stack into docs/screenshots
	cd apps/web && node scripts/screenshots.mjs http://localhost:3000

tf-validate: ## Format-check and validate Terraform without a backend or credentials
	cd infra/terraform && terraform fmt -check -recursive && terraform init -backend=false -input=false && terraform validate
