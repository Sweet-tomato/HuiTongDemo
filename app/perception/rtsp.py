"""感知层: RTSP 实时拉流 (OpenCV/FFmpeg), 支持断流重连, 抽帧, 本地视频回放.

- `RtspSource`: cv2.VideoCapture 拉 RTSP/HTTP 流; 读失败按退避重连.
- `FileVideoSource`: 本地视频文件, 循环播放 (无摄像头时做联调/演示).
- `StreamWorker`: 每站点一个线程, 按 `target_fps` 抽帧, 把 JPEG 交给 `on_frame` 回调.
- `StreamManager`: 按站点启停, 汇总状态 (帧数, 实际帧率, 重连次数, 最后错误).
"""

from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..config import settings
from ..utils import mask_url_credentials


@dataclass(slots=True)
class StreamConfig:
    station_id: str
    url: str
    target_fps: float = 2.0
    loop: bool = True


@dataclass(slots=True)
class StreamStats:
    state: str = "idle"  # idle | connecting | running | reconnecting | stopped | error
    frames: int = 0
    reconnects: int = 0
    last_error: str | None = None
    last_frame_at: datetime | None = None
    started_at: datetime | None = None
    reader_fps: float = 0.0
    _times: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "frames": self.frames,
            "reconnects": self.reconnects,
            "reader_fps": self.reader_fps,
            "last_error": self.last_error,
            "last_frame_at": self.last_frame_at.isoformat(timespec="seconds") if self.last_frame_at else None,
            "started_at": self.started_at.isoformat(timespec="seconds") if self.started_at else None,
        }


class _Capture:
    """对 cv2.VideoCapture 的薄封装, 便于测试替换."""

    def __init__(self, url: str, loop: bool = True) -> None:
        import cv2

        self.url = url
        self.loop = loop
        # 显式 FFmpeg 后端 + 打开超时: 默认超时对死地址可能阻塞数十秒,
        # 会让拉流线程的"重连退避"机制失效 (OpenCV>=4.8 才支持该参数).
        # 仅网络流需要 -- 本地回放文件走默认后端, 避免强制 FFMPEG 参数收窄兼容面
        if url.lower().startswith(("rtsp://", "http://", "https://")) and hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
            self.cap = cv2.VideoCapture(
                url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(settings.rtsp_open_timeout_ms)]
            )
        else:
            self.cap = cv2.VideoCapture(url)
        if not self.cap.isOpened():
            raise RuntimeError(f"无法打开视频源：{url}")

    def read(self, cv2: Any) -> Any:
        ok, frame = self.cap.read()
        if not ok and self.loop and not self.url.lower().startswith(("rtsp://", "http://", "https://")):
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        return frame if ok else None

    def release(self) -> None:
        self.cap.release()


class StreamWorker:
    def __init__(
        self,
        config: StreamConfig,
        on_frame: Callable[[str, str, datetime], None],
        capture_factory: Callable[[str, bool], _Capture] | None = None,
    ) -> None:
        self.config = config
        self.on_frame = on_frame
        self.capture_factory = capture_factory or (lambda url, loop: _Capture(url, loop))
        self.stats = StreamStats()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.stats = StreamStats(state="connecting", started_at=datetime.now())
        self._thread = threading.Thread(target=self._run, name=f"rtsp-{self.config.station_id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self.stats.state = "stopped"

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # ------------------------------------------------------------------ #
    def _run(self) -> None:
        import cv2

        interval = 1.0 / max(self.config.target_fps, 0.1)
        backoff = max(settings.rtsp_reconnect_seconds, 0.05)
        capture: _Capture | None = None
        next_at = time.monotonic()

        while not self._stop.is_set():
            if capture is None:
                self.stats.state = "connecting"
                try:
                    capture = self.capture_factory(self.config.url, self.config.loop)
                    self.stats.state = "running"
                    self.stats.last_error = None
                except Exception as exc:  # noqa: BLE001 - 拉流失败要能自愈
                    self.stats.reconnects += 1
                    self.stats.state = "reconnecting"
                    self.stats.last_error = f"{type(exc).__name__}: {exc}"
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue

            frame = capture.read(cv2)
            if frame is None:
                capture.release()
                capture = None
                self.stats.reconnects += 1
                self.stats.state = "reconnecting"
                self.stats.last_error = "读帧失败（网络中断或流结束）"
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30.0)
                continue

            backoff = max(settings.rtsp_reconnect_seconds, 0.05)
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            if ok:
                payload = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()
                now = datetime.now()
                try:
                    self.on_frame(self.config.station_id, payload, now)
                except Exception as exc:  # noqa: BLE001 - 单帧处理异常不能停流
                    self.stats.last_error = f"回调异常：{type(exc).__name__}: {exc}"
                self.stats.frames += 1
                self.stats.last_frame_at = now
                self._record_rate()

            next_at += interval
            sleep_for = next_at - time.monotonic()
            if sleep_for > 0:
                self._stop.wait(sleep_for)
            else:
                next_at = time.monotonic()

        if capture is not None:
            capture.release()

    def _record_rate(self) -> None:
        now = time.monotonic()
        self.stats._times.append(now)
        cutoff = now - 5.0
        self.stats._times = [t for t in self.stats._times if t >= cutoff]
        if len(self.stats._times) >= 2:
            span = self.stats._times[-1] - self.stats._times[0]
            self.stats.reader_fps = round((len(self.stats._times) - 1) / span, 2) if span > 0 else 0.0


