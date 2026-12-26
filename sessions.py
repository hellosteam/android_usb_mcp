"""Persistent, serial-pinned USB sessions. Each pipe has only one in-flight request."""

import base64
import binascii
import subprocess
import threading
import time
from contextlib import contextmanager, suppress
from queue import Empty, Queue

import anyio

import adb
from adb import (
    DISCONNECTED,
    NO_WINDOW,
    AdbTimeout,
    AndroidError,
    Device,
    Disconnected,
    local_env,
    prepare_bridge,
)
from runtime import runtime

ERRORS = {
    "UNAVAILABLE": "手机无法启动控制会话，请检查系统版本、其他自动化服务和 USB 调试权限。",
    "NO_UI": "当前界面无法获取控件，请使用截图。",
    "CAPTURE_FAILED": "无法截取当前界面。",
    "APP_CHANGED": "前台应用已变化或无法核实，已停止操作。请重新读取界面。",
    "RESIZED": "屏幕尺寸已变化，已停止操作。请重新截图。",
    "LOCKED": "手机已锁定，请先在手机上解锁。",
    "NO_FOCUS": "没有聚焦的可编辑控件。",
    "PASSWORD": "密码框请由用户在手机上输入。",
    "SELECTION": "无法识别当前选区。",
    "REFUSED": "手机拒绝输入，请检查控件状态和 USB 调试（安全设置）。",
    "DENIED": "手机拒绝了操作，请检查 USB 调试权限。",
    "FAILED": "手机端执行失败，请重新读取界面确认状态。",
    "INVALID": "手机端收到无效操作。",
    "INVALID_REGION": "截图区域超出屏幕，请核对手机原始像素尺寸。",
}
_pool: dict[str, "Session"] = {}
_pool_lock = threading.RLock()
cancelled = threading.Event()
_maintenance = threading.local()
MAX_LINE = 16 * 1024 * 1024
HEARTBEAT_SECONDS = 15
HEARTBEAT_TIMEOUT = 4
WATCHDOG_SECONDS = 90
RETRY_LIMIT_SECONDS = 15
OBSERVE_FIRST = "USB 会话已恢复。请先用 screenshot 或 read_ui 核对当前界面，再决定下一步。不要重放之前的输入。"


class UncertainInput(AndroidError):
    """The device could have accepted part of a gesture before refusing it."""


def check_stop() -> None:
    # A background heartbeat has its own shutdown signal. Stopping an action
    # on one phone must not terminate other phones' maintenance threads.
    stop = getattr(_maintenance, "stop", None)
    if stop is not None:
        if stop.is_set():
            raise AndroidError("控制会话已关闭。")
        return
    try:
        anyio.from_thread.check_cancelled()
    except RuntimeError:
        # Also usable directly, outside an AnyIO worker thread.
        pass
    except BaseException:
        cancelled.set()
        raise
    if cancelled.is_set():
        raise AndroidError("已请求停止，未继续执行后续步骤。")


def pause(milliseconds: int) -> None:
    end = time.monotonic() + milliseconds / 1000
    while True:
        check_stop()
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        cancelled.wait(min(remaining, 0.05))


