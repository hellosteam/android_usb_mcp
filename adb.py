"""Local ADB transports. Never connect to a device via TCP or select by position."""

import base64
import binascii
import os
import re
import secrets
import shlex
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeVar

from runtime import ROOT, runtime

NO_USB = "未发现 USB 手机。请用数据线连接，开启 USB 调试并在手机上允许此电脑调试。"
DISCONNECTED = (
    "USB 连接中断。请检查数据线并重新调用 list_devices，确认当前界面后再操作。"
)
STATE_HINTS = {
    "unauthorized": "请解锁手机并允许此电脑进行 USB 调试。",
    "authorizing": "请在手机上确认 USB 调试授权。",
    "offline": "手机离线。请重新插拔数据线，换 USB 口，或切换到仅充电并保留 USB 调试。",
    "nopermission": "没有 USB 设备访问权限，请检查驱动或 udev 规则。",
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
T = TypeVar("T")


class AndroidError(RuntimeError):
    """An actionable error that is safe to send to an MCP client."""


class AdbTimeout(AndroidError):
    """The action may have been applied before the connection timed out."""


class Disconnected(AndroidError):
    """The selected USB transport was lost during an operation."""


def local_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "ANDROID_SERIAL",
        "ADB_SERVER_SOCKET",
        "ANDROID_ADB_SERVER_ADDRESS",
        "ANDROID_ADB_SERVER_PORT",
        "ADB_TRACE",
    ):
        env.pop(key, None)
    env["ADB_MDNS_AUTO_CONNECT"] = "0"
    if os.name == "nt":
        # The Windows backend shipped in this release can leave a disconnected
        # device offline. The alternative backend handles hotplug on WinUSB.
        env.setdefault("ADB_LIBUSB", "1")
    return env


