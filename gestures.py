"""Compile validated screen actions into timed Android touch events."""

import base64
import math
import struct
from dataclasses import dataclass
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from adb import AndroidError
from screen import Selector, Size

Key = Literal[
    "HOME",
    "BACK",
    "APP_SWITCH",
    "ENTER",
    "DEL",
    "FORWARD_DEL",
    "TAB",
    "SPACE",
    "DPAD_UP",
    "DPAD_DOWN",
    "DPAD_LEFT",
    "DPAD_RIGHT",
    "DPAD_CENTER",
    "ESCAPE",
    "MENU",
    "SEARCH",
    "VOLUME_UP",
    "VOLUME_DOWN",
    "VOLUME_MUTE",
    "WAKEUP",
    "SLEEP",
    "MEDIA_PLAY_PAUSE",
    "MEDIA_NEXT",
    "MEDIA_PREVIOUS",
    "MEDIA_STOP",
    "PAGE_UP",
    "PAGE_DOWN",
    "MOVE_HOME",
    "MOVE_END",
    "FORWARD",
    "COPY",
    "CUT",
    "PASTE",
    "NOTIFICATION",
]

Pixel = Annotated[int, Field(ge=0, le=32767)]
Millis = Annotated[int, Field(ge=0, le=5000)]
DOWN, UP, MOVE, POINTER_DOWN, POINTER_UP = 0, 1, 2, 5, 6
MAX_SEQUENCE_MS = 15000


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Point(StrictModel):
    """一个手指在手势开始后 t_ms 毫秒的位置。"""

    x: Pixel
    y: Pixel
    t_ms: Millis


class Tap(StrictModel):
    """单击、连续点击或按住。count=2 为双击。"""

    type: Literal["tap"]
    x: Pixel
    y: Pixel
    count: int = Field(default=1, ge=1, le=5)
    duration_ms: int = Field(default=55, ge=20, le=5000)
    interval_ms: int = Field(default=90, ge=25, le=1000)


class Drag(StrictModel):
    """先按住 hold_ms，再用 duration_ms 拖到终点。"""

    type: Literal["drag", "swipe"]
    x1: Pixel
    y1: Pixel
    x2: Pixel
    y2: Pixel
    hold_ms: Millis = 0
    duration_ms: int = Field(default=350, ge=20, le=5000)


class Pinch(StrictModel):
    """以 x,y 为中心双指缩放或旋转，半径为指尖到中心的像素距离。"""

    type: Literal["pinch"]
    x: Pixel
    y: Pixel
    start_radius: int = Field(ge=2, le=16384)
    end_radius: int = Field(ge=2, le=16384)
    angle_degrees: float = Field(default=0, ge=-360, le=360)
    rotate_degrees: float = Field(default=0, ge=-360, le=360)
    duration_ms: int = Field(default=450, ge=80, le=5000)


class Touch(StrictModel):
    """每条路径对应一根手指。首点按下，末点抬起，各手指可错时触屏。"""

    type: Literal["touch"]
    fingers: list[Annotated[list[Point], Field(min_length=2, max_length=64)]] = Field(
        min_length=1, max_length=5
    )


class Pause(StrictModel):
    type: Literal["pause"]
    duration_ms: int = Field(ge=1, le=5000)


class Press(StrictModel):
    type: Literal["key"]
    key: Key


class Text(StrictModel):
    type: Literal["text"]
    text: str = Field(max_length=4000)
    mode: Literal["replace", "insert"] = "insert"


class WaitElement(StrictModel):
    """等待控件出现或消失。条件未在规定时间内满足时，取消后续动作。"""

    type: Literal["wait_for_element"]
    selector: Selector
    timeout_ms: int = Field(default=2500, ge=300, le=5000)
    gone: bool = False


class TapElement(StrictModel):
    """等待控件出现后按当前坐标点击。存在多个匹配时需指定 index。"""

    type: Literal["tap_element"]
    selector: Selector
    index: int | None = Field(default=None, ge=0)
    timeout_ms: int = Field(default=2500, ge=300, le=5000)
    duration_ms: int = Field(default=55, ge=20, le=5000)


Step = Annotated[
    Tap | Drag | Pinch | Touch | Pause | Press | Text | WaitElement | TapElement,
    Field(discriminator="type"),
]
Steps = Annotated[list[Step], Field(min_length=1, max_length=24)]
Path = list[tuple[int, int, int]]  # time in ms, x and y


@dataclass(frozen=True)
class Command:
    kind: str
    payload: str
    duration_ms: int
    element: WaitElement | TapElement | None = None


