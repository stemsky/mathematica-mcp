#!/usr/bin/env python3
"""Start/stop/restart/status helper for the local Mathematica HTTP service."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TASK_NAME = "MathematicaMCP-HTTP"
STILL_ACTIVE = 259


def task_state(task_name: str) -> str | None:
    cp = subprocess.run(
        ["schtasks", "/Query", "/TN", task_name, "/FO", "LIST"],
        capture_output=True,
        timeout=15,
    )
    if cp.returncode != 0:
        return None
    out = cp.stdout.decode("utf-8", errors="replace")
    if not out.strip():
        out = cp.stdout.decode("mbcs", errors="replace")
    for line in out.splitlines():
        parts = re.split(r"[:：]", line, maxsplit=1)
        if len(parts) == 2 and parts[0].strip().lower() in ("status", "状态"):
            return parts[1].strip()
    return "REGISTERED"


def pid_alive(pid: int | None) -> bool:
    """Side-effect-free liveness check (never call os.kill(pid, 0) on Windows)."""
    if not pid or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok and code.value == STILL_ACTIVE)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_state(runtime_dir: Path) -> dict:
    p = runtime_dir / "service-state.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def check_health(port: int, timeout: float = 2.0) -> tuple[int | None, dict | None]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return resp.status, body
    except (OSError, urllib.error.URLError, ValueError):
        return None, None


def collect_status(args) -> dict:
    st = read_state(Path(args.runtime_dir).resolve())
    sup_pid = st.get("supervisor_pid")
    child_pid = st.get("child_pid")
    http_code, _ = check_health(args.port)
    t_state = task_state(args.task_name)
    return {
        "task_registered": t_state is not None,
        "task_status": t_state,
        "supervisor_pid": sup_pid if pid_alive(sup_pid) else None,
        "child_pid": child_pid if pid_alive(child_pid) else None,
        "http_healthy": http_code == 200,
        "url": f"http://{args.host}:{args.port}{args.path}",
        "bearer_auth": bool(st.get("bearer_auth")),
        "supervisor_reported_state": st.get("state"),
        "restarts": st.get("restarts", 0),
    }


def cmd_start(args) -> int:
    runtime_dir = Path(args.runtime_dir).resolve()
    runtime_dir.mkdir(parents=True, exist_ok=True)
    stop_flag = runtime_dir / "stop.flag"
    if stop_flag.exists():
        stop_flag.unlink()

    cur = collect_status(args)
    if cur["supervisor_pid"] is None:
        if task_state(args.task_name) is not None:
            subprocess.run(["schtasks", "/Run", "/TN", args.task_name], check=True, capture_output=True, timeout=30)
        else:
            repo = Path(args.repo).resolve()
            pyw = Path(sys.executable).with_name("pythonw.exe")
            launcher = str(pyw) if pyw.is_file() else sys.executable
            sup_script = Path(__file__).resolve().parent / "http_supervisor.py"
            flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
            subprocess.Popen(
                [
                    launcher,
                    str(sup_script),
                    "--runtime-dir",
                    str(runtime_dir),
                    "--host",
                    args.host,
                    "--port",
                    str(args.port),
                    "--path",
                    args.path,
                ],
                cwd=str(repo),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )

    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        cur = collect_status(args)
        if cur["http_healthy"] and cur["child_pid"] is not None:
            print(json.dumps(cur, ensure_ascii=False, indent=2))
            return 0
        time.sleep(0.5)
    print(json.dumps(cur, ensure_ascii=False, indent=2))
    print("Timed out waiting for HTTP health check", file=sys.stderr)
    return 1


def cmd_stop(args) -> int:
    runtime_dir = Path(args.runtime_dir).resolve()
    st = read_state(runtime_dir)
    sup_pid = st.get("supervisor_pid")
    if not pid_alive(sup_pid):
        out = collect_status(args)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    stop_flag = runtime_dir / "stop.flag"
    stop_flag.write_text("stop requested", encoding="utf-8")
    deadline = time.monotonic() + 40
    try:
        while time.monotonic() < deadline:
            if not pid_alive(sup_pid) and not check_health(args.port)[1]:
                out = collect_status(args)
                out["state"] = "stopped_gracefully"
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0
            time.sleep(0.5)
        print("Graceful stop timed out after 40s; force stopping fallback", file=sys.stderr)
        if task_state(args.task_name) is not None:
            subprocess.run(["schtasks", "/End", "/TN", args.task_name], capture_output=True, timeout=20)
        if pid_alive(sup_pid):
            if os.name == "nt":
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        ["taskkill", "/PID", str(sup_pid), "/T", "/F"],
                        capture_output=True,
                        timeout=10,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
            if pid_alive(sup_pid):
                with contextlib.suppress(OSError):
                    os.kill(sup_pid, signal.SIGTERM)
        time.sleep(3)
        out = collect_status(args)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if not out["http_healthy"] else 1
    finally:
        if stop_flag.exists():
            with contextlib.suppress(OSError):
                stop_flag.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage the local Mathematica HTTP service")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("start", "stop", "restart", "status"):
        p = sub.add_parser(name)
        p.add_argument("--runtime-dir", required=True)
        p.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
        p.add_argument("--task-name", default=TASK_NAME)
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8765)
        p.add_argument("--path", default="/mcp")
    args = parser.parse_args()
    if args.cmd == "start":
        return cmd_start(args)
    if args.cmd == "stop":
        return cmd_stop(args)
    if args.cmd == "restart":
        rc = cmd_stop(args)
        if rc != 0:
            return rc
        time.sleep(1)
        return cmd_start(args)
    print(json.dumps(collect_status(args), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
