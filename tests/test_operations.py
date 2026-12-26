import asyncio
import base64
import gzip
import io
import json
import shlex
import struct
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import actions
import adb
import server
import sessions

PHONE = adb.Device("alpha", "device", "Test", 10)
APP = "com.example.notes"
STATE = f"1080 2160 0 {APP}".encode()
FULL = {"width": 1080, "height": 2160}
TAP = {"type": "tap", "x": 10, "y": 90}
CROP = {"x": 100, "y": 560, "width": 800, "height": 400}


def call(name, **kwargs):
    return asyncio.run(server.mcp.call_tool(name, kwargs))


def frame(w=360, h=720):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "pink").save(buf, "JPEG")
    return b"SCREEN_SIZE:1080x2160\n" + buf.getvalue()


def tree(text, package=APP):
    return gzip.compress(
        (
            f'<hierarchy rotation="0"><node package="{package}" bounds="[0,0][1080,2160]">'
            f'<node class="com.test.TextView" text="{text}" focused="true" clickable="true" '
            'checkable="true" checked="false" bounds="[10,80][300,120]"/></node></hierarchy>'
        ).encode()
    )


@pytest.fixture(autouse=True)
def phone(monkeypatch):
    monkeypatch.setattr(adb, "devices", lambda: [PHONE])
    monkeypatch.setattr(
        adb, "adb", Mock(side_effect=AssertionError("unexpected device I/O"))
    )
    monkeypatch.setattr(
        actions,
        "info",
        Mock(
            return_value={
                "package": APP,
                "locked": False,
                "screen_size": FULL,
            }
        ),
    )
    monkeypatch.setattr(sessions, "_pool", {})
    channel = Mock(alive=True, device=PHONE, last_response=0.0, uncertain_input=False)
    monkeypatch.setattr(sessions, "Channel", Mock(return_value=channel))
    yield channel
    sessions.close_all()
    sessions.cancelled.clear()


def test_reuse_session_for_ui_text_screenshot_then_close_offline(phone, monkeypatch):
    assert not call("start_session").structured_content["already_running"]
    assert call("start_session").structured_content["already_running"]
    status = call("session_status").structured_content
    assert status["serials"] == ["alpha"]
    assert status["sessions"][0]["state"] == "connected"
    phone.request.side_effect = [tree("搜索"), STATE, b"", frame(), STATE, b""]
    ui = call(
        "read_ui",
        selector={
            "class_name": "TextView",
            "focused": True,
            "checked": False,
            "clickable": True,
        },
    )
    assert ui.structured_content["total"] == 1
    text = "查找 🔎 中\n文 $()"
    out = call("input_text", mode="replace", text=text)
    assert text not in out.model_dump_json()
    assert out.structured_content["characters"] == len(text)
    meta = call("screenshot", max_edge=720).structured_content
    assert meta["image_size"] == {"width": 360, "height": 720}
    call("input_text", mode="replace", text="")
    first, meta1, second, third, meta2, fourth = phone.request.call_args_list
    assert meta1.args == meta2.args == ("state",)
    assert first.args == ("ui",) and third.args == ("preview", "720")
    assert second.args[:-1] == ("input", APP, "1080", "2160", "replace")
    assert base64.b64decode(second.args[-1]).decode() == text
    assert fourth.args[-1] == "-"
    sessions.Channel.assert_called_once_with(PHONE)
    monkeypatch.setattr(adb, "devices", list)
    assert call("stop_session").structured_content == {
        "stopped": True,
        "serial": "alpha",
    }
    assert not call("stop_session").structured_content["stopped"]
    phone.close.assert_called_once()


def test_crop_and_reuse_full_metadata(phone):
    call("start_session")
    phone.request.return_value = frame(400, 200)
    result = call("screenshot", region=CROP, max_edge=400)
    phone.request.assert_called_once_with("preview", "400", "100", "560", "800", "400")
    image = result.structured_content["image_size"]
    assert image == {"width": 400, "height": 200, "full_size": FULL, "region": CROP}
    assert json.loads(result.content[0].text)["image_size"] == image
    phone.request.side_effect = [STATE, b"", f"2160 1080 0 {APP}".encode(), STATE, b""]
    r = call("tap", x=200, y=100, image_size=image).structured_content
    assert (r["x"], r["y"]) == (501, 761)
    touch = base64.b64decode(phone.request.call_args.args[-1])
    assert struct.unpack(">HHBBHH", touch[:10]) == (0, 0, 1, 0, 501, 761)
    with pytest.raises(ToolError, match="已变化"):
        call("tap", x=200, y=100, image_size=image)
    call("perform_actions", steps=[TAP], image_size=image, return_screenshot=False)
    touch = base64.b64decode(phone.request.call_args.args[-1])
    assert struct.unpack(">HHBBHH", touch[:10]) == (0, 0, 1, 0, 121, 741)


