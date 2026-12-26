import io
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import adb

USB = """device {
  serial: "AB12"
  state: DEVICE
  model: "Android_Phone"
  connection_type: USB
  transport_id: 17
}
"""


def test_only_usb_transports_and_exact_selection(monkeypatch):
    wifi = USB.replace("USB", "SOCKET").replace("AB12", "wireless")
    emulator = wifi.replace("wireless", "emulator-5554")
    unknown = USB.replace("USB", "UNKNOWN")
    monkeypatch.setattr(adb, "_snapshot", lambda: wifi + USB + emulator + unknown)
    assert adb.devices() == [adb.Device("AB12", "device", "Android_Phone", 17)]
    assert adb.select(None).serial == "AB12"
    for serial in ("wireless", "emulator-5554", "AB", "usb:1-2", "AB12;id"):
        with pytest.raises(adb.AndroidError, match="不存在"):
            adb.select(serial)
    monkeypatch.setattr(adb, "_snapshot", lambda: USB + USB.replace("AB12", "CD34"))
    with pytest.raises(adb.AndroidError, match="serial"):
        adb.select(None)
    assert adb.select("CD34").model == "Android_Phone"
    monkeypatch.setattr(adb, "_snapshot", lambda: USB + USB)
    with pytest.raises(adb.AndroidError, match="唯一"):
        adb.select("AB12")


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("OFFLINE", "离线"),
        ("UNAUTHORIZED", "允许"),
        ("NOPERMISSION", "权限"),
    ],
)
def test_device_not_ready(state, message, monkeypatch):
    raw = USB.replace("DEVICE", state).replace('  serial: "AB12"\n', "")
    monkeypatch.setattr(adb, "_snapshot", lambda: raw)
    assert adb.devices()[0].serial == ""
    with pytest.raises(adb.AndroidError, match=message):
        adb.select(None)


def test_adb_snapshot_framing_and_local_start(monkeypatch):
    raw = USB.encode()
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=None)
    connection.makefile.return_value = io.BytesIO(
        b"OKAY" + f"{len(raw):04x}".encode() + raw
    )
    connect = Mock(side_effect=[ConnectionRefusedError(), connection])
    start = Mock()
    monkeypatch.setattr(adb.socket, "create_connection", connect)
    monkeypatch.setattr(adb, "adb", start)
    assert adb.select(None).transport_id == 17
    start.assert_called_once_with("start-server")
    connect.assert_called_with(("127.0.0.1", 5037), timeout=3)
    connection.sendall.assert_called_once_with(b"001dhost:track-devices-proto-text")


def test_uses_transport_and_untrusted_environment_is_ignored(monkeypatch):
    for key in (
        "ANDROID_SERIAL",
        "ADB_SERVER_SOCKET",
        "ANDROID_ADB_SERVER_ADDRESS",
        "ANDROID_ADB_SERVER_PORT",
    ):
        monkeypatch.setenv(key, "other")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"ok\r\n", b""))
    monkeypatch.setattr(adb.subprocess, "run", run)
    monkeypatch.setattr(adb, "runtime", lambda: SimpleNamespace(adb="local-adb"))
    assert adb.parse_devices(USB)[0].shell("input", "text", "a&b") == "ok"
    args, kwargs = run.call_args
    assert args[0] == ["local-adb", "-t", "17", "shell", "-T", "input text 'a&b'"]
    assert not kwargs.get("shell")
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert "other" not in kwargs["env"].values()


@pytest.mark.parametrize(
    ("code", "error", "hint"),
    [
        (1, b"device unauthorized", "允许"),
        (1, b"device offline", "离线"),
        (1, b"SecurityException: INJECT_EVENTS", "安全设置"),
        (1, b"not found", "USB"),
        (4294967295, b"", "USB"),
        (1, b"inner failure", "执行失败"),
    ],
)
def test_adb_failures_do_not_expose_private_text(monkeypatch, code, error, hint):
    monkeypatch.setattr(adb, "runtime", lambda: SimpleNamespace(adb="local-adb"))
    run = Mock(return_value=subprocess.CompletedProcess([], code, b"secret", error))
    monkeypatch.setattr(adb.subprocess, "run", run)
    with pytest.raises(adb.AndroidError, match=hint) as ex:
        adb.adb("shell", "secret")
    assert "secret" not in str(ex.value)
    assert run.call_count == 1


def test_timeout_without_automatic_repeat(monkeypatch):
    monkeypatch.setattr(adb, "runtime", lambda: SimpleNamespace(adb="local-adb"))
    run = Mock(side_effect=subprocess.TimeoutExpired("secret", 1))
    monkeypatch.setattr(adb.subprocess, "run", run)
    with pytest.raises(adb.AndroidError, match="超时") as ex:
        adb.adb("shell", "secret", timeout=1)
    assert run.call_count == 1 and "secret" not in str(ex.value)


def test_retry_read_only_on_same_serial(monkeypatch):
    old = adb.Device("phone", "device", "test", 2)
    other = adb.Device("other", "device", "test", 3)
    current = adb.Device("phone", "device", "test", 7)
    monkeypatch.setattr(adb, "devices", Mock(side_effect=[[other], [other, current]]))
    monkeypatch.setattr(adb.time, "sleep", lambda _: None)
    read = Mock(side_effect=adb.Disconnected("gone"))
    retry = Mock(return_value="connected")
    assert adb.observe(old, read, retry=retry) == "connected"
    read.assert_called_once_with(old)
    retry.assert_called_once_with(current)


def test_retry_does_not_repeat_on_failure_or_timeout(monkeypatch):
    phone = adb.Device("phone", "device", "test", 2)
    monkeypatch.setattr(adb, "devices", lambda: [phone])
    monkeypatch.setattr(adb.time, "sleep", lambda _: None)
    for error, count in ((adb.Disconnected("gone"), 2), (adb.AdbTimeout("timeout"), 1)):
        read = Mock(side_effect=error)
        with pytest.raises(adb.AndroidError):
            adb.observe(phone, read)
        assert read.call_count == count
