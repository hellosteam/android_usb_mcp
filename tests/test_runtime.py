import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp import Client, StdioServerParameters

import adb
import gestures
import mirror
import runtime
import screen
import server


def test_readme_matches_public_tools_and_client_configs():
    readme = (runtime.ROOT / "README.md").read_text(encoding="utf-8")
    tools = asyncio.run(server.mcp.list_tools())
    table = readme.split("## Tools 工具\n", 1)[1].split("\n## ", 1)[0]
    documented = re.findall(
        r"^\| `(\w+)` \| [^|\n]+ \| [^|\n]+ \|$", table, re.MULTILINE
    )
    assert len(documented) == len(tools)
    assert set(documented) == {t.name for t in tools}
    assert "## English\n" in readme and "## 简体中文\n" in readme
    assert f"{len(tools)} MCP tools" in readme
    assert f"{len(tools)} 个 MCP 工具" in readme
    assert "](docs/usage.md)" in readme
    config = json.loads(
        (runtime.ROOT / "mcp-config.example.json").read_text(encoding="utf-8")
    )
    [json_block] = re.findall(r"```json\n(.*?)\n```", readme, re.DOTALL)
    [toml_block] = re.findall(r"```toml\n(.*?)\n```", readme, re.DOTALL)
    assert json.loads(json_block) == config
    client = config["mcpServers"]["android-usb"]
    assert tomllib.loads(toml_block)["mcp_servers"]["android-usb"] == {
        **client,
        "tool_timeout_sec": 90,
    }
    assert client["command"] == "C:/path/to/android_usb_mcp/.venv/Scripts/python.exe"
    assert client["args"] == ["C:/path/to/android_usb_mcp/server.py"]