def test_png_crop_and_invalid_crop_without_session(monkeypatch):
    buf = io.BytesIO()
    Image.new("RGB", (1080, 2160), "green").save(buf, "PNG")
    monkeypatch.setattr(adb, "adb", Mock(return_value=buf.getvalue()))
    r = call("screenshot", region=CROP, max_edge=200, format="png")
    assert r.structured_content["image_size"] == {
        "width": 200,
        "height": 100,
        "full_size": FULL,
        "region": CROP,
    }
    with pytest.raises(ToolError, match="超出"):
        call("screenshot", region={**CROP, "x": 1000}, format="png")
    monkeypatch.setattr(
        adb.Device, "bridge", Mock(return_value=b"FOCUSED_TEXT:INVALID_REGION\n")
    )
    with pytest.raises(ToolError, match="超出"):
        call("screenshot", region={**CROP, "x": 1000})
    sessions.Channel.assert_not_called()


@pytest.mark.parametrize("condition,matched", [("changed", True), ("stable", False)])
def test_wait_until_screen_changes_or_times_out(phone, condition, matched):
    phone.request.return_value = f"WAIT {int(matched)} 820 6 7\n".encode() + frame(
        320, 160
    )
    out = call(
        "wait_for_screen",
        condition=condition,
        threshold_percent=5,
        timeout_ms=820,
        quiet_ms=200,
        region=CROP,
        max_edge=320,
    )
    phone.request.assert_called_once_with(
        "watch",
        condition,
        "5",
        "200",
        "820",
        "320",
        "100",
        "560",
        "800",
        "400",
        timeout=10.82,
    )
    meta = out.structured_content
    assert meta["matched"] is matched and meta["changed_percent"] == 7
    assert meta["samples"] == 6 and meta["elapsed_ms"] == 820
    assert meta["image_size"]["region"] == CROP
    assert out.content[1].type == "image" and not out.is_error
    phone.close.assert_called_once()


def test_watch_invalid_or_truncated(phone):
    with pytest.raises(ToolError, match="quiet_ms"):
        call("wait_for_screen", timeout_ms=400)
    phone.request.assert_not_called()
    phone.request.return_value = b"WAIT missing\n"
    with pytest.raises(ToolError, match="不完整"):
        call("wait_for_screen")
    phone.close.assert_called_once()


def test_combined_observation_returns_frame_when_ui_is_unavailable(phone):
    call("start_session")
    phone.request.side_effect = [
        frame(),
        tree("设置"),
        frame(),
        adb.AndroidError("无控件"),
    ]
    first = call("screenshot", include_ui=True)
    assert first.structured_content["ui"]["nodes"][0]["text"] == "设置"
    assert first.structured_content["ui"]["package"] == APP
    second = call("screenshot", include_ui=True)
    assert second.structured_content["ui_error"] == "无控件"
    assert second.content[1].type == "image" and not second.is_error


def packet(elapsed, data):
    return struct.pack(">II", elapsed, len(data)) + data


def test_sequence_uses_phone_clock_and_returns_ordered_image_blocks(phone):
    data = [frame(320, 160) for _ in range(3)]
    times = [55, 296, 549]
    phone.request.return_value = b"".join(
        packet(t, d) for t, d in zip(times, data, strict=True)
    )
    result = call("capture_sequence", max_edge=320, region=CROP)
    phone.request.assert_called_once_with(
        "frames", "3", "250", "320", "100", "560", "800", "400", timeout=22
    )
    assert result.structured_content["timestamps_ms"] == times
    assert result.structured_content["image_size"]["region"] == CROP
    assert [base64.b64decode(c.data) for c in result.content[1:]] == [
        d.split(b"\n", 1)[-1] for d in data
    ]
    phone.close.assert_called_once()


