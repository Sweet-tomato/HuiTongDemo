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

    if spec.hwaccel and spec.hwaccel not in {"none", "cpu", "off"}:
        cmd += ["-hwaccel", spec.hwaccel]

    cmd += ["-i", spec.url, "-an", "-sn", "-dn"]
    if spec.target_fps and spec.target_fps > 0:
        cmd += ["-vf", f"fps={spec.target_fps:.6f}"]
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
        self._stderr: deque[str] = deque(maxlen=40)
        self._drain = threading.Thread(target=self._drain_stderr, daemon=True)
        self._drain.start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self._stderr.append(line)

    def read_into(self, buffer: memoryview) -> int:
        assert self.proc.stdout is not None
        stream = self.proc.stdout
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
        self._spec = CaptureSpec(
            url=url,
            width=self.width,
            height=self.height,
            target_fps=target_fps,
            loop=loop,
            hwaccel=hwaccel,
            transport=transport,
            low_latency=low_latency,
            binary=binary,
        )
        self._proc: FFmpegProcess | None = None
        self._frames = 0
        self.hwaccel = hwaccel
        self._open()

    def _open(self) -> None:
        self._proc = FFmpegProcess(build_capture_cmd(self._spec))

    def read(self) -> np.ndarray | None:
        if self._proc is None:
            return None
        frame = np.empty((self.height, self.width, 3), dtype=np.uint8)
        read = self._proc.read_into(memoryview(frame).cast("B"))
        if read == self.frame_bytes:
            self._frames += 1
            return frame

        # 首帧就失败且用了硬件解码：自动回退软解一次
        if self._frames == 0 and self.hwaccel not in {"none", "cpu", "off"}:
            error = self._proc.stderr_tail()
            self._proc.terminate()
            self.hwaccel = "none"
            self._spec = replace(self._spec, hwaccel="none")
            self._open()
            frame = np.empty((self.height, self.width, 3), dtype=np.uint8)
            if self._proc.read_into(memoryview(frame).cast("B")) == self.frame_bytes:
                self._frames += 1
                return frame
            _ = error
        return None

    @property
    def stderr_tail(self) -> str:
        return self._proc.stderr_tail() if self._proc else ""

    def release(self) -> None:
        if self._proc is not None:
            self._proc.terminate()
            self._proc = None
