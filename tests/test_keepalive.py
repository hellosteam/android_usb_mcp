"""No phone I/O. Simulate a USB disconnect, including replacement and stale input."""

import asyncio
import base64
import gzip
import io
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import adb
import check
import server
import sessions

ORIGINAL = adb.Device("original", "device", "Test", 7)
RETURNED = adb.Device("original", "device", "Test", 13)
OTHER = adb.Device("other", "device", "Test", 17)
STATE = b"1080 2160 0 org.example"
TAP = {"type": "tap", "x": 100, "y": 150}
UI = gzip.compress(
    b'<hierarchy rotation="0"><node package="org.example" text="Done" bounds="[10,10][30,30]"/></hierarchy>'
)


def call(name, **kwargs):
    return asyncio.run(server.mcp.call_tool(name, kwargs))


def image(fmt="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", (160, 320), "red").save(buf, fmt)
    return b"SCREEN_SIZE:1080x2160\n" + buf.getvalue()


class TestPipe:
    __test__ = False

    def __init__(self, device):
        self.device = device
        self.alive = True
        self.uncertain_input = False
        self.last_response = time.monotonic()
        self.commands = []
        self.interrupt = None
        self.pong = b"PONG"
        self.closed = threading.Event()

    def close(self):
        self.alive = False
        self.closed.set()

    def request(self, *args, timeout=12):
        assert self.alive
        self.commands.append(args)
        if self.interrupt == args[0]:
            self.close()
            raise adb.Disconnected("USB")
        self.last_response = time.monotonic()
        if args[0] == "ping":
            assert timeout <= 5
            return self.pong
        if args[0] == "state":
            return STATE
        if args[0] == "input":
            return b""
        if args[0] == "preview":
            return image()
        if args[0] == "png":
            return image("PNG")
        if args[0] == "ui":
            return UI
        raise AssertionError(args[0])


@pytest.fixture
def usb(monkeypatch):
    phones = [ORIGINAL]
    pipes = []

    def pipe(d):
        created = TestPipe(d)
        pipes.append(created)
        return created

    monkeypatch.setattr(adb, "devices", lambda: phones.copy())
    monkeypatch.setattr(
        adb, "adb", Mock(side_effect=AssertionError("Unexpected ADB subprocess"))
    )
    monkeypatch.setattr(sessions, "_pool", {})
    monkeypatch.setattr(sessions, "Channel", pipe)
    sessions.cancelled.clear()
    yield phones, pipes
    sessions.close_all()
    sessions.cancelled.clear()
    assert not any(p.alive for p in pipes)


@pytest.fixture
def manual(usb, monkeypatch):
    # Drive the actual maintenance state machine deterministically, without
    # sleeping for real heartbeat intervals. Other tests run the real worker.
    monkeypatch.setattr(sessions.Session, "run", lambda self: None)
    call("start_session")
    phones, pipes = usb
    return phones, pipes, sessions._pool[ORIGINAL.serial]


def details():
    return call("session_status").structured_content["sessions"][0]


def test_start_session_limits_and_explicit_stop(usb):
    phones, pipes = usb
    for invalid in (True, 0, 4, 61, 90):
        with pytest.raises(ToolError):
            call("start_session", heartbeat_seconds=invalid)
    assert pipes == []
    info = call("start_session", heartbeat_seconds=6).structured_content
    assert info["auto_reconnect"] and info["idle_timeout_seconds"] is None
    assert info["heartbeat_seconds"] == 6 and info["device_watchdog_seconds"] == 90
    update = call("start_session", heartbeat_seconds=10).structured_content
    assert update["already_running"] and len(pipes) == 1
    assert details()["heartbeat_seconds"] == 10
    session = sessions._pool[ORIGINAL.serial]
    phones.clear()
    assert call("stop_session").structured_content["stopped"]
    assert not session._thread.is_alive()
    assert not sessions.status()["sessions"]
    assert not call("stop_session").structured_content["stopped"]


