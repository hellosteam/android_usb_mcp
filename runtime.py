"""Resolve the project-local scrcpy distribution. Ordinary startup is offline."""

import argparse
import hashlib
import io
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "5.1"
DIST = f"scrcpy-win64-v{VERSION}"
ARCHIVE = ROOT / "vendor" / f"{DIST}.zip"
URL = f"https://github.com/Genymobile/scrcpy/releases/download/v{VERSION}/{DIST}.zip"
SHA256 = "c605b06a5875f54dcceecc499dcee0eca0e3102ecfacf738660c12dbcbdc78d4"


@dataclass(frozen=True)
class Runtime:
    adb: Path
    scrcpy: Path
    server: Path | None = None


def verify(data: bytes) -> None:
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise RuntimeError(
            "scrcpy 压缩包 SHA-256 校验失败，请运行 python runtime.py --download。"
        )


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temp = Path(staging) / path.name
        temp.write_bytes(data)
        try:
            temp.replace(path)
        except PermissionError:
            # Another MCP instance may already be using the same executable.
            if not path.is_file() or path.read_bytes() != data:
                raise


def unpack(archive: Path, dest: Path) -> Runtime:
    if not archive.is_file():
        raise RuntimeError(
            "缺少内置 scrcpy 压缩包，请运行 python runtime.py --download。"
        )
    data = archive.read_bytes()
    verify(data)
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        for member in bundle.infolist():
            name = Path(member.filename).name
            if member.is_dir() or member.filename != f"{DIST}/{name}":
                continue
            content = bundle.read(member)
            path = dest / name
            if not path.is_file() or path.read_bytes() != content:
                write_atomic(path, content)
    return Runtime(dest / "adb.exe", dest / "scrcpy.exe", dest / "scrcpy-server")


@cache
def runtime() -> Runtime:
    if sys.platform == "win32":
        return unpack(ARCHIVE, ROOT / ".runtime" / DIST)
    # On other systems use the native distribution's matching server binary.
    adb, scrcpy = shutil.which("adb"), shutil.which("scrcpy")
    if not adb or not scrcpy:
        raise RuntimeError(
            "项目内置 Windows x64 工具。其他系统需要在 PATH 中提供 adb 和 scrcpy。"
        )
    return Runtime(Path(adb), Path(scrcpy))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="校验并解压项目内置的 scrcpy 和 ADB。")
    parser.add_argument(
        "--download", action="store_true", help="从官方发行页恢复压缩包"
    )
    if parser.parse_args().download:
        with urllib.request.urlopen(URL, timeout=90) as response:
            data = response.read(16 * 1024 * 1024)
        verify(data)
        write_atomic(ARCHIVE, data)
    print(runtime())