def adb(*args: str, timeout: float = 12, stdin: bytes | None = None) -> bytes:
    """Execute a bounded command without a host shell or inherited MCP streams."""
    try:
        proc = subprocess.run(
            [str(runtime().adb), *args],
            check=False,
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True,
            env=local_env(),
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise AdbTimeout(
            "ADB 超时，操作结果未知，请重新读取界面，不要直接重试操作。"
        ) from None
    except OSError:
        raise AndroidError("无法启动 ADB，请检查项目运行文件和系统访问权限。") from None

    if proc.returncode:
        # Do not echo arguments, UI data or user input back in an error message.
        error = (proc.stderr + proc.stdout[:512]).lower()
        if b"unauthorized" in error:
            raise AndroidError(STATE_HINTS["unauthorized"])
        if b"offline" in error:
            raise AndroidError(STATE_HINTS["offline"])
        if b"inject_events" in error or b"securityexception" in error:
            raise AndroidError(
                "手机拒绝操作，请检查开发者选项中的 USB 调试（安全设置）权限。"
            )
        if b"permission denied" in error:
            raise AndroidError("手机拒绝了 ADB 请求，请检查 USB 调试权限。")
        if (
            proc.returncode in (-1, 4294967295)
            or (proc.returncode == 255 and not proc.stderr.strip())
            or not error.strip()
            or any(
                word in error
                for word in (b"not found", b"no devices", b"closed", b"disconnected")
            )
        ):
            raise Disconnected(DISCONNECTED)
        if b"activity" in error or b"unable to resolve" in error:
            raise AndroidError("无法启动应用，请确认包名正确且应用有可启动的主界面。")
        raise AndroidError(
            f"ADB 执行失败（退出码 {proc.returncode}），请检查设备状态和调试权限。"
        )
    return proc.stdout


def prepare_bridge(
    name: Literal["AndroidBridge", "ControlSession"], *args: str
) -> tuple[str, bytes]:
    helper = ROOT / "helper" / f"{name}.dex"
    remote = f"/data/local/tmp/android-usb-{secrets.token_hex(8)}.dex"
    # Install the trap before creating anything. A separate adb push could
    # leave a file behind if the cable is removed between push and shell.
    command = (
        f"umask 077; trap 'rm -f {remote}' EXIT HUP INT TERM; "
        f'IFS= read -r code && printf %s "$code" | base64 -d > {remote} && '
        f"chmod 400 {remote} && "
        f"CLASSPATH={remote} app_process / {name} {shlex.join(args)}"
    )
    return command, base64.b64encode(helper.read_bytes()) + b"\n"


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    model: str
    transport_id: int

    def run(self, *args: str, **kwargs) -> bytes:
        return adb("-t", str(self.transport_id), *args, **kwargs)

    def shell(self, *args: str, **kwargs) -> str:
        # adb shell itself concatenates argv with spaces. Quote for Android's sh.
        data = self.run("shell", "-T", shlex.join(args), **kwargs)
        return data.decode("utf-8", "replace").strip()

    def bridge(self, *args: str, stdin: bytes | None = None) -> bytes:
        """Run the bundled, one-shot DEX. User text travels on stdin only."""
        command, code = prepare_bridge("AndroidBridge", *args)
        payload = code + (stdin or b"")
        if args[0] != "preview":
            return self.run("shell", "-T", command, stdin=payload, timeout=15)
        # ADB's Windows shell client may translate LF to CRLF. Only send ASCII
        # here, and check the shell exit status to catch a partial transfer.
        encoded = self.run(
            "shell", "-T", command + " | base64", stdin=payload, timeout=15
        )
        try:
            return base64.b64decode(b"".join(encoded.split()), validate=True)
        except binascii.Error:
            raise Disconnected("截图传输不完整，请检查 USB 连接。") from None


def parse_devices(snapshot: str) -> list[Device]:
    """Read ADB's text protobuf snapshot. Windows often omits usb: in devices -l."""
    devices = []
    for body in re.findall(r"(?ms)^device \{\s*(.*?)^\}", snapshot):
        fields = dict(re.findall(r'(?m)^\s*(\w+): "?([^"\r\n]*)"?\s*$', body))
        if fields.get("connection_type") != "USB":
            continue
        transport = fields.get("transport_id", "")
        if not transport.isdecimal():
            raise AndroidError("ADB 未返回完整 USB 标识，请重连设备。")
        devices.append(
            Device(
                fields.get("serial", ""),
                fields.get("state", "unknown").lower(),
                fields.get("model", ""),
                int(transport),
            )
        )
    return devices


def _snapshot() -> str:
    # Read only the first frame of adb track-devices --proto-text. Unlike
    # 'devices -l', this distinguishes USB, emulators and wireless on Windows.
    query = b"host:track-devices-proto-text"
    with socket.create_connection(("127.0.0.1", 5037), timeout=3) as conn:
        conn.sendall(f"{len(query):04x}".encode() + query)
        with conn.makefile("rb") as stream:
            if stream.read(4) != b"OKAY":
                raise AndroidError(
                    "ADB 服务版本过旧，请关闭旧版 ADB 服务，使用项目内置版本。"
                )
            size = int(stream.read(4), 16)
            frame = stream.read(size)
            if len(frame) != size:
                raise AndroidError("ADB 设备列表读取不完整，请重试。")
            return frame.decode("utf-8")


def devices() -> list[Device]:
    try:
        try:
            snapshot = _snapshot()
        except ConnectionRefusedError:
            adb("start-server")
            snapshot = _snapshot()
        return parse_devices(snapshot)
    except (OSError, ValueError):
        raise AndroidError(
            "本机 ADB 服务无响应，请检查 5037 端口和 ADB 版本。"
        ) from None


def select(serial: str | None) -> Device:
    all_usb = devices()
    if not all_usb:
        raise AndroidError(NO_USB)
    matches = [d for d in all_usb if serial is None or d.serial == serial]
    if not matches:
        raise AndroidError("指定的 USB 设备不存在，请用 list_devices 核对 serial。")
    if len(matches) != 1:
        raise AndroidError(
            "检测到多台 USB 设备，请用 list_devices 查看并指定唯一 serial。"
        )
    device = matches[0]
    if device.state != "device":
        hint = STATE_HINTS.get(device.state, "请等待手机启动完成并检查连接。")
        raise AndroidError(f"设备状态为 {device.state}。{hint}")
    if not device.serial:
        raise AndroidError("手机未提供 USB 序列号，请重新连接。")
    return device


def observe(
    device: Device,
    read: Callable[[Device], T],
    *,
    retry: Callable[[Device], T] | None = None,
) -> T:
    """Retry a read once after reconnecting to the *same* phone. Never replay input."""
    try:
        return read(device)
    except Disconnected:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            time.sleep(0.25)
            matches = [d for d in devices() if d.serial == device.serial]
            if len(matches) == 1 and matches[0].state == "device":
                return (retry or read)(matches[0])
        raise
