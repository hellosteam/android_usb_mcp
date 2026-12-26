"""Device/display coordinates, in-memory screenshot previews and UI Automator."""

import gzip
import io
import re
import time
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

import sessions
from adb import DISCONNECTED, AdbTimeout, AndroidError, Device, Disconnected


class Size(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    width: int = Field(gt=0, le=32768)
    height: int = Field(gt=0, le=32768)

    def point(self, x: int, y: int, image: "Size | None") -> tuple[int, int]:
        if isinstance(image, CroppedSize):
            if image.full_size != self:
                raise AndroidError("屏幕尺寸已变化，请重新获取局部截图。")
            bounds = image.region
            bounds.check(self)
            u, v = Size(width=bounds.width, height=bounds.height).point(
                x, y, Size(width=image.width, height=image.height)
            )
            return bounds.x + u, bounds.y + v
        src = image or self
        if not (0 <= x < src.width and 0 <= y < src.height):
            raise AndroidError(
                f"坐标越界，当前坐标范围为 x=0..{src.width - 1}, y=0..{src.height - 1}。"
            )
        if abs(src.width * self.height - src.height * self.width) > max(
            self.width, self.height
        ):
            raise AndroidError("截图与当前屏幕比例不一致，可能已经旋转，请重新截图。")
        return (
            min(self.width - 1, int((x + 0.5) * self.width / src.width)),
            min(self.height - 1, int((y + 0.5) * self.height / src.height)),
        )


class Region(Size):
    """手机原始像素中的矩形，x、y 为左上角。"""

    x: int = Field(ge=0, le=32767)
    y: int = Field(ge=0, le=32767)

    def check(self, full: Size) -> None:
        if self.x + self.width > full.width or self.y + self.height > full.height:
            raise AndroidError("截图区域超出屏幕，请核对手机原始像素尺寸。")

    def arguments(self) -> list[str]:
        return list(map(str, (self.x, self.y, self.width, self.height)))


class CroppedSize(Size):
    """局部截图的坐标信息。按原样传回 image_size，自动转换为全屏坐标。"""

    region: Region
    full_size: Size


def _preview_size(full: Size, image: Image.Image, region: Region | None) -> Size:
    if region is not None:
        region.check(full)
        size = CroppedSize(
            width=image.width, height=image.height, region=region, full_size=full
        )
    else:
        size = Size(width=image.width, height=image.height)
    full.point(0, 0, size)
    return size


def screen_size(device: Device, display_info: str | None = None) -> Size:
    # wm size reports the natural orientation, even after rotation. Query the
    # current logical display instead. Filter on the device to avoid app data.
    if display_info is None:
        display_info = device.run(
            "exec-out", "dumpsys window displays | grep -oE 'cur=[0-9]+x[0-9]+'"
        ).decode("ascii", "replace")
    match = re.search(r"cur=(\d+)x(\d+)", display_info)
    if match:
        return Size(width=int(match[1]), height=int(match[2]))
    # Some OEMs omit cur=. The PNG header has the actual display dimensions.
    header = device.run("exec-out", "screencap -p | head -c 24")
    if len(header) < 24 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AndroidError("无法确定当前屏幕尺寸，请确认手机已解锁且 USB 连接稳定。")
    return Size(
        width=int.from_bytes(header[16:20], "big"),
        height=int.from_bytes(header[20:24], "big"),
    )


def jpeg_preview(
    raw: bytes, max_edge: int, region: Region | None = None
) -> tuple[Size, Size, bytes]:
    return _decode_preview(raw, max_edge, region, "jpeg")


def _decode_preview(raw: bytes, max_edge: int, region: Region | None, fmt: str):
    match = re.search(rb"SCREEN_SIZE:(\d+)x(\d+)\r?\n", raw)
    tail = b"\xff\xd9" if fmt == "jpeg" else b"IEND\xae\x42\x60\x82"
    if not match or not raw.endswith(tail):
        raise Disconnected(
            "截图数据不完整。请检查 USB 连接，可尝试 max_edge=320 或 format=png。"
        )
    original = Size(width=int(match[1]), height=int(match[2]))
    data = raw[match.end() :]
    try:
        with Image.open(io.BytesIO(data), formats=[fmt.upper()]) as image:
            if max(image.size) > max_edge:
                raise AndroidError("预览尺寸超出请求范围。")
            preview = _preview_size(original, image, region)
            image.load()
            return original, preview, data
    except (OSError, ValueError, Image.DecompressionBombError):
        raise AndroidError("无法解码预览图，请重新截图。") from None


def screenshot(
    device: Device, max_edge: int, fmt: str, region: Region | None = None
) -> tuple[Size, Size, bytes]:
    args = region.arguments() if region else []
    with sessions.attached(device, observe=True) as channel:
        if channel:
            if fmt == "jpeg":
                raw = channel.request("preview", str(max_edge), *args)
            else:
                raw = channel.request("png", str(max_edge), *args, timeout=25)
            return _decode_preview(raw, max_edge, region, fmt)
    if fmt == "jpeg":
        raw = device.bridge("preview", str(max_edge), *args)
        if b"FOCUSED_TEXT:INVALID_REGION" in raw:
            raise AndroidError("截图区域超出屏幕，请核对手机原始像素尺寸。")
        if b"FOCUSED_TEXT:UNAVAILABLE" not in raw:
            return jpeg_preview(raw, max_edge, region)
    # Outside a persistent session, PNG mode needs no Android helper.
    raw = device.run("exec-out", "screencap", "-p", timeout=20)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n") or not raw.endswith(
        b"IEND\xae\x42\x60\x82"
    ):
        raise Disconnected("截图数据不完整，请检查 USB 连接或屏幕保护限制。")
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as image:
            if image.width * image.height > 32_000_000:
                raise AndroidError("截图尺寸过大。")
            original = Size(width=image.width, height=image.height)
            if region:
                region.check(original)
                image = image.crop(
                    (
                        region.x,
                        region.y,
                        region.x + region.width,
                        region.y + region.height,
                    )
                )
            image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            preview = _preview_size(original, image, region)
            buf = io.BytesIO()
            image.convert("RGB").save(buf, format=fmt, quality=90)
            return original, preview, buf.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise AndroidError("无法解码手机截图，请检查 USB 连接。") from None


