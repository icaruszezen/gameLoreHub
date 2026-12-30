.PHONY: help install dev build start test lint check

help:
	@echo "GameLoreHub commands:"
	@echo "  make install  - Install backend (uv) and frontend (pnpm) dependencies"
	@echo "  make dev      - Start FastAPI (reload) + Vite dev server with /api & /mcp proxy"
	@echo "  make build    - Build production frontend bundle into frontend/dist/"
	@echo "  make start    - Start single-process FastAPI serving API + frontend/dist/"
	@echo "  make lint     - Run backend (ruff) and frontend (eslint) checks"
	@echo "  make test     - Run backend (pytest) and frontend (tsc) checks"
	@echo "  make check    - Run lint, test, and production frontend build"

install:
	cd backend && uv sync
	cd frontend && pnpm install

dev:
	python3 scripts/dev.py

build:
	cd frontend && pnpm run build

start:
	cd backend && GAMELORE_ENV=production uv run python -m app

lint:
	cd backend && uv run ruff check app tests ../scripts/dev.py
	cd frontend && pnpm run lint

test:
	cd backend && uv run pytest
	cd frontend && pnpm run typecheck

check: lint test build