def test_all_frequent_tools_share_one_process_and_no_secondary_shell(manual):
    _, pipes, _ = manual
    preview = call("screenshot", max_edge=320, include_ui=True).structured_content
    assert preview["ui"]["package"] == "org.example"
    call("tap", x=10, y=20, duration_ms=650, image_size=preview["image_size"])
    call("swipe", x1=100, y1=400, x2=100, y2=50)
    call("tap_element", selector={"text": "Done"})
    call("press_key", key="WAKEUP")
    call("input_text", text="中文输入", mode="replace")
    call("input_text", text="Hello 12!", mode="keys")
    call("perform_actions", steps=[TAP], return_screenshot=False)
    out = call("screenshot", max_edge=320, format="png")
    assert out.content[1].mime_type == "image/png"
    assert len(pipes) == 1
    commands = pipes[0].commands
    inputs = [c for c in commands if c[0] == "input"]
    assert [c[4] for c in inputs] == [
        "touch",
        "touch",
        "touch",
        "key",
        "replace",
        "keys",
        "touch",
    ]
    assert [c[1] for c in inputs] == ["org.example"] * 3 + ["-"] + ["org.example"] * 3
    assert inputs[3][-1] == "WAKEUP"
    assert base64.b64decode(inputs[4][-1]).decode() == "中文输入"
    assert base64.b64decode(inputs[5][-1]).decode() == "Hello 12!"
    long_press = base64.b64decode(inputs[0][-1])
    assert struct.unpack(">HHBBHH", long_press[-10:]) == (650, 1, 1, 0, 70, 138)
    assert commands[-1] == ("png", "320")
    adb.adb.assert_not_called()


def test_idle_ping_and_exponential_backoff_rejects_wrong_or_unavailable_phone(manual):
    phones, pipes, session = manual
    session._tick()
    assert not pipes[0].commands
    session.last_response -= 16
    session._tick()
    assert pipes[0].commands == [("ping",)]
    assert details()["heartbeat_count"] == 1
    pipes[0].pong = b"wrong"
    session.last_response -= 16
    session._tick()
    assert not pipes[0].alive
    assert details()["state"] == "reconnecting" and details()["last_error"]
    for candidates, delay in (
        ([], 1),
        ([OTHER], 2),
        ([adb.Device("original", "offline", "", 7)], 4),
        ([adb.Device("original", "unauthorized", "", 13)], 8),
        ([ORIGINAL, RETURNED], 15),
        ([OTHER], 15),
    ):
        phones[:] = candidates
        assert delay - 0.3 <= session._tick() <= delay
        session.next_retry = 0
        session._tick()
        assert len(pipes) == 1
    phones[:] = [OTHER, RETURNED]
    session.next_retry = 0
    session._tick()
    assert len(pipes) == 2 and pipes[-1].device == RETURNED
    assert details()["reconnect_count"] == 1
    assert details()["transport_id"] == 13
    assert details()["requires_observation"]
    assert not pipes[-1].commands
    with pytest.raises(ToolError, match="核对当前界面"):
        call("press_key", key="BACK")
    call("read_ui")
    assert not details()["requires_observation"]
    assert session.failures == 0
    call("press_key", key="BACK")
    assert pipes[-1].commands[-1][-1] == "BACK"


def test_unplug_never_retargets_and_changed_id_requires_a_fresh_view(manual):
    phones, pipes, _ = manual
    phones[:] = [OTHER]
    with pytest.raises(ToolError, match="指定的 USB"):
        call("tap", x=1, y=2)
    assert not pipes[0].commands and not pipes[0].alive
    phones[:] = [RETURNED]
    with pytest.raises(ToolError, match="重连"):
        call("input_text", text="no replay")
    assert call("screenshot", max_edge=320).content[1].type == "image"
    assert not details()["requires_observation"]
    assert pipes[1].device == RETURNED
    assert [c[0] for c in pipes[1].commands] == ["preview"]
    call("tap", x=1, y=2)
    assert len([c for c in pipes[1].commands if c[0] == "input"]) == 1
    adb.adb.assert_not_called()


def test_live_read_recovers_once_but_no_input_or_batch_is_replayed(manual):
    _, pipes, session = manual
    pipes[0].interrupt = "preview"
    assert call("screenshot", max_edge=720).content[1].type == "image"
    assert len(pipes) == 2
    assert pipes[1].commands == [("preview", "320")]
    pipes[1].interrupt = "input"
    out = call("perform_actions", steps=[TAP, TAP])
    assert out.is_error and out.structured_content["failed_step"] == 1
    assert out.structured_content["last_input_uncertain"]
    assert sum(c[0] == "input" for c in pipes[1].commands) == 1
    session.next_retry = 0
    session._tick()
    assert len(pipes) == 3 and not pipes[-1].commands
    for tool, params in (
        ("tap", {"x": 10, "y": 20}),
        ("tap_element", {"selector": {"text": "Done"}}),
        ("input_text", {"text": "不要重放"}),
        ("launch_app", {"package": "org.example"}),
        ("perform_actions", {"steps": [TAP]}),
    ):
        with pytest.raises(ToolError, match="核对当前界面"):
            call(tool, **params)
    assert not pipes[-1].commands
    adb.adb.assert_not_called()


