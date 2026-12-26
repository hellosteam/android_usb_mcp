"""Read-only smoke test using the same stdio protocol as the MCP client."""

import argparse
import asyncio
import base64
import io
import subprocess
import sys
import time

from mcp import Client, StdioServerParameters
from PIL import Image

from runtime import ROOT, runtime


def check_runtime() -> None:
    paths = runtime()
    for exe, flag in ((paths.adb, "version"), (paths.scrcpy, "--version")):
        version = subprocess.run(
            [exe, flag], capture_output=True, check=True, timeout=10
        )
        print(version.stdout.decode("utf-8", "replace").splitlines()[0])
    for helper in ("AndroidBridge", "ControlSession"):
        payload = (ROOT / "helper" / f"{helper}.dex").read_bytes()
        if not payload.startswith(b"dex\n") or helper.encode() not in payload:
            raise RuntimeError(f"{helper}.dex 缺失或已损坏。")
    print("手机端辅助程序已就绪。")


async def check_keepalive(call, serial: str, seconds: int) -> int:
    """Monitor host-side counters only. No screenshot, UI query or input is sent."""
    opened = (await call("start_session", serial=serial)).structured_content
    print(
        f"开始 {seconds} 秒长连接检查，心跳间隔 {opened['heartbeat_seconds']} 秒。",
        flush=True,
    )
    start = time.monotonic()
    previous = None
    interrupted = False
    try:
        while True:
            status = (await call("session_status")).structured_content
            current = next(
                (s for s in status["sessions"] if s["serial"] == serial), None
            )
            if current is None:
                raise RuntimeError("控制会话提前结束。")
            elapsed = time.monotonic() - start
            state = current["state"]
            beats = current["heartbeat_count"]
            reconnects = current["reconnect_count"]
            interrupted |= state != "connected" or reconnects > 0
            snapshot = state, beats, reconnects, current["last_error"]
            if snapshot != previous:
                print(
                    f"{elapsed:.1f} 秒  {state}  心跳 {beats} 次  重连 {reconnects} 次",
                    current["last_error"] or "",
                    flush=True,
                )
                previous = snapshot
            if elapsed >= seconds:
                if interrupted or not beats:
                    print("检查期间出现断线、重连或心跳未获确认。")
                    return 1
                print("检查通过，原控制进程持续在线。")
                return 0
            await asyncio.sleep(min(1, seconds - elapsed))
    finally:
        await call("stop_session", serial=serial)


async def check(
    serial: str | None,
    screen: bool,
    *,
    offline: bool = False,
    session: bool = False,
    keepalive: int | None = None,
) -> int:
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "server.py")]
    )
    async with Client(params, mode="legacy", read_timeout_seconds=80) as client:

        async def call(name, **args):
            result = await client.call_tool(name, args)
            if result.is_error:
                raise RuntimeError(result.content[0].text)
            return result

        registered = {t.name for t in (await client.list_tools()).tools}
        print(f"MCP 启动成功，发现 {len(registered)} 个工具。")
        required = {
            "perform_actions",
            "screenshot",
            "capture_sequence",
            "read_ui",
            "stop_actions",
            "start_session",
            "start_mirror",
        }
        missing = required - registered
        if missing:
            raise RuntimeError(f"MCP 缺少工具 {sorted(missing)}。")
        if offline:
            await call("session_status")
            await call("mirror_status")
            print("离线检查通过，没有连接或操作手机。")
            return 0
        listing = (await call("list_devices")).structured_content
        phones = listing["devices"]
        for phone in phones:
            print(
                "USB",
                phone["serial"] or "?",
                phone["model"],
                phone["state"],
                phone["hint"] or "",
            )
        if not phones or (len(phones) > 1 and not serial):
            print(listing["hint"])
            return 1
        serial = serial or phones[0]["serial"]
        if not serial:
            return 1
        if keepalive is not None:
            return await check_keepalive(call, serial, keepalive)
        info = (await call("device_info", serial=serial)).structured_content
        size = info["screen_size"]
        print(
            f"Android {info['android_version']}，屏幕 {size['width']} × {size['height']}。"
        )
        if screen or session:
            if info["locked"]:
                print("手机已锁定，请解锁后再检查画面。")
                return 1
            if session:
                await call("start_session", serial=serial)
                print("已建立 USB 控制会话。")
            try:
                ui = (await call("read_ui", serial=serial, limit=1)).structured_content
                print(f"界面读取成功，共 {ui['total']} 个控件。")
                result = await call(
                    "screenshot", serial=serial, max_edge=320 if session else 640
                )
                with Image.open(
                    io.BytesIO(base64.b64decode(result.content[1].data))
                ) as image:
                    image.load()
                    print(f"截图解码成功，预览 {image.width} × {image.height}。")
                if session:
                    seq = await call(
                        "capture_sequence", serial=serial, count=2, max_edge=240
                    )
                    print(f"连续采样成功，收到 {len(seq.content) - 1} 帧。")
            finally:
                if session:
                    await call("stop_session", serial=serial)
                    print("已结束 USB 控制会话。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="检查本机工具、MCP 服务和 USB 设备连接。"
    )
    parser.add_argument("--serial", help="多台手机时指定目标序列号")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline", action="store_true", help="只检查内置工具和 MCP 协议，不连接手机"
    )
    mode.add_argument(
        "--session",
        action="store_true",
        help="在控制会话中只读检查控件、截图和连续采样",
    )
    mode.add_argument(
        "--screen", action="store_true", help="额外读取控件树并在内存中解码截图"
    )
    mode.add_argument(
        "--keepalive",
        type=int,
        nargs="?",
        const=120,
        metavar="SECONDS",
        help="检查长连接心跳和重连次数，默认 120 秒，不截屏、不获取控件、不输入",
    )
    options = parser.parse_args()
    if options.keepalive is not None and not 20 <= options.keepalive <= 3600:
        parser.error("--keepalive 检查时间需为 20–3600 秒。")
    try:
        check_runtime()
        sys.exit(
            asyncio.run(
                check(
                    options.serial,
                    options.screen,
                    offline=options.offline,
                    session=options.session,
                    keepalive=options.keepalive,
                )
            )
        )
    except (OSError, RuntimeError, subprocess.SubprocessError, ExceptionGroup) as exc:
        # The MCP client's anyio task groups wrap failures on stdio shutdown.
        while isinstance(exc, ExceptionGroup):
            exc = exc.exceptions[0]
        sys.exit(str(exc))
