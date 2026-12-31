.PHONY: help install dev build start run verify-mcp test lint check docker-build docker-up docker-down docker-logs

help:
	@echo "GameLoreHub commands:"
	@echo "  make install      - Install backend (uv) and frontend (pnpm) dependencies"
	@echo "  make dev          - Start FastAPI (reload) + Vite dev server with /api & /mcp proxy"
	@echo "  make build        - Build production frontend bundle into frontend/dist/"
	@echo "  make start        - Start single-process server (auto-builds frontend if missing)"
	@echo "  make run          - Rebuild frontend bundle and start single-process server"
	@echo "  make verify-mcp   - Run live single-process E2E verification with real MCP client"
	@echo "  make docker-build - Build the single-container production Docker image"
	@echo "  make docker-up    - Build and start GameLoreHub in Docker with persistent ./data mount"
	@echo "  make docker-down  - Gracefully stop and remove the Docker container (checkpoints SQLite WAL)"
	@echo "  make docker-logs  - Follow Docker container logs"
	@echo "  make lint         - Run backend (ruff) and frontend (eslint) checks"
	@echo "  make test         - Run backend (pytest) and frontend (tsc) checks"
	@echo "  make check        - Run lint, test, and production frontend build"

install:
	cd backend && uv sync
	cd frontend && pnpm install

dev:
	python3 scripts/dev.py

build:
	cd frontend && pnpm run build

start:
	python3 scripts/start.py

run:
	python3 scripts/start.py --build

verify-mcp:
	cd backend && uv run python ../scripts/verify_mcp.py

lint:
	cd backend && uv run ruff check app tests ../scripts/dev.py ../scripts/start.py ../scripts/verify_mcp.py
	cd frontend && pnpm run lint

test:
	cd backend && uv run pytest
	cd frontend && pnpm run typecheck

check: lint test build

docker-build:
	docker compose build

docker-up:
	@DATA_DIR="$${GAMELORE_HOST_DATA_DIR:-}"; \
	if [ -z "$$DATA_DIR" ] && ! grep -Eq '^[[:space:]]*GAMELORE_HOST_DATA_DIR=' .env 2>/dev/null; then \
		case "$(CURDIR)" in \
			/Users/*) ;; \
			*) \
				if [ -d /opt/orbstack-guest ] && [ -d "/mnt/machines/$$(hostname)$(CURDIR)" ]; then \
					DATA_DIR="/mnt/machines/$$(hostname)$(CURDIR)/data"; \
					echo "[docker] Detected OrbStack Linux VM; mounting $$DATA_DIR -> /app/data"; \
				fi ;; \
		esac; \
	fi; \
	if [ -n "$$DATA_DIR" ]; then \
		GAMELORE_HOST_DATA_DIR="$$DATA_DIR" docker compose up -d --build; \
	else \
		docker compose up -d --build; \
	fi

docker-down:
	docker compose down

docker-logs:
	docker compose logs -f
