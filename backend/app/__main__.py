"""CLI entrypoint for running GameLoreHub via `python -m app`."""

from __future__ import annotations

import argparse

import uvicorn

from app.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Run GameLoreHub FastAPI server.")
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development.")
    parser.add_argument("--host", default=None, help="Override bind host (default from settings).")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Override bind port (default from settings).",
    )
    args = parser.parse_args()

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=args.host or settings.host,
        port=args.port or settings.port,
        reload=args.reload,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