def test_sequence_rejects_oversize_time_budget_mismatched_or_missing_frames(phone):
    with pytest.raises(ToolError, match="跨度"):
        call("capture_sequence", count=6, interval_ms=2000)
    sessions.Channel.assert_not_called()
    a = packet(10, frame())
    b = packet(100, frame(720, 360).replace(b"1080x2160", b"2160x1080"))
    for bad in (a, a + b, a + a[:-3], a + packet(9, frame()), a + a + b"extra"):
        phone.request.return_value = bad
        with pytest.raises(ToolError):
            call("capture_sequence", count=2, max_edge=720)


def test_perform_mixed_inputs_and_return_frame(phone):
    phone.request.side_effect = [b"", b"", b"", b"", frame()]
    steps = [
        {**TAP, "count": 2},
        {"type": "pause", "duration_ms": 1},
        {"type": "text", "text": "中文测试"},
        {"type": "key", "key": "ENTER"},
        {"type": "pinch", "x": 500, "y": 850, "start_radius": 50, "end_radius": 350},
    ]
    out = call("perform_actions", expected_package=APP, steps=steps, settle_ms=0)
    assert not out.is_error and out.content[1].type == "image"
    meta = out.structured_content
    assert meta == json.loads(out.content[0].text)
    assert meta["total_steps"] == meta["completed_steps"] == 5
    assert meta["screen_size"] == FULL and meta["image_size"]["width"] == 360
    calls = [c.args for c in phone.request.call_args_list]
    assert [c[4] for c in calls[:-1]] == ["touch", "insert", "key", "touch"]
    assert all(c[:4] == ("input", APP, "1080", "2160") for c in calls[:-1])
    assert base64.b64decode(calls[1][5]).decode() == "中文测试"
    assert calls[2][-1] == "ENTER" and calls[-1] == ("preview", "720")
    assert "中文测试" not in out.model_dump_json()
    phone.close.assert_called_once()


def test_nothing_sent_for_bad_step_or_foreground(phone):
    for options in (
        {"steps": [TAP, {**TAP, "x": 1080}]},
        {"steps": [TAP, {**TAP, "x": True}]},
        {"steps": [TAP, {"type": "unknown"}]},
        {"steps": [TAP], "expected_package": "wrong.app"},
        {"steps": [TAP], "image_size": {"width": 1080, "height": 1920}},
    ):
        with pytest.raises(ToolError):
            call("perform_actions", **options)
    for key, value in (("locked", True), ("package", None)):
        actions.info.return_value = {
            "package": APP,
            "locked": False,
            "screen_size": FULL,
            key: value,
        }
        with pytest.raises(ToolError):
            call("perform_actions", steps=[TAP])
    sessions.Channel.assert_not_called()
    phone.request.assert_not_called()


@pytest.mark.parametrize(
    "error,unknown",
    [
        (adb.AndroidError("前台应用已变化"), False),
        (adb.Disconnected("USB"), True),
        (adb.AdbTimeout("超时"), True),
    ],
)
def test_partial_failure_never_replays(phone, error, unknown):
    phone.request.side_effect = [b"", error]
    result = call("perform_actions", steps=[TAP, TAP, TAP])
    assert result.is_error
    meta = result.structured_content
    assert meta["completed_steps"] == 1 and meta["failed_step"] == 2
    assert meta["last_input_uncertain"] is unknown
    assert meta["error"] == str(error) and len(result.content) == 1
    assert phone.request.call_count == 2
    phone.close.assert_called_once()


def test_separate_image_error_never_replays_completed_actions(phone):
    phone.request.side_effect = [b"", b"", adb.Disconnected("USB")]
    result = call("perform_actions", steps=[TAP, TAP], settle_ms=0)
    meta = result.structured_content
    assert not result.is_error and not meta["error"] and meta["completed_steps"] == 2
    assert meta["screenshot_error"] == "USB" and len(result.content) == 1
    assert phone.request.call_count == 3