def test_usage_guide_validates_all_examples():
    guide = (runtime.ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
    examples = re.findall(r"```json\n(.*?)\n```", guide, re.DOTALL)
    names = [
        "tap_element",
        "tap",
        "screenshot",
        "tap",
        "wait_for_screen",
        "perform_actions",
        "perform_actions",
        "perform_actions",
    ]
    for name, raw in zip(names, examples, strict=True):
        args = server.mcp._tool_manager.get_tool(name).fn_metadata.validate_arguments(
            json.loads(raw)
        )
        if name == "perform_actions":
            gestures.compile_steps(
                args["steps"], screen.Size(width=1080, height=2160), args["image_size"]
            )
        elif name == "tap":
            size = screen.Size(width=1080, height=2400 if args["x"] == 324 else 2160)
            size.point(args["x"], args["y"], args["image_size"])


@pytest.mark.skipif(
    os.name != "nt", reason="the bundled distribution targets Windows x64"
)
def test_offline_check_in_clean_unicode_folder_without_adb_or_scrcpy_on_path(tmp_path):
    base = tmp_path / "安卓 USB 测试"
    base.mkdir()
    for pattern in ("*.py", "vendor/*.zip", "helper/*.dex"):
        for src in runtime.ROOT.glob(pattern):
            dst = base / src.relative_to(runtime.ROOT)
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(src, dst)
    assert not (base / ".runtime").exists()
    result = subprocess.run(
        [sys.executable, base / "check.py", "--offline"],
        cwd=tmp_path,
        check=False,
        env={**os.environ, "PATH": "", "PYTHONUTF8": "1", "PYTHONPATH": ""},
        capture_output=True,
        timeout=30,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr
    assert (
        "离线检查通过" in result.stdout and f"scrcpy {runtime.VERSION}" in result.stdout
    )
    assert (base / ".runtime" / runtime.DIST / "adb.exe").exists()


def test_bundled_distribution_works_without_path_or_download(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(
        runtime.urllib.request, "urlopen", Mock(side_effect=AssertionError)
    )
    dest = tmp_path / "测试 folder"
    tools = runtime.unpack(runtime.ARCHIVE, dest)
    for path in (
        tools.adb,
        tools.scrcpy,
        tools.server,
        dest / "AdbWinApi.dll",
        dest / "SDL3.dll",
    ):
        assert path.exists() and path.parent == dest
    if os.name == "nt":
        for path, flag, name in (
            (tools.adb, "version", b"Android Debug Bridge"),
            (tools.scrcpy, "--version", f"scrcpy {runtime.VERSION}".encode()),
        ):
            result = subprocess.run(
                [path, flag], check=True, cwd=dest, capture_output=True, timeout=10
            )
            assert name in result.stdout
    tools.server.write_bytes(b"incomplete")
    runtime.unpack(runtime.ARCHIVE, dest)
    assert tools.server.read_bytes().startswith(b"PK")
    for name in ("AndroidBridge", "ControlSession"):
        dex = (runtime.ROOT / "helper" / f"{name}.dex").read_bytes()
        assert dex.startswith(b"dex\n") and name.encode() in dex


def test_bad_archive_fails_closed(tmp_path):
    archive = tmp_path / "invalid.zip"
    archive.write_bytes(b"unverified data")
    with pytest.raises(RuntimeError, match="SHA-256"):
        runtime.unpack(archive, tmp_path / "output")
    assert not (tmp_path / "output").exists()


@pytest.fixture()
def process(monkeypatch, tmp_path):
    tools = runtime.Runtime(
        tmp_path / "adb", tmp_path / "scrcpy", tmp_path / "scrcpy-server"
    )
    monkeypatch.setattr(mirror, "runtime", lambda: tools)
    monkeypatch.setattr(mirror, "_running", {})
    monkeypatch.setattr(mirror, "_window", Mock(return_value=True))
    monkeypatch.setenv("ADB", "unrelated")
    monkeypatch.setenv("SCRCPY_SERVER_PATH", "unrelated")
    proc = Mock(pid=123)
    proc.poll.return_value = None
    launcher = Mock(return_value=proc)
    monkeypatch.setattr(mirror.subprocess, "Popen", launcher)
    monkeypatch.setattr(mirror.time, "monotonic", Mock(side_effect=range(0, 100, 2)))
    return proc, launcher, tools


def test_mirror_lifecycle_and_ownership(process):
    proc, launcher, tools = process
    d = adb.Device("phone", "device", "test", 1)
    result = mirror.start(d, False, 1000)
    assert result["pid"] == 123 and not result["already_running"]
    args, kwargs = launcher.call_args
    assert args[0][0] == str(tools.scrcpy)
    for arg in (
        "--no-audio",
        "--no-clipboard-autosync",
        "--no-control",
        "--serial=phone",
    ):
        assert arg in args[0]
    assert kwargs["env"]["ADB"] == str(tools.adb)
    if os.name == "nt":
        assert kwargs["env"]["SCRCPY_SERVER_PATH"] == str(tools.server)
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert mirror.start(d, True, 1300)["already_running"]
    assert launcher.call_count == 1
    assert not mirror.stop("unrelated")["stopped"]
    assert len(mirror.status()) == 1
    assert mirror.stop(None)["stopped"]
    assert not mirror.status()
    proc.wait.assert_called_once()


def test_mirror_early_exit_is_failure(process):
    proc, _, _ = process
    proc.poll.return_value = 1
    with pytest.raises(adb.AndroidError, match="启动失败"):
        mirror.start(adb.Device("phone", "device", "test", 1), True, 1200)
    assert mirror.status() == []


def test_stdio_works_from_an_unrelated_directory(tmp_path: Path):
    params = StdioServerParameters(
        command=sys.executable, args=[str(runtime.ROOT / "server.py")], cwd=tmp_path
    )

    async def exercise():
        async with Client(params, mode="legacy", read_timeout_seconds=20) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {
                "list_devices",
                "device_info",
                "screenshot",
                "capture_sequence",
                "read_ui",
                "wait_for_element",
                "wait_for_screen",
                "scroll_to_element",
                "tap_element",
                "tap",
                "swipe",
                "press_key",
                "input_text",
                "list_apps",
                "launch_app",
                "system_panel",
                "open_url",
                "start_session",
                "session_status",
                "stop_session",
                "perform_actions",
                "stop_actions",
                "start_mirror",
                "mirror_status",
                "stop_mirror",
            }
            assert tools["screenshot"].annotations.read_only_hint
            assert not tools["input_text"].annotations.read_only_hint
            assert all(t.output_schema for t in tools.values())
            assert tools["tap"].input_schema["required"] == ["x", "y"]
            status = await client.call_tool("mirror_status", {})
            assert not status.is_error and status.structured_content == {"mirrors": []}
            invalid = await client.call_tool("press_key", {"key": "NOT_A_KEY"})
            assert invalid.is_error

    asyncio.run(exercise())