def test_real_worker_recovers_without_a_foreground_tool_call(usb):
    phones, pipes = usb
    sessions.start(ORIGINAL)
    session = sessions._pool[ORIGINAL.serial]
    first = pipes[0]
    with session._io:
        first.interrupt = "ping"
        phones[:] = [RETURNED]
        session.last_response -= 16
        session._wake.set()
    assert first.closed.wait(timeout=3)
    limit = time.monotonic() + 4
    while time.monotonic() < limit and len(pipes) < 2:
        time.sleep(0.02)
    assert len(pipes) == 2 and pipes[1].device == RETURNED
    assert session.details()["reconnect_count"] == 1
    assert first.commands == [("ping",)] and not pipes[1].commands
    sessions.close_all()
    assert not session._thread.is_alive() and not pipes[1].alive


def test_heartbeat_cannot_consume_a_foreground_reply(manual):
    _, pipes, session = manual
    session.last_response -= 16
    with sessions.borrow(ORIGINAL, write=True) as channel:
        worker = threading.Thread(target=session._tick)
        worker.start()
        worker.join(1)
        assert not worker.is_alive() and not channel.commands
        assert channel.request("state") == STATE
    session._tick()
    assert pipes[0].commands == [("state",)]


def test_repeated_start_can_expedite_recovery_but_not_release_input_guard(manual):
    phones, pipes, session = manual
    phones[:] = [RETURNED]
    session.check_transport(RETURNED)
    session.next_retry = time.monotonic() + 15
    result = call("start_session").structured_content
    assert result["already_running"] and result["state"] == "connected"
    assert result["requires_observation"] and result["last_disconnect"]
    assert result["transport_id"] == 13 and len(pipes) == 2
    assert not pipes[1].commands
    call("screenshot", format="png", max_edge=320)
    assert not details()["requires_observation"]


def test_transport_id_changes_during_handshake_are_not_accepted(manual, monkeypatch):
    _, pipes, session = manual
    pipes[0].close()
    session._tick()
    session.next_retry = 0
    another_id = adb.Device("original", "device", "Test", 14)
    monkeypatch.setattr(adb, "devices", Mock(side_effect=[[RETURNED], [another_id]]))
    session._tick()
    assert len(pipes) == 2 and not pipes[-1].alive
    assert not pipes[-1].commands and details()["state"] == "reconnecting"
    assert details()["reconnect_count"] == 0


def test_read_failure_does_not_clear_recovery_guard(manual):
    _, pipes, session = manual
    session._failed("USB 断开")
    session.next_retry = 0
    session._tick()
    pipes[1].request = Mock(return_value=b"bad")
    with pytest.raises(ToolError, match="控件"):
        call("read_ui")
    with pytest.raises(ToolError, match="核对当前界面"):
        call("tap", x=5, y=10)
    assert pipes[1].request.call_count == 1


@pytest.mark.parametrize("beats,reconnects,code", [(2, 0, 0), (0, 0, 1), (2, 1, 1)])
def test_keepalive_diagnostic_only_checks_telemetry(
    monkeypatch, beats, reconnects, code
):
    # Use a virtual clock to test reporting and shutdown without any ADB access.
    sent = []
    clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 30]))
    monkeypatch.setattr(check, "time", clock)

    async def command(name, **kw):
        sent.append((name, kw))
        if name == "start_session":
            payload = {"heartbeat_seconds": 15}
        elif name == "session_status":
            payload = {
                "sessions": [
                    {
                        "serial": "original",
                        "state": "connected",
                        "heartbeat_count": beats,
                        "reconnect_count": reconnects,
                        "last_error": None,
                    }
                ]
            }
        else:
            assert name == "stop_session"
            payload = {}
        return SimpleNamespace(structured_content=payload)

    assert asyncio.run(check.check_keepalive(command, "original", 30)) == code
    assert sent == [
        ("start_session", {"serial": "original"}),
        ("session_status", {}),
        ("stop_session", {"serial": "original"}),
    ]
