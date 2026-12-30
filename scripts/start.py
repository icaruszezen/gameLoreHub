#!/usr/bin/env python3
"""Build frontend bundle (if needed) and launch GameLoreHub as a single production process."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIR = ROOT_DIR / "frontend"
FRONTEND_INDEX = FRONTEND_DIR / "dist" / "index.html"
DOTENV_PATH = ROOT_DIR / ".env"


def _read_dotenv_defaults() -> dict[str, str]:
    """Parse simple KEY=VALUE entries from root .env for banner display defaults."""
    values: dict[str, str] = {}
    if not DOTENV_PATH.is_file():
        return values
    for raw_line in DOTENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cleaned_key = key.strip()
        cleaned_val = val.strip().strip('"').strip("'")
        if cleaned_key:
            values[cleaned_key] = cleaned_val
    return values


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return


def _kill_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        return


def _build_frontend() -> None:
    print("[start] Building production frontend bundle into frontend/dist/ ...")
    result = subprocess.run(["pnpm", "run", "build"], cwd=FRONTEND_DIR, check=False)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "One-click single-process launcher for GameLoreHub "
            "(Web UI + REST API + /mcp Streamable HTTP)."
        )
    )
    build_group = parser.add_mutually_exclusive_group()
    build_group.add_argument(
        "--build",
        "--rebuild",
        dest="force_build",
        action="store_true",
        help="Always rebuild frontend/dist/ before starting the server.",
    )
    build_group.add_argument(
        "--no-build",
        dest="skip_build",
        action="store_true",
        help="Do not build frontend/dist/ automatically; fail if missing.",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind host (defaults to GAMELORE_HOST or 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port (defaults to GAMELORE_PORT or 8000).",
    )
    args = parser.parse_args()

    if args.force_build or (not args.skip_build and not FRONTEND_INDEX.is_file()):
        _build_frontend()

    if not FRONTEND_INDEX.is_file():
        print(
            "[start] Error: frontend/dist/index.html not found. "
            "Run `make build` or omit `--no-build`.",
            file=sys.stderr,
        )
        return 1

    dotenv = _read_dotenv_defaults()
    env = os.environ.copy()
    env["GAMELORE_ENV"] = "production"

    effective_host = (
        args.host or env.get("GAMELORE_HOST") or dotenv.get("GAMELORE_HOST") or "127.0.0.1"
    )
    raw_port = (
        args.port
        if args.port is not None
        else (env.get("GAMELORE_PORT") or dotenv.get("GAMELORE_PORT") or "8000")
    )
    effective_port = str(raw_port)
    display_host = "127.0.0.1" if effective_host in ("0.0.0.0", "::") else effective_host

    backend_cmd = ["uv", "run", "python", "-m", "app"]
    if args.host:
        backend_cmd.extend(["--host", args.host])
    if args.port is not None:
        backend_cmd.extend(["--port", str(args.port)])

    print("[start] Launching GameLoreHub single-process server:")
    print(f"  - Web UI   : http://{display_host}:{effective_port}/")
    print(f"  - REST API : http://{display_host}:{effective_port}/api/v1/health")
    print(f"  - MCP HTTP : http://{display_host}:{effective_port}/mcp")

    popen_kwargs: dict[str, object] = {"env": env}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(backend_cmd, cwd=BACKEND_DIR, **popen_kwargs)
    shutting_down = False

    def shutdown(_signum: int | None = None, _frame: object = None) -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        print("\n[start] Stopping GameLoreHub server...")
        _terminate_process(proc)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        _kill_process(proc)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        return proc.wait()
    finally:
        shutdown()


if __name__ == "__main__":
    sys.exit(main())