class Selector(BaseModel):
    """All specified attributes must refer to the same node."""

    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, min_length=1, max_length=512)
    description: str | None = Field(default=None, min_length=1, max_length=512)
    resource_id: str | None = Field(default=None, min_length=1, max_length=512)
    class_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="控件短类名，例如 EditText。",
    )
    clickable: bool | None = None
    focused: bool | None = None
    checked: bool | None = None
    contains: bool = Field(
        default=False, description="仅对文字和描述启用子串匹配，ID 始终精确匹配。"
    )

    def check(self) -> None:
        if not any(
            v is not None for k, v in self.model_dump().items() if k != "contains"
        ):
            raise AndroidError("selector 至少要提供一个控件属性。")

    def matches(self, node: "Node") -> bool:
        if self.class_name is not None and self.class_name != node.class_name:
            return False
        for key in ("clickable", "focused", "checked"):
            wanted = getattr(self, key)
            if wanted is not None and (key in node.flags) != wanted:
                return False
        if self.checked is False and "checkable" not in node.flags:
            return False
        if self.resource_id is not None and self.resource_id != node.resource_id:
            return False
        for wanted, value in (
            (self.text, node.text),
            (self.description, node.description),
        ):
            if wanted is not None and not (
                wanted in value if self.contains else wanted == value
            ):
                return False
        return True


@dataclass
class Node:
    text: str
    description: str
    resource_id: str
    class_name: str
    bounds: tuple[int, int, int, int]
    flags: list[str]

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.bounds
        return (left + right) // 2, (top + bottom) // 2

    def summary(self) -> dict:
        result = {
            "class": self.class_name,
            "bounds": list(self.bounds),
            "center": list(self.center),
        }
        for name in ("text", "description", "resource_id", "flags"):
            value = getattr(self, name)
            if value:
                result[name] = value[:240]
        return result


@dataclass
class UI:
    package: str
    rotation: int
    nodes: list[Node]

    def summary(self, selector: Selector | None, offset: int, limit: int) -> dict:
        nodes = [n for n in self.nodes if not selector or selector.matches(n)]
        return {
            "package": self.package,
            "rotation": self.rotation,
            "total": len(nodes),
            "offset": offset,
            "has_more": len(nodes) > offset + limit,
            "nodes": [n.summary() for n in nodes[offset : offset + limit]],
        }


def tappable(matches: list[Node], index: int | None) -> Node:
    if not matches:
        raise AndroidError("当前屏幕没有匹配控件，请用 read_ui 或 screenshot 核对。")
    if index is None and len(matches) != 1:
        raise AndroidError(
            f"有 {len(matches)} 个匹配控件，请缩小筛选范围或指定 index。"
        )
    if index is not None and index >= len(matches):
        raise AndroidError(f"index 超出范围，匹配项共 {len(matches)} 个。")
    node = matches[index or 0]
    if "disabled" in node.flags:
        raise AndroidError("目标控件已禁用。")
    return node


