import asyncio
import base64
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp import Client, StdioServerParameters

import adb
import sessions
from runtime import ROOT, Runtime

PHONE = adb.Device("alpha", "device", "FakePhone", 42)


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(sessions, "_pool", {})
    monkeypatch.setattr(
        adb, "devices", Mock(side_effect=AssertionError("no phone I/O"))
    )
    monkeypatch.setattr(adb, "adb", Mock(side_effect=AssertionError("no phone I/O")))
    sessions.cancelled.clear()
    yield
    sessions.close_all()
    sessions.cancelled.clear()


@pytest.fixture
def process(monkeypatch):
    """Replace only the ADB executable. Exercise real blocking OS pipes and lifecycle."""
    real_popen = subprocess.Popen
    tools = Runtime(Path("test-fake-adb"), Path("test-fake-scrcpy"))
    monkeypatch.setattr(sessions, "runtime", lambda: tools)
    children = []

    def configure(prog):
        def spawn(args, **kwargs):
            assert args[:5] == ["test-fake-adb", "-t", "42", "shell", "-T"]
            assert "app_process / ControlSession" in args[5]
            assert kwargs["stderr"] == subprocess.DEVNULL
            child = real_popen([sys.executable, "-u", "-c", prog], **kwargs)
            children.append(child)
            return child

        monkeypatch.setattr(sessions.subprocess, "Popen", spawn)
        return children

    yield configure
    for child in children:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=2)


PREAMBLE = """
import base64, sys
assert base64.b64decode(sys.stdin.buffer.readline()).startswith(b'dex\\n')
print('ignorable startup notice')
"""


def test_real_pipe_handshake_error_recovery_and_close(process):
    children = process(
        PREAMBLE
        + """
print('ARM READY')
for line in sys.stdin.buffer:
    if line.strip() == b'close':
        break
    if line.startswith(b'input'):
        print('ARM APP_CHANGED')
    else:
        print('ARM OK ' + base64.b64encode(line.strip()).decode())
"""
    )
    assert not sessions.start(PHONE)["already_running"]
    channel = sessions._pool[PHONE.serial].channel
    assert channel.request("preview", "320") == b"preview 320"
    with pytest.raises(adb.AndroidError, match="前台应用"):
        channel.request("input", "app", "300", "100", "key", "ENTER")
    assert channel.request("ui") == b"ui"
    with pytest.raises(adb.AndroidError, match="过长"):
        channel.request("x" * 65537)
    with pytest.raises(adb.AndroidError, match="不合法"):
        channel.request("ui\nclose")
    with sessions.borrow(PHONE) as borrowed:
        assert borrowed is channel
    assert sessions.status()["serials"] == ["alpha"]
    assert sessions.stop(None)["stopped"]
    assert len(children) == 1 and children[0].returncode == 0
    assert not channel.alive
    assert children[0].stdin.closed and children[0].stdout.closed


@pytest.mark.parametrize(
    "response", ["ARM OK ???\\n", "ARM OK truncated", "", "bad\\n"]
)
def test_channel_drops_corrupt_or_lost_transport(process, response):
    process(
        PREAMBLE
        + f"""
print('ARM READY')
sys.stdin.buffer.readline()
sys.stdout.write({response!r})
"""
    )
    channel = sessions.Channel(PHONE)
    with pytest.raises(adb.Disconnected):
        channel.request("ui", timeout=2)
    assert not channel.alive and channel.closed


def test_startup_failure_does_not_leak_process(process):
    children = process(
        PREAMBLE
        + """
print('ARM UNAVAILABLE')
sys.stdin.buffer.readline()
"""
    )
    with pytest.raises(adb.AndroidError, match="无法启动"):
        sessions.start(PHONE)
    assert sessions.status() == {"serials": [], "sessions": []}
    assert children[0].poll() is not None and children[0].stdin.closed


