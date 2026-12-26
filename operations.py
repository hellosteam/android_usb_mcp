"""Combine observations with guarded, bounded Android input operations."""

import re
import struct
from typing import Literal

from pydantic import BaseModel

import actions
import gestures
import screen
import sessions
from adb import AdbTimeout, AndroidError, Device, Disconnected
from screen import CroppedSize, Region, Selector, Size

Condition = Literal["changed", "stable"]
Direction = Literal["down", "up", "right", "left"]


class Screenshot(BaseModel):
    serial: str
    screen_size: Size
    image_size: CroppedSize | Size
    mime_type: str


class Snapshot(Screenshot):
    ui: dict | None = None
    ui_error: str | None = None


class SequenceResult(Screenshot):
    timestamps_ms: list[int]


class WaitResult(Screenshot):
    condition: Condition
    matched: bool
    elapsed_ms: int
    samples: int
    changed_percent: int


class BatchResult(BaseModel):
    serial: str
    initial_package: str
    total_steps: int
    completed_steps: int = 0
    failed_step: int | None = None
    stopped: bool = False
    last_input_uncertain: bool = False
    error: str | None = None
    screenshot_error: str | None = None
    screen_size: Size | None = None
    image_size: CroppedSize | Size | None = None
    mime_type: str | None = None


def capture_sequence(
    device: Device,
    count: int,
    interval_ms: int,
    max_edge: int,
    region: Region | None,
) -> tuple[SequenceResult, list[bytes]]:
    if (count - 1) * interval_ms > 6000:
        raise AndroidError("连续采样跨度不能超过 6 秒，请减小帧数或间隔。")
    with sessions.borrow(device, observe=True) as channel:
        raw = channel.request(
            "frames",
            str(count),
            str(interval_ms),
            str(max_edge),
            *(region.arguments() if region else []),
            timeout=22,
        )
        return _decode_sequence(device, raw, count, max_edge, region)


def _decode_sequence(
    device: Device, raw: bytes, count: int, max_edge: int, region: Region | None
) -> tuple[SequenceResult, list[bytes]]:
    offset = 0
    timestamps = []
    frames = []
    dimensions = None
    for _ in range(count):
        sessions.check_stop()
        if len(raw) - offset < 8:
            raise AndroidError("连续截图数据不完整，请降低预览尺寸。")
        elapsed, length = struct.unpack_from(">II", raw, offset)
        offset += 8
        if length > len(raw) - offset or (timestamps and elapsed < timestamps[-1]):
            raise AndroidError("连续截图长度或时间戳无效。")
        full, preview, data = screen.jpeg_preview(
            raw[offset : offset + length], max_edge, region
        )
        offset += length
        if dimensions is not None and (full, preview) != dimensions:
            raise AndroidError("采样时屏幕尺寸发生变化，请重新截图。")
        dimensions = full, preview
        timestamps.append(elapsed)
        frames.append(data)
    if len(raw) != offset or dimensions is None:
        raise AndroidError("连续截图返回的帧数不符。")
    return SequenceResult(
        serial=device.serial,
        screen_size=dimensions[0],
        image_size=dimensions[1],
        mime_type="image/jpeg",
        timestamps_ms=timestamps,
    ), frames


def wait_for_screen(
    device: Device,
    condition: Condition,
    threshold_percent: int,
    quiet_ms: int,
    timeout_ms: int,
    max_edge: int,
    region: Region | None,
) -> tuple[WaitResult, bytes]:
    if condition == "stable" and quiet_ms >= timeout_ms:
        raise AndroidError("等待画面稳定时，quiet_ms 必须小于 timeout_ms。")
    with sessions.borrow(device, observe=True) as channel:
        raw = channel.request(
            "watch",
            condition,
            str(threshold_percent),
            str(quiet_ms),
            str(timeout_ms),
            str(max_edge),
            *(region.arguments() if region else []),
            timeout=timeout_ms / 1000 + 10,
        )
        return _decode_watch(device, raw, condition, max_edge, region)


def _decode_watch(
    device: Device,
    raw: bytes,
    condition: Condition,
    max_edge: int,
    region: Region | None,
) -> tuple[WaitResult, bytes]:
    header, _, frame = raw.partition(b"\n")
    stats = re.fullmatch(rb"WAIT ([01]) (\d+) (\d+) (\d+)", header)
    if not stats:
        raise AndroidError("画面检测结果不完整，请重新截图。")
    full, preview, data = screen.jpeg_preview(frame, max_edge, region)
    return WaitResult(
        serial=device.serial,
        screen_size=full,
        image_size=preview,
        mime_type="image/jpeg",
        condition=condition,
        matched=stats[1] == b"1",
        elapsed_ms=int(stats[2]),
        samples=int(stats[3]),
        changed_percent=int(stats[4]),
    ), data


