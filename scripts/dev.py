#!/usr/bin/env python3
"""Run FastAPI (with reload) and Vite dev server together with clean shutdown."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIR = ROOT_DIR / "frontend"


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


def main() -> int:
    env = os.environ.copy()
    env.setdefault("GAMELORE_ENV", "development")

    popen_kwargs: dict[str, object] = {"env": env}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    backend_cmd = ["uv", "run", "python", "-m", "app", "--reload"]
    frontend_cmd = ["pnpm", "dev"]

    print("[dev] Starting FastAPI backend (reload) and Vite frontend...")
    backend_proc = subprocess.Popen(backend_cmd, cwd=BACKEND_DIR, **popen_kwargs)
    frontend_proc = subprocess.Popen(frontend_cmd, cwd=FRONTEND_DIR, **popen_kwargs)
    processes = [backend_proc, frontend_proc]

    shutting_down = False

    def shutdown_all(_signum: int | None = None, _frame: object = None) -> None:
        nonlocal shutting_down
        if shutting_down:
            return
        shutting_down = True
        print("\n[dev] Stopping dev servers...")
        for proc in processes:
            _terminate_process(proc)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and any(proc.poll() is None for proc in processes):
            time.sleep(0.1)
        for proc in processes:
            _kill_process(proc)

    signal.signal(signal.SIGINT, shutdown_all)
    signal.signal(signal.SIGTERM, shutdown_all)

    try:
        while True:
            for name, proc in (("backend", backend_proc), ("frontend", frontend_proc)):
                code = proc.poll()
                if code is not None:
                    if not shutting_down:
                        print(f"[dev] {name} exited with code {code}, shutting down.")
                        shutdown_all()
                    return code
            time.sleep(0.2)
    finally:
        shutdown_all()


if __name__ == "__main__":
    sys.exit(main())