def _paths(step: Tap | Drag | Pinch | Touch) -> list[Path]:
    if isinstance(step, Tap):
        starts = [i * (step.duration_ms + step.interval_ms) for i in range(step.count)]
        return [
            [(t, step.x, step.y), (t + step.duration_ms, step.x, step.y)]
            for t in starts
        ]
    if isinstance(step, Drag):
        path = [(0, step.x1, step.y1)]
        if step.hold_ms:
            path.append((step.hold_ms, step.x1, step.y1))
        path.append((step.hold_ms + step.duration_ms, step.x2, step.y2))
        return [path]
    if isinstance(step, Pinch):
        # Interpolate radius and angle, not just endpoints. Straight lines
        # would collapse a 180 degree rotation through the centre.
        paths: list[Path] = [[], []]
        for t in [*range(0, step.duration_ms, 16), step.duration_ms]:
            ratio = t / step.duration_ms
            angle = math.radians(step.angle_degrees + step.rotate_degrees * ratio)
            radius = step.start_radius + (step.end_radius - step.start_radius) * ratio
            dx, dy = round(radius * math.cos(angle)), round(radius * math.sin(angle))
            paths[0].append((t, step.x - dx, step.y - dy))
            paths[1].append((t, step.x + dx, step.y + dy))
        return paths
    return [[(p.t_ms, p.x, p.y) for p in path] for path in step.fingers]


def _at(path: Path, t: int) -> tuple[int, int]:
    for (t0, x0, y0), (t1, x1, y1) in pairwise(path):
        if t <= t1:
            ratio = (t - t0) / (t1 - t0)
            return round(x0 + (x1 - x0) * ratio), round(y0 + (y1 - y0) * ratio)
    return path[-1][1:]


def _packet(paths: list[Path]) -> bytes:
    """Big-endian frames consumed by TouchPlayer. IDs survive index changes."""
    times = {p[0] for path in paths for p in path}
    times.update(range(0, max(times), 16))
    data = bytearray()
    active: dict[int, tuple[int, int]] = {}

    def emit(t: int, action: int) -> None:
        data.extend(struct.pack(">HHB", t, action, len(active)))
        for finger, (x, y) in active.items():
            data.extend(struct.pack(">BHH", finger, x, y))

    for t in sorted(times):
        moved = {i: _at(paths[i], t) for i in active}
        if moved != active:
            active.update(moved)
            emit(t, MOVE)
        for i in list(active):
            if paths[i][-1][0] == t:
                index = list(active).index(i)
                emit(t, UP if len(active) == 1 else POINTER_UP | (index << 8))
                del active[i]
        for i, path in enumerate(paths):
            if path[0][0] == t:
                index = len(active)
                active[i] = path[0][1:]
                emit(t, DOWN if index == 0 else POINTER_DOWN | (index << 8))
    return bytes(data)


def single_touch(start: tuple[int, int], end: tuple[int, int], duration_ms: int) -> str:
    """Encode a tap, long press or swipe after mapping to physical coordinates."""
    path = [(0, *start), (duration_ms or 55, *end)]
    return base64.b64encode(_packet([path])).decode("ascii")


def compile_steps(steps: Steps, screen: Size, image: Size | None) -> list[Command]:
    """Validate every step, including all interpolated points, before the first input."""
    commands = []
    total = 0
    for index, step in enumerate(steps):
        if isinstance(step, (WaitElement, TapElement)):
            step.selector.check()
            hold = step.duration_ms if isinstance(step, TapElement) else 0
            cmd = Command(step.type, "", step.timeout_ms + hold, step)
        elif isinstance(step, Pause):
            cmd = Command(step.type, "", step.duration_ms)
        elif isinstance(step, Press):
            cmd = Command("key", step.key, 60)
        elif isinstance(step, Text):
            payload = base64.b64encode(step.text.encode()).decode("ascii")
            cmd = Command(step.mode, payload or "-", 0)
        else:
            paths = _paths(step)
            if min(p[0][0] for p in paths) != 0 or any(
                a[0] >= b[0] for path in paths for a, b in pairwise(path)
            ):
                raise AndroidError(
                    f"第 {index + 1} 步需要从 0 毫秒开始，每根手指的时间必须递增。"
                )
            duration = max(path[-1][0] for path in paths)
            if duration > 5000:
                raise AndroidError(f"第 {index + 1} 步触摸总时长超过 5 秒。")
            mapped = [
                [(t, *screen.point(x, y, image)) for t, x, y in path] for path in paths
            ]
            cmd = Command(
                "touch", base64.b64encode(_packet(mapped)).decode("ascii"), duration
            )
        total += cmd.duration_ms
        if total > MAX_SEQUENCE_MS:
            raise AndroidError(
                "整组触摸与等待时长不能超过 15 秒，请分组并观察中间结果。"
            )
        commands.append(cmd)
    return commands
