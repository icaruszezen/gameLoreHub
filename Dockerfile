# syntax=docker/dockerfile:1

# --- Stage 1: Build React 19 + Ant Design 6 frontend bundle ---
FROM node:22-slim AS frontend-builder

ARG PNPM_VERSION=12.23.0
ARG PNPM_REGISTRY=""

WORKDIR /build/frontend

RUN if [ -n "${PNPM_REGISTRY}" ]; then \
        npm config set registry "${PNPM_REGISTRY}"; \
    fi \
    && npm install -g "pnpm@${PNPM_VERSION}" \
    && if [ -n "${PNPM_REGISTRY}" ]; then \
        pnpm config set registry "${PNPM_REGISTRY}"; \
    fi

COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
RUN pnpm run build


# --- Stage 2: Resolve & install locked Python production dependencies ---
FROM python:3.12-slim AS backend-builder

ARG PIP_INDEX_URL=""
ARG UV_INDEX_URL=""

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app/backend

RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "${PIP_INDEX_URL}"} uv

COPY backend/pyproject.toml backend/uv.lock ./
RUN if [ -n "${UV_INDEX_URL:-${PIP_INDEX_URL}}" ]; then \
        UV_DEFAULT_INDEX="${UV_INDEX_URL:-${PIP_INDEX_URL}}" uv sync --frozen --no-dev --no-install-project; \
    else \
        uv sync --frozen --no-dev --no-install-project; \
    fi


# --- Stage 3: Minimal single-process runtime image ---
FROM python:3.12-slim AS runtime

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        gosu \
        tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 gamelore \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin gamelore \
    && mkdir -p /app/data /app/backend /app/frontend \
    && chown -R 1000:1000 /app/data

WORKDIR /app

COPY --from=backend-builder /app/backend/.venv /app/backend/.venv
COPY backend/app /app/backend/app
COPY --from=frontend-builder /build/frontend/dist /app/frontend/dist
COPY docker/entrypoint.sh /usr/local/bin/gamelore-entrypoint.sh

RUN chmod +x /usr/local/bin/gamelore-entrypoint.sh

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX="2" \
    PATH="/app/backend/.venv/bin:${PATH}" \
    PYTHONPATH="/app/backend" \
    GAMELORE_ENV="production" \
    GAMELORE_HOST="0.0.0.0" \
    GAMELORE_PORT="8000" \
    GAMELORE_DATA_DIR="/app/data" \
    GAMELORE_FRONTEND_DIST_DIR="/app/frontend/dist"

EXPOSE 8000

VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, sys, urllib.request; port = os.environ.get('GAMELORE_PORT', '8000'); r = urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/health', timeout=3); sys.exit(0 if r.status == 200 else 1)"

ENTRYPOINT ["/usr/local/bin/gamelore-entrypoint.sh"]

# Single-worker uvicorn is mandatory: per-game SQLite write locks and async job queues live in-process.
CMD ["python", "-m", "app"]
