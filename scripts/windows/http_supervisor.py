#!/usr/bin/env python3
"""Supervisor for the Mathematica MCP Streamable HTTP server on Windows.

Keeps one HTTP server child alive, restarts it with bounded backoff after
unexpected exits, keeps bounded rotated logs, and stops cleanly via a
stop.flag file (or SIGINT/SIGBREAK) by forwarding Ctrl+Break to the child.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import signal
import subprocess
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Event

STOP_EVENT = Event()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def write_state(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_token(runtime_dir: Path) -> str | None:
    token_file = runtime_dir / "http-token.txt"
    if token_file.is_file():
        text = token_file.read_text(encoding="utf-8-sig").strip()
        if text:
            return text
    return (os.environ.get("MATHEMATICA_HTTP_TOKEN") or "").strip() or None


def build_child_env(token: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env["SYSTEMDRIVE"] = env.get("SYSTEMDRIVE") or "C:"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("MATHEMATICA_PROFILE", "lean")
    # Default to lazy kernel boot so an idle auto-started service holds no kernel license.
    env["MATHEMATICA_PREWARM"] = env.get("MATHEMATICA_PREWARM", "0")
    # Keep stateful HTTP sessions alive across long pauses (24h default instead of SDK 30m)
    # so remote clients like Gemini do not hit 404 after brief idle gaps.
    env.setdefault("MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT", "86400")

    existing_np = env.get("NO_PROXY") or env.get("no_proxy") or ""
    parts = [p.strip() for p in existing_np.split(",") if p.strip()]
    for lp in ("127.0.0.1", "localhost"):
        if lp not in parts:
            parts.append(lp)
    env["NO_PROXY"] = ",".join(parts)
    env["no_proxy"] = env["NO_PROXY"]

    kernel = Path(r"C:\Program Files\Wolfram Research\Wolfram\15.0\WolframKernel.exe")
    wscript = Path(r"C:\Program Files\Wolfram Research\Wolfram\15.0\wolframscript.exe")
    if kernel.is_file():
        env["MATHEMATICA_KERNEL_PATH"] = str(kernel)
    if wscript.is_file():
        env["MATHEMATICA_WOLFRAMSCRIPT_PATH"] = str(wscript)

    extra_dirs = [
        p
        for p in (
            r"C:\Program Files\Wolfram Research\WolframScript",
            r"C:\Program Files\Wolfram Research\Wolfram\15.0",
        )
        if os.path.isdir(p)
    ]
    env["PATH"] = os.pathsep.join(extra_dirs + [env.get("PATH", "")])

    if token:
        env["MATHEMATICA_HTTP_TOKEN"] = token
    else:
        env.pop("MATHEMATICA_HTTP_TOKEN", None)
    return env


def rotate_logs(logs_dir: Path) -> None:
    for name in ("server.stdout.log", "server.stderr.log"):
        current = logs_dir / name
        p1 = logs_dir / f"{name}.1"
        p2 = logs_dir / f"{name}.2"
        if p1.exists():
            if p2.exists():
                p2.unlink()
            os.replace(p1, p2)
        if current.exists():
            os.replace(current, p1)


def _kill_process_tree(pid: int, logger: logging.Logger) -> None:
    if os.name == "nt":
        try:
            cp = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if cp.returncode == 0:
                return
            logger.warning("taskkill /T /F for pid=%s exited rc=%s", pid, cp.returncode)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("taskkill failed for pid=%s: %s", pid, exc)


def stop_child(proc: subprocess.Popen, logger: logging.Logger) -> int | None:
    if proc.poll() is not None:
        return proc.returncode
    signaled = False
    try:
        if os.name == "nt":
            # Child was created with CREATE_NEW_PROCESS_GROUP so Ctrl+Break targets
            # only this child group, never the supervisor itself.
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGTERM)
        signaled = True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Failed to signal child %s gracefully: %s", proc.pid, exc)
    wait_timeout = 10 if signaled else 1
    try:
        return proc.wait(timeout=wait_timeout)
    except subprocess.TimeoutExpired:
        if signaled:
            logger.warning("Child %s did not exit in %ss; force killing tree", proc.pid, wait_timeout)
        else:
            logger.info("Falling back to process-tree kill for child %s", proc.pid)
        _kill_process_tree(proc.pid, logger)
        if proc.poll() is None:
            with __import__("contextlib").suppress(OSError):
                proc.kill()
        return proc.wait(timeout=10)


def sleep_interruptible(seconds: float, stop_flag: Path) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if STOP_EVENT.is_set() or stop_flag.exists():
            return True
        time.sleep(min(0.5, max(0.05, deadline - time.monotonic())))
    return STOP_EVENT.is_set() or stop_flag.exists()


def main() -> int:
    parser = argparse.ArgumentParser(description="Supervise the Mathematica MCP HTTP server")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--runtime-dir", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--path", default="/mcp")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    runtime_dir = Path(args.runtime_dir).resolve()
    logs_dir = runtime_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    state_path = runtime_dir / "service-state.json"
    stop_flag = runtime_dir / "stop.flag"
    pid_file = runtime_dir / "supervisor.pid"

    handler = RotatingFileHandler(logs_dir / "supervisor.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("mathematica-http-supervisor")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            signal.signal(sig, lambda _s, _f: STOP_EVENT.set())

    pid_file.write_text(str(os.getpid()), encoding="ascii")
    logger.info("Supervisor started pid=%s host=%s port=%s", os.getpid(), args.host, args.port)

    restarts = 0
    backoff = 3.0
    rc = 0
    try:
        while not STOP_EVENT.is_set() and not stop_flag.exists():
            token = read_token(runtime_dir)
            rotate_logs(logs_dir)
            venv_python = repo / ".venv" / "Scripts" / ("python.exe" if os.name == "nt" else "bin/python")
            cmd = [
                str(venv_python),
                "-m",
                "mathematica_mcp",
                "serve-http",
                "--host",
                args.host,
                "--port",
                str(args.port),
                "--path",
                args.path,
            ]
            creationflags = (
                (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
            )
            with open(logs_dir / "server.stdout.log", "wb") as fo, open(logs_dir / "server.stderr.log", "wb") as fe:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(repo),
                    env=build_child_env(token),
                    stdin=subprocess.DEVNULL,
                    stdout=fo,
                    stderr=fe,
                    creationflags=creationflags,
                )
                started = time.monotonic()
                logger.info("Started HTTP server child pid=%s", proc.pid)
                write_state(
                    state_path,
                    {
                        "state": "running",
                        "supervisor_pid": os.getpid(),
                        "child_pid": proc.pid,
                        "restarts": restarts,
                        "url": f"http://{args.host}:{args.port}{args.path}",
                        "bearer_auth": bool(token),
                        "started_at": now_iso(),
                    },
                )

                graceful_stop = False
                while proc.poll() is None:
                    if STOP_EVENT.is_set() or stop_flag.exists():
                        graceful_stop = True
                        logger.info("Stop requested; stopping child %s gracefully", proc.pid)
                        rc = stop_child(proc, logger)
                        break
                    time.sleep(0.5)
                if not graceful_stop:
                    rc = proc.returncode

            run_s = time.monotonic() - started
            write_state(
                state_path,
                {
                    "state": "stopping" if graceful_stop else "child-exited",
                    "supervisor_pid": os.getpid(),
                    "child_pid": None,
                    "last_exit_code": rc,
                    "restarts": restarts,
                    "updated_at": now_iso(),
                },
            )

            if graceful_stop or STOP_EVENT.is_set() or stop_flag.exists():
                break

            restarts += 1
            backoff = 3.0 if run_s > 60 else min(max(backoff, 3.0) * 2, 60.0)
            logger.warning("HTTP child exited rc=%s after %.1fs; restarting in %.0fs", rc, run_s, backoff)
            if sleep_interruptible(backoff, stop_flag):
                break

        logger.info("Supervisor exiting cleanly")
        write_state(
            state_path,
            {
                "state": "stopped",
                "supervisor_pid": None,
                "child_pid": None,
                "restarts": restarts,
                "last_exit_code": rc,
                "stopped_at": now_iso(),
            },
        )
        return 0
    finally:
        for cleanup in (stop_flag,):
            try:
                if cleanup.exists():
                    cleanup.unlink()
            except OSError:
                pass
        try:
            if pid_file.exists() and pid_file.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_file.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
