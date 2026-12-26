import asyncio
import base64
import gzip
import io
import json
import shlex
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import adb
import screen
import server

PHONE = adb.Device("TEST", "device", "Phone", 9)
XML = """noise before <?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="1"><node package="com.android.settings" bounds="[0,0][1440,3200]">
<node text="搜索设置" content-desc="查找" resource-id="pkg:id/search" bounds="[20,80][400,180]" class="android.widget.EditText" clickable="true" />
<node text="重复" bounds="[0,250][200,350]" />
<node text="重复" bounds="[0,350][200,450]" />
<node text="关闭" enabled="false" bounds="[0,450][200,550]" />
<node password="true" text="PRIVATE" content-desc="PRIVATE" bounds="[0,600][500,720]"/>
<node text="零宽" bounds="[300,0][300,130]" />
<node text="不可见" visible-to-user="false" bounds="[0,0][12,12]" />
</node></hierarchy>UI hierarchy dumped to: /dev/tty""".encode()


def call(name, **params):
    return asyncio.run(server.mcp.call_tool(name, params))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Exercise the actual MCP schema, device selector and command builder offline."""
    monkeypatch.setattr(adb, "devices", lambda: [PHONE])
    calls = []

    def respond(*args, **kwargs):
        assert args[:2] == ("-t", "9")
        command = args[2:]
        calls.append((command, kwargs))
        if command == ("exec-out", screen._DUMP):
            return gzip.compress(XML)
        if command[0] == "shell" and "AndroidBridge preview" in command[-1]:
            buf = io.BytesIO()
            Image.new("RGB", (720, 1600), color="white").save(buf, "JPEG")
            return base64.encodebytes(b"SCREEN_SIZE:1440x3200\n" + buf.getvalue())
        if command == ("exec-out", "screencap", "-p"):
            buf = io.BytesIO()
            Image.new("RGB", (1440, 3200), color="white").save(buf, "PNG")
            return buf.getvalue()
        if command[0] == "exec-out":
            return (
                b"17\n37\n init=1440x3200 cur=1440x3200\n"
                b"mCurrentFocus=Window{123 u0 com.android.settings/.Settings}\nshowing=false\nEND_INFO\n"
            )
        assert command[:2] == ("shell", "-T")
        if "app_process" in command[-1]:
            return b"FOCUSED_TEXT:OK\r\n"
        if command[-1].startswith("pm list"):
            return b"package:app.One\r\r\npackage:app.two\r\npackage:org.test\r\n"
        if command[-1].startswith("cmd package resolve-activity"):
            return b"priority=0\r\norg.test/.MainActivity\r\n"
        if command[-1].startswith("am start"):
            return b"Starting: Intent ...\r\nStatus: ok\r\nActivity: org.test\r\nComplete\r\n"
        if command[-1].startswith("input "):
            return b""
        raise AssertionError(f"Unexpected command {command}")

    monkeypatch.setattr(adb, "adb", respond)
    return calls


def test_info_and_tool_metadata(offline, monkeypatch):
    result = call("list_devices")
    assert result.structured_content["devices"][0]["serial"] == "TEST"
    assert result.structured_content == json.loads(result.content[0].text)
    info = call("device_info").structured_content
    assert info["package"] == "com.android.settings"
    assert info["activity"] == ".Settings" and info["locked"] is False
    assert info["screen_size"] == {"width": 1440, "height": 3200}
    assert len(offline) == 1
    monkeypatch.setattr(adb, "devices", list)
    assert call("list_devices").structured_content["hint"] == adb.NO_USB
    with pytest.raises(ToolError, match="USB"):
        call("tap", x=20, y=20)


@pytest.mark.parametrize("fmt", ["jpeg", "png"])
def test_screenshot_is_mcp_image_and_coordinates_map(offline, fmt):
    result = call("screenshot", max_edge=1600, format=fmt)
    meta = result.structured_content
    assert meta == json.loads(result.content[0].text)
    assert meta["screen_size"] == {"width": 1440, "height": 3200}
    assert meta["image_size"] == {"width": 720, "height": 1600}
    image = result.content[1]
    assert image.type == "image" and image.mime_type == f"image/{fmt}"
    with Image.open(io.BytesIO(base64.b64decode(image.data))) as preview:
        assert preview.size == (720, 1600) and preview.format == fmt.upper()
    call("tap", x=719, y=1599, image_size=meta["image_size"])
    assert offline[-1][0][-1] == "input tap 1439 3199"
    call("swipe", x1=320, y1=1200, x2=320, y2=200, image_size=meta["image_size"])
    assert offline[-1][0][-1] == "input swipe 641 2401 641 401 350"
    call("tap", x=0, y=12, duration_ms=800)
    assert offline[-1][0][-1] == "input swipe 0 12 0 12 800"


def test_no_tap_outside_or_rotated(offline):
    with pytest.raises(ToolError, match="越界"):
        call("tap", x=1440, y=120)
    with pytest.raises(ToolError, match="旋转"):
        call("tap", x=1, y=2, image_size={"width": 1600, "height": 720})
    with pytest.raises(ToolError):
        call("tap", x=-10, y=0)
    with pytest.raises(ToolError):
        call("tap", x=True, y=5)
    assert all(cmd[0] == "exec-out" for cmd, _ in offline)


def test_tree_privacy_filtering_and_pagination():
    result = call("read_ui")
    assert all(t not in result.model_dump_json() for t in ["PRIVATE", "零宽", "不可见"])
    assert result.structured_content["rotation"] == 1
    result = call("read_ui", offset=1, limit=1).structured_content
    assert result["has_more"] and result["total"] == 5
    assert result["nodes"][0]["text"] == "重复"
    match = call(
        "read_ui", selector={"description": "查找", "text": "搜索", "contains": True}
    )
    assert match.structured_content["total"] == 1
    assert match.structured_content["nodes"][0]["center"] == [210, 130]
    assert call("read_ui", selector={"text": "搜索"}).structured_content["total"] == 0
    assert (
        call(
            "read_ui", selector={"resource_id": "search", "contains": True}
        ).structured_content["total"]
        == 0
    )


def test_element_click_ambiguity_disabled_and_not_found(offline):
    for selector in ({}, {"text": "重复"}, {"text": "关闭"}, {"text": "找不到"}):
        with pytest.raises(ToolError):
            call("tap_element", selector=selector)
    assert all(cmd[0] != "shell" for cmd, _ in offline)
    call("tap_element", selector={"resource_id": "pkg:id/search"})
    assert offline[-1][0][-1] == "input tap 210 130"
    call("tap_element", selector={"text": "重复"}, index=1, duration_ms=750)
    assert offline[-1][0][-1] == "input swipe 100 400 100 400 750"


def test_wait_for_conditions_and_timeout(monkeypatch):
    ui = screen.parse_ui(XML)
    empty = screen.UI("pkg", 0, [])
    reader = Mock(side_effect=[empty, ui, ui, empty, empty, adb.AdbTimeout("timeout")])
    monkeypatch.setattr(screen, "read_ui", reader)
    monkeypatch.setattr(screen.sessions, "pause", lambda _: None)
    for gone in (False, True):
        r = call("wait_for_element", selector={"text": "重复"}, gone=gone)
        assert r.structured_content["matched"]
    r = call("wait_for_element", selector={"text": "找不到"})
    assert not r.structured_content["matched"] and reader.call_count == 6


@pytest.mark.parametrize(
    "raw",
    [b"", b"<hierarchy>", b"<hierarchy><bad></hierarchy>", gzip.compress(XML)[:-8]],
)
def test_incomplete_data_rejected(raw, monkeypatch):
    monkeypatch.setattr(adb, "adb", lambda *a, **kw: raw)
    with pytest.raises(ToolError):
        call("tap_element", selector={"text": "搜索设置"})
    with pytest.raises(ToolError, match="截图"):
        call("screenshot")


def test_unicode_helper_and_clear_use_stdin(offline):
    for text in ("你好🙂\n$' | %s `", ""):
        result = call("input_text", text=text, mode="replace")
        args, kwargs = offline[-1]
        command = args[-1]
        remote = command.split("CLASSPATH=")[-1].split()[0]
        assert remote.startswith("/data/local/tmp/android-usb-")
        assert f"rm -f {remote}" in command and f"CLASSPATH={remote}" in command
        code, payload = kwargs["stdin"].split(b"\n", 1)
        assert base64.b64decode(code).startswith(b"dex\n")
        assert base64.b64decode(payload).decode() == text
        if text:
            assert text not in command and text not in result.model_dump_json()
        assert result.structured_content["characters"] == len(text)


def test_no_shell_interpolation(offline):
    text = "hello & 'stop'; $(id)| *"
    call("input_text", text=text, mode="keys")
    assert shlex.split(offline[-1][0][-1]) == ["input", "text", text.replace(" ", "%s")]
    with pytest.raises(ToolError):
        call("input_text", text="中文", mode="keys")
    with pytest.raises(ToolError):
        call("launch_app", package="org.test; echo")
    with pytest.raises(ToolError):
        call("press_key", key="BACK; echo")
    assert len(offline) == 1


def test_package_list_launch_and_key(offline):
    result = call("list_apps", keyword="APP.", limit=1)
    assert result.structured_content["packages"] == ["app.One"]
    assert result.structured_content["has_more"]
    assert offline[-1][0][-1] == "pm list packages -3"
    assert call("launch_app", package="org.test").structured_content["started"]
    assert offline[-1][0][-1].endswith("LAUNCHER -n org.test/.MainActivity")
    call("press_key", key="HOME")
    assert offline[-1][0][-1] == "input keyevent KEYCODE_HOME"


def test_read_retry_uses_small_preview_and_tap_never_retries(monkeypatch):
    image = Mock(
        side_effect=[
            adb.Disconnected("gone"),
            (
                screen.Size(width=1440, height=3200),
                screen.Size(width=144, height=320),
                b"jpeg",
            ),
        ]
    )
    monkeypatch.setattr(screen, "screenshot", image)
    result = call("screenshot")
    assert result.structured_content["image_size"]["height"] == 320
    assert [c.args[1] for c in image.call_args_list] == [1440, 320]
    run = Mock(side_effect=[b"cur=1440x3200", adb.Disconnected("gone")])
    monkeypatch.setattr(adb, "adb", run)
    with pytest.raises(ToolError, match="gone"):
        call("tap", x=32, y=64)
    assert run.call_count == 2


def test_incomplete_jpeg_and_unknown_helper_results_are_rejected(monkeypatch):
    monkeypatch.setattr(
        adb.Device, "bridge", lambda *a, **kw: b"SCREEN_SIZE:1080x1920\n\xff\xd8bad"
    )
    with pytest.raises(ToolError, match="截图数据不完整"):
        call("screenshot")
    with pytest.raises(ToolError, match="输入结果未知"):
        call("input_text", text="Test")


def test_unsupported_ui_automation_falls_back_to_adb_png(monkeypatch):
    monkeypatch.setattr(
        adb.Device, "bridge", lambda *a, **kw: b"FOCUSED_TEXT:UNAVAILABLE\n"
    )
    result = call("screenshot", max_edge=640)
    assert result.structured_content["image_size"] == {"height": 640, "width": 288}
    assert result.content[1].mime_type == "image/jpeg"


def test_overlapping_calls_rejected(offline):
    with server._operation, pytest.raises(ToolError, match="按顺序"):
        call("press_key", key="ENTER")
    assert not offline