def parse_ui(raw: bytes) -> UI:
    start, end = raw.find(b"<hierarchy"), raw.rfind(b"</hierarchy>")
    if start < 0 or end < start:
        if not raw or start >= 0:
            raise Disconnected(f"控件树数据不完整。{DISCONNECTED}")
        raise AndroidError("当前界面没有可用控件树，请等待动画结束或改用 screenshot。")
    try:
        root = ET.fromstring(raw[start : end + len(b"</hierarchy>")])
        rotation = int(root.get("rotation", "0"))
    except (ET.ParseError, ValueError):
        raise AndroidError("无法解析控件树，请重新读取或使用截图。") from None

    package = ""
    nodes = []
    for element in root.iter("node"):
        attr = element.attrib
        package = package or attr.get("package", "")
        match = re.fullmatch(
            r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", attr.get("bounds", "")
        )
        if not match or attr.get("visible-to-user") == "false":
            continue
        left, top, right, bottom = map(int, match.groups())
        left, top = max(left, 0), max(top, 0)
        if left >= right or top >= bottom:
            continue
        private = attr.get("password") == "true"
        flags = [
            key
            for key in (
                "clickable",
                "long-clickable",
                "scrollable",
                "focused",
                "checked",
                "checkable",
                "selected",
                "password",
                "editable",
            )
            if attr.get(key) == "true"
        ]
        if attr.get("enabled") == "false":
            flags.append("disabled")
        node = Node(
            "" if private else attr.get("text", ""),
            "" if private else attr.get("content-desc", ""),
            attr.get("resource-id", ""),
            attr.get("class", "").split(".")[-1],
            (left, top, right, bottom),
            flags,
        )
        if (
            node.text
            or node.description
            or node.resource_id
            or flags
            or node.class_name == "EditText"
        ):
            nodes.append(node)
    return UI(package, rotation, nodes)


# Avoid overwriting /sdcard/window_dump.xml, and clean up even if cat fails.
_DUMP = (
    "umask 077; f=/data/local/tmp/android-usb-$$.xml; "
    "trap 'rm -f \"$f\"' EXIT HUP INT TERM; "
    'uiautomator dump "$f" >/dev/null && exec 3< "$f" && rm -f "$f" && '
    "if command -v gzip >/dev/null; then gzip -c <&3; else cat <&3; fi"
)


def read_ui(
    device: Device, timeout: float = 15, *, channel: sessions.Channel | None = None
) -> UI:
    if channel:
        return _decode_ui(channel.request("ui", timeout=timeout))
    with sessions.attached(device, observe=True) as active:
        if active:
            return _decode_ui(active.request("ui", timeout=timeout))
    return _decode_ui(device.run("exec-out", _DUMP, timeout=timeout))


def _decode_ui(raw: bytes) -> UI:
    limit = 8 * 1024 * 1024
    if raw.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                raw = compressed.read(limit + 1)
        except (OSError, EOFError, zlib.error):
            raise Disconnected(f"控件树传输不完整。{DISCONNECTED}") from None
    if len(raw) > limit:
        raise AndroidError("界面过于复杂，请用 screenshot 查看。")
    return parse_ui(raw)


def find_nodes(
    device: Device,
    selector: Selector,
    timeout: float,
    *,
    gone: bool = False,
    channel: sessions.Channel | None = None,
    expected_package: str | None = None,
) -> tuple[UI, list[Node]]:
    selector.check()
    deadline = time.monotonic() + timeout
    last = None
    while True:
        sessions.check_stop()
        remaining = deadline - time.monotonic()
        try:
            ui = read_ui(
                device,
                timeout=min(15, max(remaining, 0.1)) if timeout else 15,
                channel=channel,
            )
        except AdbTimeout:
            if last is not None and remaining <= 15:
                return last
            raise
        if expected_package is not None and ui.package != expected_package:
            raise AndroidError("查找控件期间前台应用已变化或无法识别，已停止。")
        matches = [node for node in ui.nodes if selector.matches(node)]
        remaining = deadline - time.monotonic()
        if bool(matches) != gone or remaining <= 0.1:
            return ui, matches
        last = ui, matches
        sessions.pause(min(150 if channel else 300, int(remaining * 500)))