def test_dropped_input_ack_recovers_on_another_pipe_but_sends_nothing_twice(
    process, monkeypatch, tmp_path
):
    capture = tmp_path / "sent"
    children = process(
        PREAMBLE
        + f"""
from pathlib import Path
log=Path({str(capture)!r})
print('ARM READY')
for line in sys.stdin.buffer:
    if line.strip()==b'close':
        break
    with log.open('ab') as file:
        file.write(line)
    if line.startswith(b'input'):
        # Lost the USB ACK after the command reached the device.
        sys.exit(23)
    if line.strip()==b'ping':
        print('ARM OK UE9ORw==')
    else:
        print('ARM OK b2s=')
"""
    )
    monkeypatch.setattr(adb, "devices", lambda: [PHONE])
    sessions.start(PHONE)
    with (
        pytest.raises(sessions.UncertainInput, match="不要重放"),
        sessions.attached(PHONE, write=True) as ch,
    ):
        ch.request("input", "-", "0", "0", "key", "ENTER")
    assert children[0].poll() == 23
    assert sessions.status()["sessions"][0]["state"] == "reconnecting"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not sessions.status()["serials"]:
        time.sleep(0.03)
    assert len(children) == 2 and sessions.status()["serials"] == [PHONE.serial]
    with (
        pytest.raises(adb.AndroidError, match="核对当前界面"),
        sessions.attached(PHONE, write=True),
    ):
        pytest.fail("stale input accepted")
    assert capture.read_bytes().splitlines() == [b"input - 0 0 key ENTER"]
    with sessions.attached(PHONE, observe=True) as ch:
        assert ch.request("ui") == b"ok"
    sessions.stop(None)
    assert capture.read_bytes().splitlines() == [b"input - 0 0 key ENTER", b"ui"]
    assert all(
        c.poll() is not None and c.stdin.closed and c.stdout.closed for c in children
    )


def test_stop_during_hung_heartbeat_prevents_reopening(process, monkeypatch, tmp_path):
    flag = tmp_path / "ping"
    children = process(
        PREAMBLE
        + f"""
from pathlib import Path
print('ARM READY')
assert sys.stdin.buffer.readline().strip()==b'ping'
Path({str(flag)!r}).touch()
assert sys.stdin.buffer.readline().strip()==b'close'
"""
    )
    devices = Mock(return_value=[PHONE])
    monkeypatch.setattr(adb, "devices", devices)
    sessions.start(PHONE)
    s = sessions._pool[PHONE.serial]
    with s._io:
        s.last_response -= 20
        s._wake.set()
    deadline = time.monotonic() + 3
    while not flag.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert flag.exists()
    assert sessions.stop(None)["stopped"]
    assert not s._thread.is_alive()
    assert len(children) == 1 and children[0].returncode == 0
    devices.assert_not_called()


def test_heartbeat_timeout_discards_hung_pipe(process, monkeypatch):
    children = process(
        PREAMBLE
        + """
print('ARM READY')
assert sys.stdin.buffer.readline().strip()==b'ping'
assert sys.stdin.buffer.readline().strip()==b'close'
"""
    )
    monkeypatch.setattr(sessions, "HEARTBEAT_TIMEOUT", 0.2)
    monkeypatch.setattr(sessions.Session, "run", lambda self: None)
    sessions.start(PHONE)
    session = sessions._pool[PHONE.serial]
    session.last_response -= 20
    session._tick()
    assert session.details()["state"] == "reconnecting"
    assert session.details()["requires_observation"]
    assert children[0].returncode == 0


@pytest.mark.parametrize("cancel", [True, False])
def test_interrupted_or_timed_out_pipe_signals_close(process, cancel):
    children = process(
        PREAMBLE
        + """
print('ARM READY')
assert sys.stdin.buffer.readline().strip() == b'watch'
assert sys.stdin.buffer.readline().strip() == b'close'
"""
    )
    channel = sessions.Channel(PHONE)
    timer = threading.Timer(0.15, sessions.cancelled.set)
    if cancel:
        timer.start()
    try:
        with pytest.raises(adb.AndroidError, match="已请求停止" if cancel else "超时"):
            channel.request("watch", timeout=2 if cancel else 0.1)
    finally:
        timer.cancel()
    assert not channel.alive and children[0].returncode == 0


