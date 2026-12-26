"""Manage only the scrcpy windows started by this MCP process."""

import os
import subprocess
import time
from dataclasses import dataclass

from adb import NO_WINDOW, AndroidError, Device, local_env
from runtime import runtime


@dataclass
class Mirror:
    process: subprocess.Popen
    control: bool
    max_size: int


_running: dict[str, Mirror] = {}


def _window(pid: int, *, close: bool = False) -> bool:
    """Find a visible top-level window by process, never by title alone."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found = False

    @callback
    def visit(hwnd, _):
        nonlocal found
        owner = wintypes.DWORD()
        handle = wintypes.HWND(hwnd)
        user32.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(handle):
            if close:
                user32.PostMessageW(handle, 0x0010, 0, 0)  # WM_CLOSE
            found = True
        return True

    user32.EnumWindows(visit, 0)
    return found


def status() -> list[dict]:
    result = []
    for serial, mirror in list(_running.items()):
        if mirror.process.poll() is not None:
            del _running[serial]
            continue
        result.append(
            {
                "serial": serial,
                "pid": mirror.process.pid,
                "control": mirror.control,
                "max_size": mirror.max_size,
            }
        )
    return result


def start(device: Device, control: bool, max_size: int) -> dict:
    for item in status():
        if item["serial"] == device.serial:
            return {**item, "already_running": True}

    tools = runtime()
    env = local_env()
    env["ADB"] = str(tools.adb)
    env.pop("SCRCPY_SERVER_PATH", None)
    if tools.server is not None:
        env["SCRCPY_SERVER_PATH"] = str(tools.server)
    args = [
        str(tools.scrcpy),
        f"--serial={device.serial}",
        "--no-audio",
        "--no-clipboard-autosync",
        "--no-power-on",
        "--max-fps=30",
        "--video-bit-rate=3M",
        f"--max-size={max_size}",
        f"--window-title=Android MCP - {device.model or device.serial}",
    ]
    if not control:
        args.append("--no-control")
    proc = subprocess.Popen(
        args,
        cwd=tools.scrcpy.parent,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
    _running[device.serial] = Mirror(proc, control, max_size)
    start_time = time.monotonic()
    try:
        while time.monotonic() - start_time < 15:
            if proc.poll() is not None:
                raise AndroidError("scrcpy 启动失败，请检查 USB、调试授权和桌面环境。")
            if (
                _window(proc.pid)
                if os.name == "nt"
                else time.monotonic() - start_time > 1.5
            ):
                return {
                    "serial": device.serial,
                    "pid": proc.pid,
                    "control": control,
                    "max_size": max_size,
                    "already_running": False,
                }
            time.sleep(0.15)
        raise AndroidError("等待 scrcpy 窗口超时，请检查手机连接和视频编码器。")
    except BaseException:
        stop(device.serial)
        raise


def stop(serial: str | None) -> dict:
    # The phone may have been unplugged, so do not require a live ADB transport.
    status()
    if serial is None and len(_running) > 1:
        raise AndroidError("存在多个投屏窗口，请指定 serial。")
    if serial is None:
        serial = next(iter(_running), None)
    if serial is None or serial not in _running:
        return {"serial": serial, "stopped": False}
    proc = _running[serial].process
    if proc.poll() is None:
        if os.name == "nt":
            _window(proc.pid, close=True)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    del _running[serial]
    return {"serial": serial, "stopped": True}


def close_all() -> None:
    for serial in list(_running):
        stop(serial)