def perform_actions(
    device: Device,
    steps: gestures.Steps,
    expected_package: str | None,
    image_size: Size | None,
    return_screenshot: bool,
    max_edge: int,
    settle_ms: int,
) -> tuple[BatchResult, bytes | None]:
    package, size = actions.foreground(device, expected_package)
    commands = gestures.compile_steps(steps, size, image_size)
    result = BatchResult(
        serial=device.serial, initial_package=package, total_steps=len(commands)
    )
    frame = None
    with sessions.borrow(device, write=True) as channel:
        for index, cmd in enumerate(commands, 1):
            in_flight = False
            try:
                sessions.check_stop()
                if cmd.element is not None:
                    step = cmd.element
                    gone = isinstance(step, gestures.WaitElement) and step.gone
                    _, matches = screen.find_nodes(
                        device,
                        step.selector,
                        step.timeout_ms / 1000,
                        gone=gone,
                        channel=channel,
                        expected_package=package,
                    )
                    if bool(matches) == gone:
                        raise AndroidError("等待控件条件超时，后续操作已取消。")
                    if isinstance(step, gestures.WaitElement):
                        result.completed_steps = index
                        continue
                    node = screen.tappable(matches, step.index)
                    x, y = node.center
                    size.point(x, y, None)
                    tap = gestures.Tap(
                        type="tap", x=x, y=y, duration_ms=step.duration_ms
                    )
                    cmd = gestures.compile_steps([tap], size, None)[0]
                if cmd.kind == "pause":
                    sessions.pause(cmd.duration_ms)
                else:
                    # Only the current input is sent. A transport error must never
                    # cause a replay of this or any previously completed input.
                    in_flight = True
                    channel.request(
                        "input",
                        package,
                        str(size.width),
                        str(size.height),
                        cmd.kind,
                        cmd.payload,
                    )
                result.completed_steps = index
            except AndroidError as exc:
                result.failed_step = index
                result.error = str(exc)
                result.stopped = sessions.cancelled.is_set()
                result.last_input_uncertain = in_flight and (
                    isinstance(exc, (Disconnected, AdbTimeout, sessions.UncertainInput))
                    or result.stopped
                )
                return result, None

        if return_screenshot:
            try:
                sessions.pause(settle_ms)
                raw = channel.request("preview", str(max_edge))
                result.screen_size, result.image_size, frame = screen.jpeg_preview(
                    raw, max_edge
                )
                result.mime_type = "image/jpeg"
            except AndroidError as exc:
                # An observation failure is separate from an action failure.
                result.screenshot_error = str(exc)
                result.stopped = sessions.cancelled.is_set()
    return result, frame


def _scroll_path(
    size: Size, region: Region | None, direction: Direction
) -> gestures.Command:
    area = region or Region(x=0, y=0, width=size.width, height=size.height)
    area.check(size)
    if min(area.width, area.height) < 20:
        raise AndroidError("滚动区域太小。")
    left, top = area.x + area.width // 4, area.y + area.height // 4
    right, bottom = area.x + area.width * 3 // 4, area.y + area.height * 3 // 4
    x, y = area.x + area.width // 2, area.y + area.height // 2
    start, end = {
        "down": ((x, bottom), (x, top)),
        "up": ((x, top), (x, bottom)),
        "right": ((right, y), (left, y)),
        "left": ((left, y), (right, y)),
    }[direction]
    drag = gestures.Drag(
        type="swipe", x1=start[0], y1=start[1], x2=end[0], y2=end[1], duration_ms=430
    )
    return gestures.compile_steps([drag], size, None)[0]


def scroll_to_element(
    device: Device,
    selector: Selector,
    direction: Direction,
    max_swipes: int,
    expected_package: str | None,
    region: Region | None,
) -> dict:
    selector.check()
    package, size = actions.foreground(device, expected_package)
    cmd = _scroll_path(size, region, direction)
    seen = set()
    with sessions.borrow(device, write=True) as channel:
        for count in range(max_swipes + 1):
            sessions.check_stop()
            ui = screen.read_ui(device, channel=channel)
            if ui.package != package:
                raise AndroidError("滚动期间前台应用已变化或无法识别，已停止。")
            matches = [n for n in ui.nodes if selector.matches(n)]
            signature = tuple(
                (n.resource_id, n.text, n.description, n.bounds) for n in ui.nodes
            )
            if matches:
                reason = "matched"
            elif not signature:
                reason = "empty"
            elif signature in seen:
                reason = "repeated"
            elif count == max_swipes:
                reason = "limit"
            else:
                seen.add(signature)
                channel.request(
                    "input",
                    package,
                    str(size.width),
                    str(size.height),
                    cmd.kind,
                    cmd.payload,
                )
                sessions.pause(350)
                continue
            return {
                "serial": device.serial,
                "package": package,
                "matched": bool(matches),
                "swipes": count,
                "reason": reason,
                "count": len(matches),
                "first": matches[0].summary() if matches else None,
            }
    raise AndroidError("滚动次数无效。")
