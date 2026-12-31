"""Offline unit tests for Windows HTTP service supervisor/control scripts."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts" / "windows"


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ctl = _load_module("http_service_ctl", "http_service_ctl.py")
sup = _load_module("http_supervisor", "http_supervisor.py")


def test_pid_alive_is_non_destructive_and_accurate():
    my_pid = os.getpid()
    assert ctl.pid_alive(my_pid) is True
    # Reaching this line proves pid_alive did not kill the calling process on Windows.
    assert my_pid > 0
    assert ctl.pid_alive(999999999) is False
    assert ctl.pid_alive(None) is False
    assert ctl.pid_alive(0) is False


def test_read_token_and_child_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "internal.example.com")
    monkeypatch.delenv("MATHEMATICA_HTTP_TOKEN", raising=False)
    assert sup.read_token(tmp_path) is None

    tok_file = tmp_path / "http-token.txt"
    tok_file.write_text("  file-secret  \n", encoding="utf-8-sig")
    token = sup.read_token(tmp_path)
    assert token == "file-secret"
    env = sup.build_child_env(token)
    assert env["MATHEMATICA_HTTP_TOKEN"] == "file-secret"
    assert env["SYSTEMDRIVE"]
    assert env["PYTHONUTF8"] == "1"
    assert env["MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT"] == "86400"
    assert "internal.example.com" in env["NO_PROXY"]
    assert "127.0.0.1" in env["NO_PROXY"] and "localhost" in env["NO_PROXY"]

    monkeypatch.setenv("MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT", "3600")
    assert sup.build_child_env(None)["MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT"] == "3600"

    no_tok_env = sup.build_child_env(None)
    assert "MATHEMATICA_HTTP_TOKEN" not in no_tok_env


def test_status_report_fields(tmp_path):
    args = SimpleNamespace(
        runtime_dir=str(tmp_path), task_name="NoSuchTask-DefinitelyAbsent", port=59999, host="127.0.0.1", path="/mcp"
    )
    status = ctl.collect_status(args)
    assert status["http_healthy"] is False
    assert status["child_pid"] is None
    assert status["supervisor_pid"] is None


def test_stop_child_falls_back_to_tree_kill_when_signal_fails(monkeypatch):
    import logging
    import subprocess

    events = []

    class FakeProc:
        pid = 424242
        returncode = None

        def poll(self):
            return self.returncode

        def send_signal(self, sig):
            events.append(("signal", sig))
            raise OSError(6, "invalid handle")

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            if self.returncode is None:
                raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
            return self.returncode

        def kill(self):
            events.append(("kill", self.pid))
            self.returncode = -9

    monkeypatch.setattr(sup.os, "name", "nt")
    monkeypatch.setattr(sup.signal, "CTRL_BREAK_EVENT", 1, raising=False)

    def fake_tree_kill(pid, logger):
        events.append(("tree_kill", pid))
        proc.returncode = 1

    monkeypatch.setattr(sup, "_kill_process_tree", fake_tree_kill)
    proc = FakeProc()
    rc = sup.stop_child(proc, logging.getLogger("test"))
    assert rc == 1
    assert events == [("signal", 1), ("wait", 1), ("tree_kill", 424242), ("wait", 10)]