class StreamManager:
    """按站点管理拉流线程; 站点未配置 rtsp_url 时跳过."""

    def __init__(self, store: Any, pipeline: Any) -> None:
        self.store = store
        self.pipeline = pipeline
        self.workers: dict[str, StreamWorker] = {}
        self._lock = threading.RLock()

    def _on_frame(self, station_id: str, image_b64: str, ts: datetime) -> None:
        from ..contracts import FramePacket

        self.pipeline.ingest_frame(
            FramePacket(station_id=station_id, ts=ts, image_b64=image_b64, source="rtsp")
        )

    def start(self, station_id: str, url: str | None = None, target_fps: float | None = None) -> dict[str, Any]:
        station = self.store.get_station(station_id)
        if station is None:
            raise KeyError(f"未知站点 {station_id}")
        source_url = url or settings.rtsp_urls.get(station_id) or getattr(station, "rtsp_url", None)
        if source_url and source_url != getattr(station, "rtsp_url", None):
            self.store.update_station(station_id, rtsp_url=source_url)
        if not source_url:
            raise ValueError(f"站点 {station_id} 未配置 RTSP 地址")
        with self._lock:
            worker = self.workers.get(station_id)
            if worker and worker.running:
                return worker.stats.to_dict()
            worker = StreamWorker(
                StreamConfig(
                    station_id=station_id,
                    url=source_url,
                    target_fps=target_fps or settings.rtsp_target_fps,
                ),
                self._on_frame,
            )
            self.workers[station_id] = worker
            worker.start()
            return worker.stats.to_dict()

    def stop(self, station_id: str) -> dict[str, Any]:
        with self._lock:
            worker = self.workers.get(station_id)
            if worker is None:
                return {"state": "idle", "frames": 0}
            worker.stop()
            return worker.stats.to_dict()

    def start_all(self) -> dict[str, Any]:
        started: dict[str, Any] = {}
        for station in self.store.list_stations():
            if getattr(station, "rtsp_url", None) or station.id in settings.rtsp_urls:
                try:
                    started[station.id] = self.start(station.id)
                except Exception as exc:  # noqa: BLE001
                    started[station.id] = {"state": "error", "last_error": str(exc)}
        return started

    def stop_all(self) -> None:
        for station_id in list(self.workers):
            self.stop(station_id)

    def status(self) -> dict[str, Any]:
        stations = self.store.list_stations()
        workers = {sid: w.stats.to_dict() for sid, w in self.workers.items()}
        return {
            "source": settings.frame_source,
            "target_fps": settings.rtsp_target_fps,
            "stations": [
                {
                    "station_id": s.id,
                    "station_name": s.name,
                    # 对外输出脱敏, 避免把 rtsp://user:pass@ 凭据带给前端
                    "rtsp_url": mask_url_credentials(getattr(s, "rtsp_url", None)),
                    **workers.get(s.id, {"state": "idle", "frames": 0}),
                }
                for s in stations
            ],
        }
