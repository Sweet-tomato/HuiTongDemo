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
from collections import deque
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np

_WINDOWS = sys.platform == "win32"
_LIVE_PREFIXES = ("rtsp://", "rtsps://", "http://", "https://", "udp://", "rtmp://")

# ffmpeg 的 -hwaccel 只接受固定枚举；任意字符串会让每次连接都失败
HWACCEL_CHOICES = frozenset(
    {
        "auto",
        "none",
        "cpu",
        "off",
        "cuda",
        "cuvid",
        "qsv",
        "vaapi",
        "d3d11va",
        "dxva2",
        "videotoolbox",
        "vulkan",
        "opencl",
        "drm",
    }
)
_NO_HWACCEL = frozenset({"none", "cpu", "off"})


def validate_hwaccel(value: str) -> str:
    """校验硬件解码器名称，返回规范化的小写值。"""
    normalized = (value or "").strip().lower()
    if normalized and normalized not in HWACCEL_CHOICES:
        choices = ", ".join(sorted(HWACCEL_CHOICES))
        raise ValueError(f"不支持的硬件解码器 {value!r}，可选：{choices}")
    return normalized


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


def build_capture_cmd(spec: CaptureSpec) -> list[str]:
    hwaccel = validate_hwaccel(spec.hwaccel)
    exe = find_ffmpeg(spec.binary)
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin"]
    live = is_live_url(spec.url)

    if live:
        if spec.low_latency:
            cmd += [
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                "-probesize",
                "1000000",
                "-analyzeduration",
                "0",
            ]
        if spec.url.lower().startswith(("rtsp://", "rtsps://")):
            cmd += ["-rtsp_transport", spec.transport]
    else:
        # 本地文件模拟直播：循环 + 按原生帧率读取，避免 CPU 空转
        if spec.loop:
            cmd += ["-stream_loop", "-1", "-re"]

    if hwaccel and hwaccel not in _NO_HWACCEL:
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
        cmd += ["-vf", ",".join(filters)]
    cmd += ["-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    return cmd


def probe_capture_size(url: str) -> tuple[int, int]:
    """用 OpenCV 做一次性尺寸探测（不参与正式解码）。

    实时流多一次连接，但只在建立连接/重连时发生；比起猜错分辨率导致帧错位，
    这次探测是值得的。探测失败会抛出异常，交给上层重连。
    """
    import cv2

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
    return width, height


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
        watchdog: threading.Timer | None = None
        if timeout and timeout > 0:
            watchdog = threading.Timer(timeout, self._abort_on_timeout)
            watchdog.daemon = True
            watchdog.start()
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
            if watchdog is not None:
                watchdog.cancel()

    def poll(self) -> int | None:
        return self.proc.poll()

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr)

    def terminate(self) -> None:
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
        hwaccel: str = "auto",
        transport: str = "tcp",
        low_latency: bool = True,
        binary: str | None = None,
    ) -> None:
        if width <= 0 or height <= 0:
            width, height = probe_capture_size(url)
        self.width = int(width)
        self.height = int(height)
        self.frame_bytes = self.width * self.height * 3
        self.last_error: str | None = None
        self._fallback_done = False
        self._closed = False
        self._spec = CaptureSpec(
            url=url,
            width=self.width,
            height=self.height,
            target_fps=target_fps,
            loop=loop,
            hwaccel=validate_hwaccel(hwaccel),
            transport=transport,
            low_latency=low_latency,
            binary=binary,
        )
        self._proc: FFmpegProcess | None = None
        self._frames = 0
        self.hwaccel = self._spec.hwaccel
        self._open()

    def _open(self) -> None:
        self._proc = FFmpegProcess(build_capture_cmd(self._spec))

    def _read_timeout(self) -> float:
        """单帧最长等待时间：3 个帧间隔，且不少于 5s，避免慢启动误判。"""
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
        self._proc.terminate()
        self.hwaccel = "none"
        self._spec = replace(self._spec, hwaccel="none")
        self._open()

    def read(self) -> np.ndarray | None:
        if self._proc is None or self._closed:
            return None
        frame = np.empty((self.height, self.width, 3), dtype=np.uint8)
        read = self._proc.read_into(memoryview(frame).cast("B"), timeout=self._read_timeout())
        if read == self.frame_bytes:
            self._frames += 1
            return frame

        self.last_error = self._failure_detail(read)
        # 首帧失败且启用了硬件解码：保留原始错误后回退软解一次
        if self._frames == 0 and not self._fallback_done and self.hwaccel not in _NO_HWACCEL:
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
    def stderr_tail(self) -> str:
        return self._proc.stderr_tail() if self._proc else ""

    def release(self) -> None:
        self._closed = True
        if self._proc is not None:
            self._proc.terminate()
            self._proc = None