class Channel:
    """One ADB shell, one in-flight operation, and no buffered future inputs."""

    def __init__(self, device: Device):
        check_stop()
        self.device = device
        self.closed = False
        self.uncertain_input = False
        self.last_response = time.monotonic()
        script, payload = prepare_bridge("ControlSession")
        self.process = subprocess.Popen(
            [str(runtime().adb), "-t", str(device.transport_id), "shell", "-T", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=local_env(),
            creationflags=NO_WINDOW,
        )
        try:
            self._exchange(payload, b"READY", 12)
        except BaseException:
            self.close()
            raise

    @property
    def alive(self) -> bool:
        return not self.closed and self.process.poll() is None

    def _exchange(self, data: bytes, expected: bytes, timeout: float) -> bytes:
        check_stop()
        if not self.alive:
            self.close()
            raise Disconnected(DISCONNECTED)
        proc = self.process
        stop = getattr(_maintenance, "stop", cancelled)
        response: Queue[bytes] = Queue(maxsize=1)

        def transfer() -> None:
            line = b""
            try:
                if stop.is_set():
                    response.put(b"")
                    return
                proc.stdin.write(data)
                proc.stdin.flush()
                # Ignore startup notices from OEM app_process builds.
                for _ in range(8):
                    # A 2400 x 2400 lossless preview can exceed 16 MiB in Base64.
                    line = proc.stdout.readline(
                        MAX_LINE * 2 if data.startswith(b"png ") else MAX_LINE
                    )
                    if not line or line.startswith(b"ARM "):
                        break
            except (OSError, ValueError):
                line = b""
            response.put(line)

        # On Windows an anonymous pipe cannot be passed to select(). Keep both
        # writes and reads interruptible even when the cable is unplugged.
        threading.Thread(target=transfer, daemon=True).start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                check_stop()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AdbTimeout("USB 控制会话超时，请重新读取屏幕确认最后一步。")
                try:
                    line = response.get(timeout=min(0.05, remaining))
                    break
                except Empty:
                    continue
            if not line.startswith(b"ARM ") or not line.endswith(b"\n"):
                raise Disconnected(DISCONNECTED)
            status, _, encoded = line[4:].strip().partition(b" ")
            if status != expected:
                message = ERRORS.get(status.decode("ascii", "replace"))
                if message and expected == b"OK":
                    if data.startswith(b"input ") and status in (
                        b"REFUSED",
                        b"FAILED",
                        b"DENIED",
                    ):
                        raise UncertainInput(message)
                    raise AndroidError(message)
                self.close()
                if data.startswith(b"input "):
                    raise UncertainInput("输入结果未知，请重新查看界面。")
                raise AndroidError(message or "手机端响应无效。")
            try:
                decoded = base64.b64decode(encoded, validate=True)
                if data.startswith(b"input ") and decoded:
                    raise Disconnected(DISCONNECTED)
                return decoded
            except binascii.Error:
                raise Disconnected(DISCONNECTED) from None
        except (Disconnected, AdbTimeout):
            self.close()
            raise
        finally:
            if stop.is_set():
                self.close()

    def request(self, *args: str, timeout: float = 12) -> bytes:
        check_stop()
        data = " ".join(args).encode("ascii")
        if b"\n" in data or b"\r" in data or len(data) > 65536:
            raise AndroidError("控制请求不合法或过长。")
        try:
            response = self._exchange(data + b"\n", b"OK", timeout)
        except UncertainInput:
            self.uncertain_input = True
            raise
        except (Disconnected, AdbTimeout) as exc:
            if data.startswith(b"input "):
                self.uncertain_input = True
                raise UncertainInput(
                    "USB 控制中断，最后一次输入可能已执行。请先核对界面，不要重放。"
                ) from exc
            raise
        self.last_response = time.monotonic()
        return response

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        proc = self.process

        def signal_stop() -> None:
            with suppress(OSError, ValueError):
                proc.stdin.write(b"close\n")
                proc.stdin.flush()
                proc.stdin.close()

        if proc.poll() is None:
            threading.Thread(target=signal_stop, daemon=True).start()
            try:
                proc.wait(timeout=1.2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        for pipe in (proc.stdin, proc.stdout):
            with suppress(OSError, ValueError):
                pipe.close()


class Session:
    """Own the intent to stay connected, even when a particular USB pipe dies."""

    def __init__(self, device: Device, heartbeat_seconds: int):
        self.serial = device.serial
        self.heartbeat_seconds = heartbeat_seconds
        self._io = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(
            target=self._monitor, name="AndroidUSB-keepalive", daemon=True
        )
        self.channel: Channel | None = Channel(device)
        self.last_response = time.monotonic()
        self.last_error: str | None = None
        self.last_disconnect: str | None = None
        self.last_heartbeat_ms: float | None = None
        self.next_retry = 0.0
        self.failures = 0
        self.reconnects = 0
        self.heartbeats = 0
        self.needs_observation = False

    def run(self) -> None:
        self._thread.start()

    def _failed(self, reason: str) -> None:
        """Called with _io held. Never keep or enqueue an old input for later."""
        old, self.channel = self.channel, None
        self.needs_observation = True
        self.last_error = reason
        delay = min(2 ** min(self.failures, 4), RETRY_LIMIT_SECONDS)
        self.failures += 1
        self.next_retry = time.monotonic() + delay
        if old is not None:
            self.last_disconnect = reason
            self.last_heartbeat_ms = None
            old.close()
        self._wake.set()

    def _restore(self, device: Device) -> None:
        if (
            device.serial != self.serial
            or device.state != "device"
            or self._stop.is_set()
        ):
            raise Disconnected(DISCONNECTED)
        check_stop()
        channel = Channel(device)
        try:
            check_stop()
            # ADB can restart and recycle a transport ID during the handshake.
            # Verify the mapping again before publishing this pipe to callers.
            if (
                self._stop.is_set()
                or adb.select(self.serial).transport_id != device.transport_id
            ):
                raise Disconnected(DISCONNECTED)
        except BaseException:
            channel.close()
            raise
        self.channel = channel
        self.reconnects += 1
        self.needs_observation = True
        self.last_response = time.monotonic()
        self.next_retry = 0.0
        self.last_error = None
        # Only a real reply after READY clears backoff for a flapping device.

    def _ack(self, when: float) -> None:
        self.last_response = when
        self.failures = 0

    def _tick(self) -> float:
        """One maintenance pass. Skip a busy pipe rather than queuing a ping."""
        if not self._io.acquire(blocking=False):
            return 0.25
        try:
            if self._stop.is_set():
                return 1
            channel = self.channel
            now = time.monotonic()
            if channel is not None:
                if not channel.alive:
                    self._failed("控制进程已退出。")
                elif now - self.last_response >= self.heartbeat_seconds:
                    try:
                        reply = channel.request("ping", timeout=HEARTBEAT_TIMEOUT)
                        if reply != b"PONG":
                            raise Disconnected("心跳响应无效。")
                        self.heartbeats += 1
                        received = time.monotonic()
                        self.last_heartbeat_ms = round(1000 * (received - now), 2)
                        self._ack(received)
                    except (RuntimeError, OSError, subprocess.SubprocessError):
                        self._failed("USB 心跳未获确认。")
                return 1
            if self.next_retry > now:
                return self.next_retry - now
        finally:
            self._io.release()

        # An offline ADB server may block for several seconds. Do not block
        # session_status or stop_session while asking for a fresh transport ID.
        try:
            device = adb.select(self.serial)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            with self._io:
                if not self._stop.is_set() and self.channel is None:
                    self._failed(
                        str(exc)
                        if isinstance(exc, AndroidError)
                        else "无法查询 USB 设备。"
                    )
            return 1
        with self._io:
            if not self._stop.is_set() and self.channel is None:
                try:
                    self._restore(device)
                except (RuntimeError, OSError, subprocess.SubprocessError):
                    self._failed("重新建立 USB 控制通道失败。")
        return 1

    def _monitor(self) -> None:
        _maintenance.stop = self._stop
        while not self._stop.is_set():
            self._wake.clear()
            delay = self._tick()
            if not self._stop.is_set():
                self._wake.wait(delay)

    def check_transport(self, device: Device | None) -> None:
        with self._io:
            ch = self.channel
            if ch and (
                device is None
                or not ch.alive
                or ch.device.transport_id != device.transport_id
            ):
                self._failed("USB 传输标识已变化或旧通道已关闭。")

    def require_ready(self) -> None:
        with self._io:
            if self.channel is None:
                raise AndroidError("控制通道已断开，正在自动重连。请先重新读取界面。")
            if self.needs_observation:
                raise AndroidError(OBSERVE_FIRST)

    @contextmanager
    def use(self, device: Device, *, write: bool, observe: bool):
        # Hold the same lease throughout a gesture batch, including its pauses.
        # A background reconnect cannot switch the destination between steps.
        with self._io:
            check_stop()
            if self._stop.is_set():
                raise AndroidError("控制会话已关闭。")
            self.check_transport(device)
            if write:
                self.require_ready()
            if self.channel is None:
                # An explicit read can expedite recovery without waiting for backoff.
                fresh = adb.select(self.serial)
                if fresh.transport_id != device.transport_id:
                    raise Disconnected(DISCONNECTED)
                try:
                    self._restore(fresh)
                except (RuntimeError, OSError, subprocess.SubprocessError):
                    self._failed("重新建立 USB 控制通道失败。")
                    raise
            ch = self.channel
            assert ch is not None
            try:
                yield ch
            except (AdbTimeout, Disconnected):
                if self.channel is ch:
                    self._failed("USB 请求超时或传输中断。")
                raise
            except UncertainInput:
                self.needs_observation = True
                raise
            else:
                if self.channel is ch and ch.alive and observe:
                    self.needs_observation = False
                    ch.uncertain_input = False
            finally:
                if self.channel is ch and not ch.alive:
                    self._failed("控制通道已关闭。")
                elif self.channel is ch:
                    if ch.uncertain_input:
                        self.needs_observation = True
                    # Only a reply on the managed pipe resets the heartbeat
                    # deadline. A different ADB command cannot keep it alive.
                    if ch.last_response > self.last_response:
                        self._ack(ch.last_response)

    def details(self) -> dict:
        with self._io:
            ch = self.channel
            if ch and not ch.alive:
                self._failed("控制进程已退出。")
                ch = None
            now = time.monotonic()
            return {
                "serial": self.serial,
                "state": "connected" if ch else "reconnecting",
                "transport_id": ch.device.transport_id if ch else None,
                "heartbeat_seconds": self.heartbeat_seconds,
                "heartbeat_count": self.heartbeats,
                "last_heartbeat_ms": self.last_heartbeat_ms,
                "last_disconnect": self.last_disconnect,
                "reconnect_count": self.reconnects,
                "last_response_age_seconds": round(max(0, now - self.last_response), 2),
                "retry_in_seconds": None
                if ch
                else round(max(0, self.next_retry - now), 2),
                "requires_observation": self.needs_observation,
                "last_error": self.last_error,
            }

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        with self._io:
            if self.channel is not None:
                self.channel.close()
                self.channel = None
        if self._thread.is_alive():
            self._thread.join(timeout=1)


def select(serial: str | None, *, write: bool = False) -> Device:
    """Never silently switch to another phone when the original is unplugged."""
    with _pool_lock:
        if serial is None and _pool:
            if len(_pool) != 1:
                raise AndroidError("存在多个控制会话，请指定 serial。")
            serial = next(iter(_pool))
        session = _pool.get(serial)
    try:
        device = adb.select(serial)
    except AndroidError:
        if session:
            session.check_transport(None)
        raise
    if session:
        session.check_transport(device)
        if write:
            session.require_ready()
    return device


def start(device: Device, heartbeat_seconds: int = HEARTBEAT_SECONDS) -> dict:
    if not 5 <= heartbeat_seconds <= 60:
        raise AndroidError("心跳间隔必须在 5 到 60 秒之间。")
    with _pool_lock:
        session = _pool.get(device.serial)
        already_running = session is not None
        if session is None:
            session = Session(device, heartbeat_seconds)
            try:
                session.run()
                _pool[device.serial] = session
            except BaseException:
                session.close()
                raise
        else:
            # Repeated start is idempotent. When the original phone is back,
            # allow the user to connect now instead of waiting for the timer.
            with session.use(device, write=False, observe=False):
                session.heartbeat_seconds = heartbeat_seconds
                session._wake.set()
        return {
            **session.details(),
            "already_running": already_running,
            "auto_reconnect": True,
            "idle_timeout_seconds": None,
            "device_watchdog_seconds": WATCHDOG_SECONDS,
        }


def status() -> dict:
    with _pool_lock:
        items = [s.details() for s in _pool.values()]
    return {
        "serials": [s["serial"] for s in items if s["state"] == "connected"],
        "sessions": items,
    }


def stop(serial: str | None) -> dict:
    with _pool_lock:
        if serial is None:
            if len(_pool) > 1:
                raise AndroidError("存在多个会话，请指定 serial。")
            serial = next(iter(_pool), None)
        session = _pool.pop(serial, None)
        if session:
            session.close()
    return {"serial": serial, "stopped": session is not None}


def close_all() -> None:
    with _pool_lock:
        for serial in list(_pool):
            stop(serial)


@contextmanager
def attached(device: Device, *, write: bool = False, observe: bool = False):
    """Only unmanaged phones may fall back to the original one-shot tools."""
    with _pool_lock:
        session = _pool.get(device.serial)
    if session is None:
        yield None
    else:
        with session.use(device, write=write, observe=observe) as channel:
            yield channel


@contextmanager
def borrow(device: Device, *, write: bool = False, observe: bool = False):
    with attached(device, write=write, observe=observe) as channel:
        if channel:
            yield channel
        else:
            channel = Channel(device)
            try:
                yield channel
            finally:
                channel.close()
