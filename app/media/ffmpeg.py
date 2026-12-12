"""ffmpeg 媒体层：低延迟拉流、硬件解码与子进程封装。

设计目标：
  * 实时流优先用 ffmpeg 解码（可硬件加速），OpenCV 仅作为回退与一次性尺寸探测；
  * 通过 `-vf fps=N` 在解码侧完成抽帧，Python 不再读取并丢弃多余帧；
  * 帧数据以 `bgr24` 原始字节经管道传入，避免 RTSP → JPEG → base64 → 解码的往返损耗；
  * 子进程 stderr 独立排空，任何失败都能拿到可读的错误回溯。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.config import settings

if TYPE_CHECKING:
    import numpy as np

from ..core.options import NO_HWACCEL, validate_hwaccel

_WINDOWS = sys.platform == "win32"
_LIVE_PREFIXES = ("rtsp://", "rtsps://", "http://", "https://", "udp://", "rtmp://")

# 进程级缓存: 避免每次重连都额外开一路摄像头/重复踩硬件解码的坑
_PROBE_CACHE_TTL = 600.0
_HWACCEL_RETRY_TTL = 600.0
_size_cache: dict[str, tuple[float, tuple[int, int]]] = {}
_hwaccel_failures: dict[tuple[str, str], float] = {}
_cache_lock = threading.Lock()


def clear_caches() -> None:
    """清空尺寸探测与硬解失败缓存 (测试/配置热更新用)."""
    with _cache_lock:
        _size_cache.clear()
        _hwaccel_failures.clear()


def _looks_like_hwaccel_failure(text: str) -> bool:
    """判断 stderr 是否指向设备级硬解不可用, 避免把编码/分辨率问题误记成硬解失败."""
    lowered = (text or "").lower()
    # 这些是编码档次/分辨率级失败, 换一路流可能就恢复, 不应长期拉黑硬解
    per_stream = (
        "unsupported profile",
        "unsupported codec",
        "codec not supported",
        "profile not supported",
        "hw surface",
        "decode_slice_header",
        "invalid data",
        "error while decoding",
    )
    if any(word in lowered for word in per_stream):
        return False
    # 不用裸 "hwaccel": 编解码/档次错误也会带该词, 误判会把硬解拉黑 10 分钟,
    # 这里只保留明确指向设备级失败的复合短语
    keywords = (
        "no capable devices",
        "cannot load",
        "failed to initialise",
        "failed to initialize",
        "hwaccel not supported",
        "hwaccel initialization",
        "hwaccel init",
        "no hwaccel",
        "cuda",
        "vaapi",
        "qsv",
        "d3d11",
        "dxva",
        "videotoolbox",
        "device not found",
        "no device",
    )
    return any(word in lowered for word in keywords)


def _hwaccel_recently_failed(binary: str | None, hwaccel: str) -> bool:
    with _cache_lock:
        expiry = _hwaccel_failures.get((binary or "", hwaccel), 0.0)
    return expiry > time.monotonic()


def _remember_hwaccel_failure(binary: str | None, hwaccel: str, ttl: float) -> None:
    if ttl <= 0:
        return
    with _cache_lock:
        _hwaccel_failures[(binary or "", hwaccel)] = time.monotonic() + ttl


def popen_kwargs() -> dict:
    if _WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


@lru_cache(maxsize=8)
def find_ffmpeg(explicit: str | None = None) -> str:
    """按优先级查找 ffmpeg：显式配置 > FFMPEG_BINARY > imageio-ffmpeg 自带 > PATH。"""
    candidates: list[str] = []
    if explicit:
        candidates.append(str(explicit))
    env = os.environ.get("FFMPEG_BINARY")
    if env:
        candidates.append(env)
    try:
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    system = shutil.which("ffmpeg")
    if system:
        candidates.append(system)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
    raise RuntimeError("未找到 ffmpeg：请安装 ffmpeg、设置 FFMPEG_BINARY，或安装 imageio-ffmpeg")


def is_live_url(url: str) -> bool:
    return url.lower().startswith(_LIVE_PREFIXES)


@dataclass(frozen=True)
class CaptureSpec:
    url: str
    width: int
    height: int
    target_fps: float = 2.0
    loop: bool = True
    hwaccel: str = "auto"
    transport: str = "tcp"
    low_latency: bool = True
    binary: str | None = None
    io_timeout_ms: int = 5000
    # 解码线程: 0=按源分辨率自动(<=1080p 用 1, 更大用 2)
    decode_threads: int = 0
    # 探测到的源最长边(缩放前), 仅用于决定解码线程数; 0=未知
    source_max_dim: int = 0


def resolve_decode_threads(spec: CaptureSpec) -> int:
    """源越大, 单线程越容易读不动管道; 1080p 及以下保持单线程以压低延迟."""
    if spec.decode_threads > 0:
        return spec.decode_threads
    return 1 if spec.source_max_dim <= 1920 else 2


def build_capture_cmd(spec: CaptureSpec) -> list[str]:
    hwaccel = validate_hwaccel(spec.hwaccel)
    exe = find_ffmpeg(spec.binary)
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin"]
    live = is_live_url(spec.url)

    if live:
        if spec.low_latency:
            cmd += [
                # discardcorrupt: 坏包直接丢, 避免花屏沿参考帧扩散; nobuffer 关闭输入缓冲
                "-fflags",
                "nobuffer+discardcorrupt",
                "-flags",
                "low_delay",
                # 1MB 探测会把首帧拖慢；500KB 对主流 H.264 足够
                "-probesize",
                "500000",
                "-analyzeduration",
                "0",
            ]
        if spec.url.lower().startswith(("rtsp://", "rtsps://")):
            cmd += ["-rtsp_transport", spec.transport]
            if spec.io_timeout_ms > 0:
                # RTSP demuxer 与 I/O 都按微秒计; 网络冻结时让 ffmpeg 自己退出
                timeout_us = str(int(spec.io_timeout_ms) * 1000)
                cmd += ["-timeout", timeout_us, "-rw_timeout", timeout_us]
        if spec.low_latency:
            # 解码帧线程会增加延迟; 1080p 单线程足够, 4K 需要更多线程才读得动管道.
            # 多线程时改用 slice 切片并行, 避免默认 frame threading 再多攒 N 帧延迟.
            threads = resolve_decode_threads(spec)
            cmd += ["-threads", str(threads)]
            if threads > 1:
                cmd += ["-thread_type", "slice"]
    else:
        # 本地文件模拟直播：循环 + 按原生帧率读取，避免 CPU 空转
        if spec.loop:
            cmd += ["-stream_loop", "-1", "-re"]

    if hwaccel and hwaccel not in NO_HWACCEL:
        cmd += ["-hwaccel", hwaccel]

    cmd += ["-i", spec.url, "-an", "-sn", "-dn"]
    filters: list[str] = []
    if spec.target_fps and spec.target_fps > 0:
        filters.append(f"fps={spec.target_fps:.6f}")
    # 强制输出尺寸与探测尺寸一致：rawvideo 管道没有帧边界，
    # 分辨率中途变化时只有 scale 能保证每帧字节数固定、不会错位拼接。
    if spec.width > 0 and spec.height > 0:
        filters.append(f"scale={spec.width}:{spec.height}")
    if filters:
        if live and spec.low_latency:
            # 检测场景对缩放插值不敏感, 快速双线性比默认 bicubic 省 CPU
            cmd += ["-sws_flags", "fast_bilinear"]
        cmd += ["-vf", ",".join(filters)]
    cmd += ["-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    return cmd


@lru_cache(maxsize=8)
def find_ffprobe(explicit: str | None = None) -> str | None:
    """查找 ffprobe：显式配置 > FFPROBE_BINARY > ffmpeg 同目录 > PATH。

    返回 None 表示不可用。imageio-ffmpeg 只分发 ffmpeg、不附带 ffprobe，
    因此调用方必须允许降级到 OpenCV 探测。
    """
    candidates: list[str] = []
    if explicit:
        candidates.append(str(explicit))
    env = os.environ.get("FFPROBE_BINARY")
    if env:
        candidates.append(env)
    try:
        sibling = Path(find_ffmpeg()).parent / ("ffprobe.exe" if _WINDOWS else "ffprobe")
        candidates.append(str(sibling))
    except Exception:
        pass
    system = shutil.which("ffprobe")
    if system:
        candidates.append(system)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
    return None


def _parse_size_output(text: str) -> tuple[int, int] | None:
    """解析 ffprobe 的尺寸输出，兼容 `1280x720` / `1280,720` 两种分隔符。"""
    for line in reversed([row.strip() for row in text.splitlines() if row.strip()]):
        for sep in ("x", ","):
            parts = line.split(sep)
            if len(parts) < 2:
                continue
            try:
                width, height = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            if width > 0 and height > 0:
                return width, height
    return None


def probe_size_ffprobe(
    url: str, *, timeout_ms: int = 3000, binary: str | None = None
) -> tuple[int, int] | None:
    """用 ffprobe 读单路流的宽高；不可用/超时/解析失败一律返回 None。

    只读容器与流信息、不解码，因此比 OpenCV 额外打开一路会话代价低；
    拿不到结果时由 `probe_capture_size` 降级回 OpenCV。
    """
    if timeout_ms <= 0:
        return None
    probe = find_ffprobe(binary)
    if probe is None:
        return None

    cmd = [
        probe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=p=0:s=x",
    ]
    if url.lower().startswith(("rtsp://", "rtsps://")):
        cmd += ["-rtsp_transport", settings.rtsp_transport]
    if is_live_url(url):
        cmd += ["-rw_timeout", str(int(max(timeout_ms, 1)) * 1000)]
    cmd.append(url)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=max(0.2, timeout_ms / 1000.0),
            check=False,
            **popen_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return _parse_size_output(proc.stdout.decode("utf-8", "replace"))


def _remember_size(url: str, ttl: float, width: int, height: int) -> None:
    if ttl > 0:
        with _cache_lock:
            _size_cache[url] = (time.monotonic() + ttl, (width, height))


def probe_capture_size(
    url: str, *, ttl: float = _PROBE_CACHE_TTL, open_timeout_ms: int = 5000
) -> tuple[int, int]:
    """探测视频尺寸, 进程内按 URL 缓存, 避免每次重连都多占一路摄像头会话.

    顺序为 ffprobe（若可用）> OpenCV；探测失败不写缓存, 交给上层重连;
    分辨率确实变化时可清空缓存或等 TTL 过期.
    """
    if ttl > 0:
        with _cache_lock:
            hit = _size_cache.get(url)
        if hit is not None and hit[0] > time.monotonic():
            return hit[1]

    probed = probe_size_ffprobe(url, timeout_ms=settings.rtsp_probe_timeout_ms)
    if probed is not None:
        _remember_size(url, ttl, *probed)
        return probed

    import cv2

    if (
        is_live_url(url)
        and open_timeout_ms > 0
        and hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC")
    ):
        cap = cv2.VideoCapture(
            url,
            cv2.CAP_FFMPEG,
            [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(open_timeout_ms)],
        )
    else:
        cap = cv2.VideoCapture(url)
    if not cap.isOpened():
        raise RuntimeError(f"无法打开视频源：{url}")
    try:
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        cap.release()
    if width <= 0 or height <= 0:
        raise RuntimeError(f"无法解析视频尺寸：{url}")

    _remember_size(url, ttl, width, height)
    return width, height


class _ReadWatchdog:
    """单线程读超时看门狗: 每个 ffmpeg 进程一个, 避免每帧创建 Timer 线程."""

    def __init__(self, on_timeout: "Callable[[], None]") -> None:
        self._on_timeout = on_timeout
        self._cond = threading.Condition()
        self._deadline: float | None = None
        self._closed = False
        self._thread = threading.Thread(
            target=self._loop, name="ffmpeg-watchdog", daemon=True
        )
        self._thread.start()

    def arm(self, timeout: float) -> None:
        with self._cond:
            if self._closed:
                return
            self._deadline = time.monotonic() + timeout
            self._cond.notify()

    def disarm(self) -> None:
        with self._cond:
            self._deadline = None
            self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._deadline = None
            self._cond.notify()
        self._thread.join(timeout=1)

    def _loop(self) -> None:
        fired = False
        with self._cond:
            while not self._closed:
                if self._deadline is None:
                    self._cond.wait()
                    continue
                remaining = self._deadline - time.monotonic()
                if remaining > 0:
                    self._cond.wait(remaining)
                    continue
                self._deadline = None
                fired = True
                break
        if fired and not self._closed:
            self._on_timeout()


class FFmpegProcess:
    """带 stderr 排空、零拷贝读帧和超时终止的 ffmpeg 子进程。"""

    def __init__(self, cmd: list[str]) -> None:
        self.cmd = cmd
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            **popen_kwargs(),
        )
        self.timed_out = False
        self._stderr: deque[str] = deque(maxlen=40)
        self._drain = threading.Thread(target=self._drain_stderr, daemon=True)
        self._drain.start()
        self._watchdog = _ReadWatchdog(self._abort_on_timeout)

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self._stderr.append(line)

    def _abort_on_timeout(self) -> None:
        """读超时后杀掉子进程，让阻塞在 readinto 上的线程立刻返回。"""
        self.timed_out = True
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except Exception:
                pass

    def read_into(self, buffer: memoryview, *, timeout: float | None = None) -> int:
        assert self.proc.stdout is not None
        stream = self.proc.stdout
        if timeout and timeout > 0:
            self._watchdog.arm(timeout)
        try:
            total = 0
            while total < len(buffer):
                if hasattr(stream, "readinto"):
                    read = stream.readinto(buffer[total:])
                else:
                    chunk = stream.read(len(buffer) - total)
                    if not chunk:
                        break
                    buffer[total : total + len(chunk)] = chunk
                    read = len(chunk)
                if not read:
                    break
                total += read
            return total
        finally:
            if timeout and timeout > 0:
                self._watchdog.disarm()

    def poll(self) -> int | None:
        return self.proc.poll()

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr)

    def terminate(self) -> None:
        self._watchdog.close()
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except Exception:
            pass
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass


class FFmpegCapture:
    """ffmpeg 拉流源，对外保持 `read()` / `release()` 的简单接口。"""

    backend = "ffmpeg"

    def __init__(
        self,
        url: str,
        *,
        target_fps: float = 2.0,
        loop: bool = True,
        width: int = 0,
        height: int = 0,
        max_dim: int = 1280,
        hwaccel: str = "auto",
        transport: str = "tcp",
        low_latency: bool = True,
        binary: str | None = None,
        read_timeout: float | None = None,
        io_timeout_ms: int = 5000,
        open_timeout_ms: int = 5000,
        probe_ttl: float = _PROBE_CACHE_TTL,
        hwaccel_retry_ttl: float = _HWACCEL_RETRY_TTL,
        decode_threads: int = 0,
    ) -> None:
        # 源分辨率(缩放前)决定解码压力, 必须在按 max_dim 压缩之前记下来
        source_max_dim = max(width, height) if width > 0 and height > 0 else 0
        if width <= 0 or height <= 0:
            width, height = probe_capture_size(
                url, ttl=probe_ttl, open_timeout_ms=open_timeout_ms
            )
            source_max_dim = max(width, height)
            # 4K 源的 bgr24 单帧约 24MB; 端侧模型输入通常 640, 先等比压到上限
            if max_dim > 0 and max(width, height) > max_dim:
                scale = max_dim / max(width, height)
                width = max(2, int(round(width * scale)))
                height = max(2, int(round(height * scale)))
        self.width = int(width)
        self.height = int(height)
        self.frame_bytes = self.width * self.height * 3
        self.last_error: str | None = None
        self.fallback_reason: str | None = None
        self._fallback_done = False
        self._closed = False
        self._read_timeout_override = read_timeout if read_timeout and read_timeout > 0 else 0.0
        self._hwaccel_retry_ttl = hwaccel_retry_ttl

        requested = validate_hwaccel(hwaccel)
        if requested not in NO_HWACCEL and _hwaccel_recently_failed(binary, requested):
            requested = "none"
            self.fallback_reason = "该机器最近硬解失败，本次直接使用软解"

        self._spec = CaptureSpec(
            url=url,
            width=self.width,
            height=self.height,
            target_fps=target_fps,
            loop=loop,
            hwaccel=requested,
            transport=transport,
            low_latency=low_latency,
            binary=binary,
            io_timeout_ms=io_timeout_ms,
            decode_threads=decode_threads,
            source_max_dim=source_max_dim,
        )
        self._proc: FFmpegProcess | None = None
        self._frames = 0
        self.hwaccel = self._spec.hwaccel
        self._open()

    def _open(self) -> None:
        self._proc = FFmpegProcess(build_capture_cmd(self._spec))

    def _read_timeout(self) -> float:
        """单帧最长等待时间: 配置优先; 否则 3 个帧间隔, 5s~30s."""
        if self._read_timeout_override:
            return self._read_timeout_override
        interval = 3.0 / max(self._spec.target_fps, 0.1)
        return min(30.0, max(5.0, interval))

    def _failure_detail(self, read: int) -> str:
        assert self._proc is not None
        tail = self.stderr_tail or "无 stderr 输出"
        if self._proc.timed_out:
            return f"读取超时（{self._read_timeout():.1f}s 内未收到完整帧）：{tail}"
        code = self._proc.poll()
        if code is not None:
            return f"ffmpeg 已退出（code={code}）：{tail}"
        if 0 < read < self.frame_bytes:
            return f"帧数据不完整（{read}/{self.frame_bytes} 字节），已废弃该管道：{tail}"
        return f"ffmpeg 未返回帧：{tail}"

    def _switch_to_software(self) -> None:
        assert self._proc is not None
        if _looks_like_hwaccel_failure(self.stderr_tail):
            _remember_hwaccel_failure(
                self._spec.binary, self.hwaccel, self._hwaccel_retry_ttl
            )
        self.fallback_reason = "首帧硬解失败，已回退软解"
        self._proc.terminate()
        self.hwaccel = "none"
        self._spec = replace(self._spec, hwaccel="none")
        self._open()

    def read(self) -> np.ndarray | None:
        import numpy as np

        if self._proc is None or self._closed:
            return None
        frame = np.empty((self.height, self.width, 3), dtype=np.uint8)
        read = self._proc.read_into(memoryview(frame).cast("B"), timeout=self._read_timeout())
        if read == self.frame_bytes:
            self._frames += 1
            return frame

        self.last_error = self._failure_detail(read)
        # 首帧失败且启用了硬件解码：保留原始错误后回退软解一次
        if self._frames == 0 and not self._fallback_done and self.hwaccel not in NO_HWACCEL:
            self._fallback_done = True
            self._switch_to_software()
            frame = np.empty((self.height, self.width, 3), dtype=np.uint8)
            if self._proc.read_into(memoryview(frame).cast("B"), timeout=self._read_timeout()) == self.frame_bytes:
                self._frames += 1
                return frame
            self.last_error += f"；软解回退仍失败：{self.stderr_tail or '无 stderr 输出'}"

        # 半帧数据之后继续读只会错位，标记关闭，交给上层重连
        self._closed = True
        return None

    @property
    def read_timeout(self) -> float:
        return self._read_timeout()

    @property
    def stderr_tail(self) -> str:
        return self._proc.stderr_tail() if self._proc else ""

    def release(self) -> None:
        self._closed = True
        if self._proc is not None:
            self._proc.terminate()
            self._proc = None
