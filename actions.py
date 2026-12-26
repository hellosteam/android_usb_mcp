"""Fixed device operations. No tool accepts arbitrary ADB or shell commands."""

import base64
import re
from typing import Literal
from urllib.parse import urlsplit

import gestures
import sessions
from adb import DISCONNECTED, AndroidError, Device, Disconnected
from screen import Size, screen_size

Panel = Literal["notifications", "quick_settings", "collapse", "recents"]
InputMode = Literal["replace", "insert", "keys"]
PACKAGE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"


def info(device: Device) -> dict:
    # Limit dumpsys output before it leaves the phone.
    data = device.run(
        "exec-out",
        "getprop ro.build.version.release; getprop ro.build.version.sdk; "
        "dumpsys window displays | grep -E 'mCurrentFocus=|cur=[0-9]+x[0-9]+'; "
        "dumpsys window policy | grep -oE 'showing=(true|false)'; echo END_INFO",
    ).decode("utf-8", "replace")
    if not data.rstrip().endswith("END_INFO"):
        raise Disconnected(DISCONNECTED)
    lines = data.splitlines()
    focus = re.search(rf"mCurrentFocus=.*?\s({PACKAGE})/([a-zA-Z0-9_$\.]+)", data)
    locked = re.search(r"showing=(true|false)", data)
    return {
        "serial": device.serial,
        "model": device.model,
        "android_version": lines[0] if len(lines) >= 2 else None,
        "sdk": lines[1] if len(lines) >= 2 else None,
        "screen_size": screen_size(device, data).model_dump(),
        "package": focus[1] if focus else None,
        "activity": focus[2] if focus else None,
        "locked": locked[1] == "true" if locked else None,
    }


def foreground(device: Device, expected: str | None = None) -> tuple[str, Size]:
    with sessions.attached(device, write=True) as channel:
        if channel:
            return _session_state(channel, expected)
    state = info(device)
    if state["locked"] is True:
        raise AndroidError("手机已锁定，请先在手机上解锁。")
    package = state["package"]
    if not package or not re.fullmatch(PACKAGE, package):
        raise AndroidError("无法确定前台应用，已停止。请重新读取手机状态。")
    if expected is not None and expected != package:
        raise AndroidError("前台应用与预期不符，已停止。请重新检查界面。")
    return package, Size.model_validate(state["screen_size"])


def _session_state(
    channel: sessions.Channel, expected: str | None = None
) -> tuple[str, Size]:
    """Resolve coordinates and foreground on the live pipe, without an adb subprocess."""
    raw = channel.request("state")
    match = re.fullmatch(
        rf"([1-9]\d{{0,4}}) ([1-9]\d{{0,4}}) (-1|0|1) ({PACKAGE}|-)",
        raw.decode("ascii", "replace"),
    )
    if not match or max(int(match[1]), int(match[2])) > 32768:
        raise Disconnected("手机端返回的屏幕状态不完整。")
    if match[3] == "1":
        raise AndroidError("手机已锁定，请先在手机上解锁。")
    if match[4] == "-":
        raise AndroidError("无法确定前台应用，已停止。请重新读取手机状态。")
    if expected is not None and match[4] != expected:
        raise AndroidError("前台应用与预期不符，已停止。请重新检查界面。")
    return match[4], Size(width=int(match[1]), height=int(match[2]))


def input_command(device: Device, *args: str) -> None:
    sessions.check_stop()
    result = device.shell("input", *args)
    if result:
        raise AndroidError(
            "手机未确认输入事件。请检查 USB 调试（安全设置）权限并重新读取界面。"
        )


def press_key(device: Device, key: gestures.Key) -> None:
    with sessions.attached(device, write=True) as channel:
        if channel:
            channel.request("input", "-", "0", "0", "key", key)
        else:
            input_command(device, "keyevent", f"KEYCODE_{key}")


def _touch(
    device: Device,
    start: tuple[int, int],
    end: tuple[int, int],
    duration_ms: int,
    image_size: Size | None,
    expected_package: str | None = None,
) -> tuple[tuple[int, int], tuple[int, int]]:
    with sessions.attached(device, write=True) as channel:
        if channel:
            package, size = _session_state(channel, expected_package)
        else:
            size = screen_size(device)
        start = size.point(*start, image_size)
        end = size.point(*end, image_size)
        if channel:
            channel.request(
                "input",
                package,
                str(size.width),
                str(size.height),
                "touch",
                gestures.single_touch(start, end, duration_ms),
            )
        elif duration_ms:
            input_command(device, "swipe", *map(str, (*start, *end, duration_ms)))
        else:
            input_command(device, "tap", *map(str, start))
    return start, end


def tap(
    device: Device,
    x: int,
    y: int,
    duration_ms: int,
    image_size: Size | None,
    expected_package: str | None = None,
) -> dict:
    (x, y), _ = _touch(
        device, (x, y), (x, y), duration_ms, image_size, expected_package
    )
    return {"serial": device.serial, "x": x, "y": y, "duration_ms": duration_ms}


