.PHONY: help install dev build start run verify-mcp test lint check

help:
	@echo "GameLoreHub commands:"
	@echo "  make install     - Install backend (uv) and frontend (pnpm) dependencies"
	@echo "  make dev         - Start FastAPI (reload) + Vite dev server with /api & /mcp proxy"
	@echo "  make build       - Build production frontend bundle into frontend/dist/"
	@echo "  make start       - Start single-process server (auto-builds frontend if missing)"
	@echo "  make run         - Rebuild frontend bundle and start single-process server"
	@echo "  make verify-mcp  - Run live single-process E2E verification with real MCP client"
	@echo "  make lint        - Run backend (ruff) and frontend (eslint) checks"
	@echo "  make test        - Run backend (pytest) and frontend (tsc) checks"
	@echo "  make check       - Run lint, test, and production frontend build"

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