def test_step_waits_for_visible_element_and_uses_fresh_native_coordinates(
    phone, monkeypatch
):
    monkeypatch.setattr(sessions, "pause", Mock())
    phone.request.side_effect = [
        tree("加载中"),
        tree("查找"),
        b"",
        tree("查找"),
        tree("已展开"),
        b"",
    ]
    result = call(
        "perform_actions",
        steps=[
            {"type": "tap_element", "selector": {"text": "查找"}},
            {"type": "wait_for_element", "selector": {"text": "查找"}, "gone": True},
            {"type": "text", "text": "测试"},
        ],
        image_size={"width": 180, "height": 360},
        return_screenshot=False,
    )
    assert not result.is_error and result.structured_content["completed_steps"] == 3
    requests = [c.args for c in phone.request.call_args_list]
    assert [a[0] for a in requests] == ["ui", "ui", "input", "ui", "ui", "input"]
    payload = base64.b64decode(requests[2][-1])
    assert struct.unpack(">HH", payload[6:10]) == (155, 100)
    assert requests[-1][4] == "insert"


@pytest.mark.parametrize(
    "response, message",
    [
        (tree("进入", "other.app"), "前台应用"),
        (tree("还在加载"), "超时"),
    ],
)
def test_conditional_step_missing_or_app_changed_sends_nothing(
    phone, response, message
):
    phone.request.return_value = response
    result = call(
        "perform_actions",
        steps=[
            {"type": "tap_element", "selector": {"text": "进入"}, "timeout_ms": 300},
            TAP,
        ],
    )
    assert result.is_error
    assert message in result.structured_content["error"]
    assert result.structured_content["failed_step"] == 1
    assert not result.structured_content["last_input_uncertain"]
    assert all(c.args == ("ui",) for c in phone.request.call_args_list)


def test_batch_rejects_invalid_later_selector_before_first_step(phone):
    with pytest.raises(ToolError, match="selector"):
        call("perform_actions", steps=[TAP, {"type": "tap_element", "selector": {}}])
    sessions.Channel.assert_not_called()


@pytest.mark.parametrize(
    "texts,reason",
    [
        (["一", "二", "三"], "matched"),
        (["一", "一"], "repeated"),
        (["一", "二", "四"], "limit"),
    ],
)
def test_scroll_to_element_stops_without_tap(phone, monkeypatch, texts, reason):
    monkeypatch.setattr(sessions, "pause", Mock())
    pages = iter(texts)
    phone.request.side_effect = lambda *a, **kw: (
        tree(next(pages)) if a[0] == "ui" else b""
    )
    result = call(
        "scroll_to_element", selector={"text": "三"}, max_swipes=2, region=CROP
    )
    meta = result.structured_content
    assert meta["swipes"] == len(texts) - 1 and meta["reason"] == reason
    assert meta["matched"] == (reason == "matched")
    assert phone.request.call_count == len(texts) * 2 - 1
    payload = base64.b64decode(phone.request.call_args_list[1].args[-1])
    assert struct.unpack(">HH", payload[6:10]) == (500, 860)
    assert struct.unpack(">HH", payload[-4:]) == (500, 660)


def test_scroll_foreground_change_aborts(phone, monkeypatch):
    monkeypatch.setattr(sessions, "pause", Mock())
    phone.request.side_effect = [tree("一"), b"", tree("二", "other.app")]
    with pytest.raises(ToolError, match="前台"):
        call("scroll_to_element", selector={"text": "二"})
    assert phone.request.call_count == 3


def test_system_controls_and_safe_url_quoting(monkeypatch):
    response = Mock(side_effect=[b""] * 5 + [b"Status: ok\n", b"Error: failed\n"])
    monkeypatch.setattr(adb, "adb", response)
    for target in ("notifications", "quick_settings", "collapse", "recents"):
        call("system_panel", panel=target)
    call("press_key", key="MOVE_END")
    assert [c.args[-1] for c in response.call_args_list] == [
        "cmd statusbar expand-notifications",
        "cmd statusbar expand-settings",
        "cmd statusbar collapse",
        "input keyevent KEYCODE_APP_SWITCH",
        "input keyevent KEYCODE_MOVE_END",
    ]
    for invalid in (
        "file:///secret",
        "javascript:alert(1)",
        "https://x:bad/",
        "https://u:p@x/",
        "intent://abc",
        "https://example.org\nhello",
        "https://[abc",
        "https:///abc",
    ):
        with pytest.raises(ToolError):
            call("open_url", url=invalid)
    url = "https://example.org/path?q=1&x=';$(id)"
    assert call("open_url", url=url).structured_content["started"]
    assert shlex.split(response.call_args.args[-1])[-2:] == ["-d", url]
    with pytest.raises(ToolError, match="打开未获确认"):
        call("open_url", url=url)
    assert response.call_count == 7