def test_pool_transport_changes_idle_and_serial_ambiguity(monkeypatch):
    one = Mock(alive=True, device=PHONE)
    two = Mock(alive=True, device=adb.Device("beta", "device", "Phone", 91))
    monkeypatch.setattr(sessions, "Channel", Mock(side_effect=[one, two]))
    sessions.start(PHONE)
    sessions.start(two.device)
    with pytest.raises(adb.AndroidError, match="多个会话"):
        sessions.stop(None)
    with pytest.raises(adb.AndroidError, match="多个控制会话"):
        sessions.select(None)
    new = adb.Device("alpha", "device", "FakePhone", 43)
    monkeypatch.setattr(adb, "devices", lambda: [new, two.device])
    assert sessions.select("alpha") == new
    one.close.assert_called_once()
    two.alive = False
    status = sessions.status()
    assert not status["serials"]
    assert len(status["sessions"]) == 2
    assert all(row["state"] == "reconnecting" for row in status["sessions"])
    two.close.assert_called_once()


def test_bundled_channel_payload_and_remote_cleanup():
    script, payload = adb.prepare_bridge("ControlSession")
    assert (
        base64.b64decode(payload)
        == (ROOT / "helper" / "ControlSession.dex").read_bytes()
    )
    remote = script.split("CLASSPATH=")[1].split()[0]
    assert remote.startswith("/data/local/tmp/android-usb-")
    assert (
        "umask 077" in script
        and f"rm -f {remote}" in script
        and f"chmod 400 {remote}" in script
    )


FAKE_SERVER = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import adb, actions, sessions, server
device = adb.Device("fake","device","Offline",77)
adb.devices = lambda: [device]
def forbidden(*args,**kwargs):
    raise AssertionError("unexpected phone I/O")
adb.adb = forbidden
actions.info = lambda phone: {
    "package":"app.demo", "screen_size":{"width":1000,"height":2000}, "locked":False,
}
class DeviceSession:
    def __init__(self, device):
        self.device = device
        self.alive = True
    def request(self, *args, **kwargs):
        assert args[0] == "input"
        with Path('inputs').open('a') as f:
            f.write(args[4] + '\\n')
        return b''
    def close(self):
        self.alive = False
sessions.Channel = DeviceSession
server.mcp.run(transport="stdio")
"""


def test_stdio_stop_interrupts_running_tool_and_resets(tmp_path):
    params = StdioServerParameters(
        command=sys.executable, args=["-c", FAKE_SERVER, str(ROOT)], cwd=tmp_path
    )
    marker = tmp_path / "inputs"

    async def exercise():
        tap = {"type": "tap", "x": 25, "y": 100}
        async with Client(params, mode="legacy", read_timeout_seconds=15) as client:
            assert not (await client.call_tool("stop_actions", {})).structured_content[
                "requested"
            ]
            call = asyncio.create_task(
                client.call_tool(
                    "perform_actions",
                    {
                        "steps": [tap, {"type": "pause", "duration_ms": 4500}, tap],
                        "return_screenshot": False,
                    },
                )
            )
            async with asyncio.timeout(5):
                while not marker.exists():
                    await asyncio.sleep(0.02)
            busy = await client.call_tool("start_session", {})
            assert busy.is_error
            stop = await client.call_tool("stop_actions", {})
            assert stop.structured_content == {
                "operation": "perform_actions",
                "requested": True,
            }
            result = await asyncio.wait_for(call, 2)
            assert result.is_error
            assert result.structured_content["completed_steps"] == 1
            assert result.structured_content["failed_step"] == 2
            assert result.structured_content["stopped"] is True
            assert marker.read_text().splitlines() == ["touch"]
            fresh = await client.call_tool(
                "perform_actions",
                {"steps": [{"type": "key", "key": "BACK"}], "return_screenshot": False},
            )
            assert (
                not fresh.is_error and fresh.structured_content["completed_steps"] == 1
            )
            assert marker.read_text().splitlines() == ["touch", "key"]

    asyncio.run(exercise())