def swipe(
    device: Device,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    duration_ms: int,
    image_size: Size | None,
) -> dict:
    start, end = _touch(device, (x1, y1), (x2, y2), duration_ms, image_size)
    return {
        "serial": device.serial,
        "start": list(start),
        "end": list(end),
        "duration_ms": duration_ms,
    }


def launch(device: Device, package: str) -> dict:
    if not re.fullmatch(PACKAGE, package):
        raise AndroidError("请提供合法的应用包名。")
    intent = (
        "-a",
        "android.intent.action.MAIN",
        "-c",
        "android.intent.category.LAUNCHER",
    )
    # Launch the concrete launcher component when available. Some OEMs reject
    # package-scoped implicit intents for third-party games.
    resolved = device.shell(
        "cmd", "package", "resolve-activity", "--brief", *intent, "-p", package
    )
    target = ("-p", package)
    for line in resolved.splitlines():
        if re.fullmatch(rf"{re.escape(package)}/[A-Za-z0-9_.$]+", line.strip()):
            target = ("-n", line.strip())
            break
    sessions.check_stop()
    result = device.shell("am", "start", "-W", *intent, *target, timeout=25)
    if not re.search(r"(?m)^Status:\s*ok\s*$", result) or "Error:" in result:
        raise AndroidError("应用启动未获确认，请核对包名、启动入口和当前前台应用。")
    return {"serial": device.serial, "package": package, "started": True}


def open_url(device: Device, url: str) -> dict:
    try:
        parsed = urlsplit(url)
        # Reject malformed port numbers and credentials before starting an intent.
        _ = parsed.port
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and "@" not in parsed.netloc
            and "\\" not in url
            and all(c.isprintable() and not c.isspace() for c in url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise AndroidError("仅支持不含账号、密码或空白字符的 HTTP 和 HTTPS 网址。")
    sessions.check_stop()
    out = device.shell(
        "am",
        "start",
        "-W",
        "-a",
        "android.intent.action.VIEW",
        "-c",
        "android.intent.category.BROWSABLE",
        "-d",
        url,
        timeout=25,
    )
    if not re.search(r"(?m)^Status:\s*ok\s*$", out) or "Error:" in out:
        raise AndroidError("网址打开未获确认，请检查手机浏览器和当前界面。")
    return {"serial": device.serial, "started": True}


def panel(device: Device, target: Panel) -> dict:
    if target == "recents":
        press_key(device, "APP_SWITCH")
    else:
        commands = {
            "notifications": "expand-notifications",
            "quick_settings": "expand-settings",
            "collapse": "collapse",
        }
        sessions.check_stop()
        if device.shell("cmd", "statusbar", commands[target]):
            raise AndroidError("手机未确认状态栏操作，请重新读取界面。")
    return {"serial": device.serial, "panel": target}


TEXT_ERRORS = {
    "NO_FOCUS": "请先点击一个可编辑的输入框再输入。",
    "PASSWORD": "该控件为密码框，请由用户在手机上输入。",
    "SELECTION": "无法读取选区。如需覆盖整个输入框，请使用 replace。",
    "REFUSED": "该控件不支持设置文字。普通英文可尝试 keys 模式。",
    "UNAVAILABLE": "手机不支持当前自动化连接，请检查调试权限和其他自动化服务。",
}


def enter_text(device: Device, text: str, mode: InputMode) -> dict:
    if mode not in ("keys", "insert", "replace"):
        raise AndroidError("无效输入模式。")
    if mode == "keys" and (
        not text or not text.isascii() or not text.isprintable() or "%s" in text
    ):
        raise AndroidError(
            "keys 只支持非空可打印 ASCII 且不能含 %s。中文请用 replace 或 insert。"
        )
    payload = base64.b64encode(text.encode("utf-8"))
    with sessions.attached(device, write=True) as channel:
        if channel:
            package, size = _session_state(channel)
            channel.request(
                "input",
                package,
                str(size.width),
                str(size.height),
                mode,
                payload.decode("ascii") or "-",
                timeout=45 if mode == "keys" else 12,
            )
        elif mode == "keys":
            input_command(device, "text", text.replace(" ", "%s"))
        else:
            sessions.check_stop()
            result = device.bridge(mode, stdin=payload + b"\n")
            status = re.search(rb"(?m)^FOCUSED_TEXT:(\w+)\s*$", result)
            if not status:
                raise AndroidError(
                    "输入结果未知，请重新读取界面，检查手机是否支持文字辅助程序。"
                )
            code = status[1].decode()
            if code != "OK":
                raise AndroidError(TEXT_ERRORS.get(code, "文字输入失败。"))
    return {"serial": device.serial, "mode": mode, "characters": len(text)}
