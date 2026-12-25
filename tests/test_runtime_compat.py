"""Platform-independent regressions for Windows discovery and stdio shutdown."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mathematica_mcp import cli, session, wolfram_process


def test_windows_unified_kernel(monkeypatch, tmp_path):
    exe = tmp_path / "Wolfram Research" / "Wolfram" / "15.0" / "WolframKernel.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    monkeypatch.setattr(session.platform, "system", lambda: "Windows")
    assert session.find_wolfram_kernel() == str(exe)


def test_explicit_wolframscript_precedes_path(monkeypatch):
    from mathematica_mcp import lazy_wolfram_tools

    explicit = str(Path("中文 路径") / "wolframscript.exe")
    monkeypatch.setenv("MATHEMATICA_WOLFRAMSCRIPT_PATH", explicit)
    monkeypatch.setattr(lazy_wolfram_tools.shutil, "which", lambda cmd: cmd)
    lazy_wolfram_tools._clear_wolframscript_cache()
    try:
        assert lazy_wolfram_tools._find_wolframscript() == explicit
        assert cli.find_wolframscript() == Path(explicit)
    finally:
        lazy_wolfram_tools._clear_wolframscript_cache()


def test_toml_roundtrip_windows_path(tmp_path, monkeypatch):
    tomllib = pytest.importorskip("tomllib")
    launcher = r"C:\Users\example\uv.exe"
    repo = r"D:\中文 目录\mathematica-mcp"
    monkeypatch.setattr(cli, "resolve_launcher", lambda command: launcher)
    monkeypatch.setattr(cli, "get_package_dir", lambda: repo)
    cfg = tmp_path / "mock.toml"
    cfg.write_text('[mcp_servers.math]\ncommand = "stale"\n', encoding="utf-8")
    assert cli.update_toml_config(cfg, "math", use_uvx=False, profile=None)
    parsed = tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp_servers"]["math"]
    assert parsed["command"] == launcher
    assert parsed["args"][1] == repo


async def test_lifespan_interrupts_children_before_executor_shutdown(monkeypatch):
    from mathematica_mcp import server

    kernel, child, kill, disconnect = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(wolfram_process, "stopping", threading.Event())
    monkeypatch.setattr(wolfram_process, "_running", {child})
    monkeypatch.setattr(wolfram_process, "_kill_tree", kill)
    monkeypatch.setattr(server, "close_connection", disconnect)
    monkeypatch.setattr(server, "close_kernel_session", kernel)
    async with server._server_lifespan(server.mcp):
        assert not wolfram_process.stopping.is_set()
    kernel.assert_called_once()
    disconnect.assert_called_once()
    kill.assert_called_once_with(child)
    assert session.get_kernel_session() is None
    with pytest.raises(RuntimeError, match="shutting down"):
        wolfram_process.run("not-a-command", "1+1", timeout=1)


def test_wolfram_source_uses_wl_not_json_unicode_escapes():
    assert wolfram_process.ascii_wl('Get["D:/中文/a.wl"]') == r'Get["D:/\:4e2d\:6587/a.wl"]'
    assert wolfram_process.ascii_wl("x + 1") == "x + 1"


def test_cold_process_has_no_access_to_mcp_stdio(monkeypatch):
    proc = MagicMock(returncode=0)
    proc.communicate.return_value = (json.dumps("中文", ensure_ascii=False).encode(), b"")
    spawn = MagicMock(return_value=proc)
    monkeypatch.setattr(wolfram_process.subprocess, "Popen", spawn)
    result = wolfram_process.run("wolframscript", "test", timeout=1)
    assert json.loads(result.stdout) == "中文"
    assert spawn.call_args.kwargs["stdin"] == wolfram_process.subprocess.DEVNULL
    assert spawn.call_args.kwargs["stdout"] == wolfram_process.subprocess.PIPE
    assert proc not in wolfram_process._running


def test_unresponsive_kernel_times_out_without_replay(monkeypatch):
    from concurrent.futures import TimeoutError as FutureTimeout

    kernel = MagicMock(stopped=False)
    future = kernel.evaluate_future.return_value
    future.result.side_effect = FutureTimeout
    monkeypatch.setattr(session, "get_kernel_session", lambda: kernel)
    monkeypatch.setattr(session, "_kernel_session", kernel)
    cold = MagicMock()
    monkeypatch.setattr(wolfram_process, "run", cold)
    result = session.evaluate_wl("Pause[60]", timeout=3)
    assert result.timed_out and not result.success
    future.result.assert_called_once_with(timeout=5)
    kernel.terminate.assert_called_once()
    cold.assert_not_called()
