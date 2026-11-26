"""感知层：RTSP 实时拉流（ffmpeg 优先 / OpenCV 回退），采集与推理解耦。

- `FFmpegCapture`：ffmpeg 低延迟解码，`-vf fps=N` 在解码侧抽帧，输出 bgr24 原始帧；
- `_Capture`：OpenCV 回退实现，兼容本地视频与不支持 ffmpeg 的环境；
- `StreamWorker`：拉流线程 + 处理线程 + 容量 1 的“最新帧”队列。
  处理慢时丢弃旧帧而不是阻塞拉流，保证实时性与低延迟；
- `StreamManager`：按站点启停、汇总帧率/丢帧/重连/解码后端等状态。

与旧实现的区别：
  1. 不在拉流线程里同步跑推理，避免推理慢导致 RTSP 缓冲区堆积；
  2. 不再强制 JPEG → base64 → 再解码，原始帧可直接送入 ONNX；
  3. 抽帧在 ffmpeg 内完成，Python 不再读取并丢弃多余帧。
"""

from __future__ import annotations

import base64
import queue
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..core.config import settings
from ..core.utils import mask_text_credentials, mask_url_credentials
from ..media.ffmpeg import FFmpegCapture, find_ffmpeg, is_live_url


def next_backoff(
    current: float,
    *,
    base: float,
    cap: float = 30.0,
    jitter: float = 0.0,
    rng: random.Random | None = None,
) -> float:
    """指数退避 + equal jitter：基准翻倍后在 ±jitter 区间内抖动。

    jitter=0 时退化为确定性翻倍, 便于单测与现网排障;
    jitter>0 时多路流不会在同一毫秒集体重连, 避免连接风暴与摄像头侧限流。
    """
    grown = min(max(current, 0.0) * 2, cap)
    if jitter <= 0:
        return grown
    span = grown * min(jitter, 1.0)
    rand = rng or random
    return max(base, grown - span + rand.random() * span * 2)


@dataclass(slots=True)
class StreamConfig:
    station_id: str
    url: str
    target_fps: float = 2.0
    loop: bool = True


@dataclass(slots=True)
class FrameSample:
    """一帧原始画面；`image_b64` 仅在兼容旧回调时生成。"""

    station_id: str
    ts: datetime
    image: Any | None = None
    image_b64: str | None = None
    source: str = "rtsp"
    width: int = 0
    height: int = 0


@dataclass(slots=True)
class StreamStats:
    state: str = "idle"  # idle | connecting | running | reconnecting | stopped | error
    frames: int = 0  # 已处理（送入推理）的帧数
    captured_frames: int = 0  # 解码输出的帧数
    dropped_frames: int = 0  # 因处理不过来丢弃的旧帧
    reconnects: int = 0
    last_error: str | None = None
    last_frame_at: datetime | None = None
    started_at: datetime | None = None
    reader_fps: float = 0.0
    infer_fps: float = 0.0
    decode_backend: str = ""
    hwaccel: str = ""
    fallback_reason: str | None = None
    read_timeout_seconds: float = 0.0
    queue_depth: int = 0
    queue_wait_ms: float = 0.0
    queue_wait_max_ms: float = 0.0
    frame_width: int = 0
    frame_height: int = 0
    _times: list[float] = field(default_factory=list)
    _infer_times: list[float] = field(default_factory=list)
    _queue_waits: list[float] = field(default_factory=list)

    def record_queue_wait(self, wait_ms: float) -> None:
        self._queue_waits.append(max(0.0, wait_ms))
        if len(self._queue_waits) > 60:
            del self._queue_waits[:-60]
        self.queue_wait_ms = round(sum(self._queue_waits) / len(self._queue_waits), 1)
        self.queue_wait_max_ms = round(max(self._queue_waits), 1)

    def to_dict(self) -> dict[str, Any]:
        reference = self.last_frame_at or self.started_at
        age = (datetime.now() - reference).total_seconds() if reference else None
        threshold = max(
            float(getattr(settings, "rtsp_stall_seconds", 10.0)),
            self.read_timeout_seconds + 1.0,
        )
        return {
            "state": self.state,
            "frames": self.frames,
            "captured_frames": self.captured_frames,
            "dropped_frames": self.dropped_frames,
            "reconnects": self.reconnects,
            "reader_fps": self.reader_fps,
            "infer_fps": self.infer_fps,
            "decode_backend": self.decode_backend,
            "hwaccel": self.hwaccel,
            "fallback_reason": mask_text_credentials(self.fallback_reason),
            "queue_depth": self.queue_depth,
            "queue_wait_ms": self.queue_wait_ms,
            "queue_wait_max_ms": self.queue_wait_max_ms,
            "frame_width": self.frame_width,
            "frame_height": self.frame_height,
            "last_error": mask_text_credentials(self.last_error),
            "last_frame_at": self.last_frame_at.isoformat(timespec="seconds") if self.last_frame_at else None,
            "last_frame_age_seconds": round(age, 2) if age is not None else None,
            "stalled": bool(self.state == "running" and age is not None and age > threshold),
            "started_at": self.started_at.isoformat(timespec="seconds") if self.started_at else None,
        }


class _Capture:
    """对 cv2.VideoCapture 的薄封装, 便于测试替换."""

    backend = "cv2"

    def __init__(self, url: str, loop: bool = True) -> None:
        import cv2

        self.url = url
        self.loop = loop
        # 显式 FFmpeg 后端 + 打开超时: 默认超时对死地址可能阻塞数十秒,
        if url.lower().startswith(("rtsp://", "http://", "https://")) and hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
            self.cap = cv2.VideoCapture(
                url, cv2.CAP_FFMPEG, [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(settings.rtsp_open_timeout_ms)]
            )
        else:
            self.cap = cv2.VideoCapture(url)
        if not self.cap.isOpened():
            raise RuntimeError(f"无法打开视频源：{url}")

    def read(self, cv2: Any | None = None) -> Any:
        if cv2 is None:
            import cv2
        ok, frame = self.cap.read()
        if not ok and self.loop and not self.url.lower().startswith(("rtsp://", "http://", "https://")):
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
        return frame if ok else None

    def release(self) -> None:
        self.cap.release()


def _open_capture(url: str, loop: bool, target_fps: float) -> Any:
    """优先 ffmpeg；不可用时回退 OpenCV，并保留回退原因便于现场诊断。"""
    fallback_reason: str | None = None
    if getattr(settings, "rtsp_use_ffmpeg", True):
        try:
            return FFmpegCapture(
                url,
                target_fps=target_fps,
                loop=loop,
                # 本地文件回放不需要硬件解码；硬件探测在部分机器上会引入约 1s 启动延迟
                hwaccel=settings.rtsp_hwaccel if is_live_url(url) else "none",
                transport=settings.rtsp_transport,
                low_latency=settings.rtsp_low_latency,
                binary=getattr(settings, "ffmpeg_binary", None) or None,
                width=getattr(settings, "rtsp_width", 0),
                height=getattr(settings, "rtsp_height", 0),
                max_dim=getattr(settings, "rtsp_max_dim", 1280),
                read_timeout=getattr(settings, "rtsp_read_timeout_ms", 0) / 1000 or None,
                io_timeout_ms=getattr(settings, "rtsp_io_timeout_ms", 5000),
                open_timeout_ms=getattr(settings, "rtsp_open_timeout_ms", 5000),
                probe_ttl=getattr(settings, "rtsp_probe_cache_seconds", 600.0),
                hwaccel_retry_ttl=getattr(settings, "rtsp_hwaccel_retry_seconds", 600.0),
                decode_threads=getattr(settings, "rtsp_decode_threads", 0),
            )
        except Exception as exc:  # noqa: BLE001 - 回退 OpenCV，但保留原因
            fallback_reason = f"ffmpeg 初始化失败，已回退 OpenCV：{type(exc).__name__}: {exc}"
    capture = _Capture(url, loop)
    if fallback_reason:
        capture.fallback_reason = mask_text_credentials(fallback_reason)
    return capture


class StreamWorker:
    def __init__(
        self,
        config: StreamConfig,
        on_frame: Callable[[str, str, datetime], None] | None = None,
        capture_factory: Callable[[str, bool], Any] | None = None,
        on_sample: Callable[[FrameSample], None] | None = None,
    ) -> None:
        if on_frame is None and on_sample is None:
            raise ValueError("必须提供 on_frame 或 on_sample 回调")
        self.config = config
        self.on_frame = on_frame
        self.on_sample = on_sample
        self.capture_factory = capture_factory or (
            lambda url, loop: _open_capture(url, loop, self.config.target_fps)
        )
        self.stats = StreamStats()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._processor: threading.Thread | None = None
        self._capture: Any | None = None
        self._run_id = 0
        # 每个 worker 独立随机源: 不污染全局 random, 也便于测试注入
        self._rng = random.Random()
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, int(getattr(settings, "stream_queue_size", 1))))

    def _next_backoff(self, current: float) -> float:
        """按配置的抖动比例推进退避, 保证多路流不会同步重连。"""
        return next_backoff(
            current,
            base=max(float(settings.rtsp_reconnect_seconds), 0.05),
            jitter=float(getattr(settings, "rtsp_reconnect_jitter", 0.0) or 0.0),
            rng=self._rng,
        )

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._run_id += 1
        run_id = self._run_id
        # 每次启动用新队列，避免上一次运行残留的帧或卡死的处理线程串到本轮
        self._queue = queue.Queue(maxsize=max(1, int(getattr(settings, "stream_queue_size", 1))))
        self.stats = StreamStats(state="connecting", started_at=datetime.now())
        self._processor = threading.Thread(
            target=self._process_loop,
            args=(run_id, self._queue),
            name=f"infer-{self.config.station_id}",
            daemon=True,
        )
        self._processor.start()
        self._thread = threading.Thread(
            target=self._run,
            args=(run_id, self._queue),
            name=f"rtsp-{self.config.station_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # 主动关闭解码管道，唤醒可能阻塞在 read() 上的拉流线程
        capture = self._capture
        self._capture = None
        if capture is not None:
            try:
                capture.release()
            except Exception:  # noqa: BLE001 - 停止流程不能因释放失败中断
                pass
        if self._thread:
            self._thread.join(timeout=3)
        # 处理线程靠 200ms 超时轮询退出，不依赖可能被丢帧吞掉的哨兵
        if self._processor:
            self._processor.join(timeout=3)
        self._drain_queue()
        self.stats.queue_depth = 0
        self.stats.state = "stopped"
        stuck = [t.name for t in (self._thread, self._processor) if t and t.is_alive()]
        if stuck:
            self.stats.last_error = f"停止超时，线程仍在退出：{', '.join(stuck)}"

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # ------------------------------------------------------------------ #
    def _run(self, run_id: int, q: queue.Queue) -> None:
        interval = 1.0 / max(self.config.target_fps, 0.1)
        backoff = max(settings.rtsp_reconnect_seconds, 0.05)
        capture: Any | None = None
        next_at = time.monotonic()

        def active() -> bool:
            return not self._stop.is_set() and self._run_id == run_id

        while active():
            if capture is None:
                self.stats.state = "connecting"
                try:
                    capture = self.capture_factory(self.config.url, self.config.loop)
                    self._capture = capture
                    self.stats.state = "running"
                    self.stats.last_error = None
                    self.stats.decode_backend = getattr(capture, "backend", "cv2")
                    self.stats.hwaccel = getattr(capture, "hwaccel", "")
                    self.stats.fallback_reason = getattr(capture, "fallback_reason", None)
                    self.stats.read_timeout_seconds = float(
                        getattr(capture, "read_timeout", 0.0) or 0.0
                    )
                except Exception as exc:  # noqa: BLE001 - 拉流失败要能自愈
                    self._note_failure(f"建立拉流失败：{type(exc).__name__}: {exc}", None, run_id)
                    if not active():
                        break
                    self._stop.wait(backoff)
                    backoff = self._next_backoff(backoff)
                    continue

                # 建连期间可能已被 stop()，不要再读一帧拖慢停止
                if not active():
                    try:
                        capture.release()
                    except Exception:  # noqa: BLE001
                        pass
                    capture = None
                    self._capture = None
                    break

            try:
                frame = capture.read()
            except Exception as exc:  # noqa: BLE001 - 解码/管道异常不能让线程静默死亡
                self._note_failure(f"读取帧异常：{type(exc).__name__}: {exc}", capture, run_id)
                capture = None
                if not active():
                    break
                self._stop.wait(backoff)
                backoff = self._next_backoff(backoff)
                continue

            if frame is None:
                self._note_failure("读帧失败（网络中断、解码错误或流结束）", capture, run_id)
                capture = None
                if not active():
                    break
                self._stop.wait(backoff)
                backoff = self._next_backoff(backoff)
                continue

            try:
                height, width = frame.shape[:2]
            except Exception as exc:  # noqa: BLE001 - 非图像帧同样按断流处理
                self._note_failure(f"帧格式异常：{type(exc).__name__}: {exc}", capture, run_id)
                capture = None
                if not active():
                    break
                self._stop.wait(backoff)
                backoff = self._next_backoff(backoff)
                continue

            backoff = max(settings.rtsp_reconnect_seconds, 0.05)
            sample = FrameSample(
                station_id=self.config.station_id,
                ts=datetime.now(),
                image=frame,
                source="rtsp",
                width=int(width),
                height=int(height),
            )
            self.stats.captured_frames += 1
            self.stats.frame_width = int(width)
            self.stats.frame_height = int(height)
            self._publish(sample, run_id, q)
            self._record_rate(self.stats._times, "reader")

            next_at += interval
            sleep_for = next_at - time.monotonic()
            if sleep_for > 0:
                self._stop.wait(sleep_for)
            else:
                next_at = time.monotonic()

        if capture is not None:
            try:
                capture.release()
            except Exception:  # noqa: BLE001
                pass
        self._capture = None

    def _note_failure(self, message: str, capture: Any | None, run_id: int) -> None:
        """记录失败原因（含 ffmpeg stderr）、释放管道并进入重连状态。"""
        detail = message
        if capture is not None:
            tail = getattr(capture, "last_error", None) or getattr(capture, "stderr_tail", "") or ""
            if tail:
                detail = f"{message}；{tail}"
            try:
                capture.release()
            except Exception:  # noqa: BLE001
                pass
        self._capture = None
        if self._stop.is_set() or self._run_id != run_id:
            return
        self.stats.last_error = mask_text_credentials(detail)
        self.stats.reconnects += 1
        self.stats.state = "reconnecting"

    def _publish(self, sample: FrameSample, run_id: int, q: queue.Queue) -> None:
        """容量 1 的“最新帧”队列：处理不过来就丢旧帧，绝不阻塞拉流。"""
        if self._stop.is_set() or self._run_id != run_id:
            return
        try:
            q.put_nowait(sample)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            self.stats.dropped_frames += 1
            try:
                q.put_nowait(sample)
            except queue.Full:
                pass
        self.stats.queue_depth = q.qsize()

    def _process_loop(self, run_id: int, q: queue.Queue) -> None:
        # 超时轮询 + 停止事件：即使哨兵/帧被并发丢弃，也不会永久阻塞在 get()
        while not self._stop.is_set() and self._run_id == run_id:
            try:
                sample = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if sample is None:
                continue
            self.stats.record_queue_wait(
                (datetime.now() - sample.ts).total_seconds() * 1000
            )
            try:
                if self.on_sample is not None:
                    self.on_sample(sample)
                else:
                    payload = self._encode_jpeg(sample.image)
                    if payload and self.on_frame is not None:
                        self.on_frame(sample.station_id, payload, sample.ts)
                self.stats.frames += 1
                self.stats.last_frame_at = sample.ts
                self._record_rate(self.stats._infer_times, "infer")
            except Exception as exc:  # noqa: BLE001 - 单帧处理异常不能停流
                self.stats.last_error = f"回调异常：{type(exc).__name__}: {exc}"
            finally:
                if self._run_id == run_id:
                    self.stats.queue_depth = q.qsize()

    @staticmethod
    def _encode_jpeg(frame: Any) -> str | None:
        if frame is None:
            return None
        import cv2

        ok, buf = cv2.imencode(
            ".jpg",
            frame,
            [int(cv2.IMWRITE_JPEG_QUALITY), int(getattr(settings, "rtsp_jpeg_quality", 90))],
        )
        if not ok:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()

    def _record_rate(self, times: list[float], kind: str) -> None:
        now = time.monotonic()
        times.append(now)
        cutoff = now - 5.0
        times[:] = [t for t in times if t >= cutoff]
        fps = 0.0
        if len(times) >= 2:
            span = times[-1] - times[0]
            fps = round((len(times) - 1) / span, 2) if span > 0 else 0.0
        if kind == "reader":
            self.stats.reader_fps = fps
        else:
            self.stats.infer_fps = fps


class StreamManager:
    """按站点管理拉流线程; 站点未配置 rtsp_url 时跳过."""

    def __init__(self, store: Any, pipeline: Any) -> None:
        self.store = store
        self.pipeline = pipeline
        self.workers: dict[str, StreamWorker] = {}
        # 停流后保留最后一帧统计, 供控制台继续显示"最近一次运行"的结果
        self._last_stats: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _ffmpeg_ready() -> bool:
        try:
            find_ffmpeg(getattr(settings, "ffmpeg_binary", None) or None)
            return True
        except Exception:
            return False

    def _on_sample(self, sample: FrameSample) -> None:
        from app.core.contracts import FramePacket
        self.pipeline.ingest_frame(
            FramePacket(
                station_id=sample.station_id,
                ts=sample.ts,
                image=sample.image,
                image_b64=sample.image_b64,
                width=sample.width or 1280,
                height=sample.height or 720,
                source="rtsp",
            )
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
            limit = int(getattr(settings, "rtsp_max_streams", 0) or 0)
            if limit > 0:
                active = sum(1 for w in self.workers.values() if w.running)
                if active >= limit:
                    raise ValueError(
                        f"已达到最大并发拉流路数 {limit}，请先停止其他站点或调大 RTSP_MAX_STREAMS"
                    )
            worker = StreamWorker(
                StreamConfig(
                    station_id=station_id,
                    url=source_url,
                    target_fps=target_fps or settings.rtsp_target_fps,
                ),
                on_sample=self._on_sample,
            )
            self.workers[station_id] = worker
            self._last_stats.pop(station_id, None)
            worker.start()
            return worker.stats.to_dict()

    def stop(self, station_id: str) -> dict[str, Any]:
        with self._lock:
            worker = self.workers.pop(station_id, None)
            if worker is None:
                return self._last_stats.get(station_id) or {"state": "idle", "frames": 0}
            worker.stop()
            snapshot = worker.stats.to_dict()
            self._last_stats[station_id] = snapshot
            return snapshot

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
        # 存活 worker 覆盖历史快照: 停流站点仍能看到最后一段运行数据
        rows = dict(self._last_stats)
        rows.update({sid: w.stats.to_dict() for sid, w in self.workers.items()})
        backends = {w.stats.decode_backend for w in self.workers.values() if w.stats.decode_backend}
        decode_backend = ",".join(sorted(backends)) if backends else (
            "ffmpeg" if self._ffmpeg_ready() and settings.rtsp_use_ffmpeg else "opencv"
        )
        active = sum(1 for w in self.workers.values() if w.running)
        return {
            "source": settings.frame_source,
            "target_fps": settings.rtsp_target_fps,
            "transport": settings.rtsp_transport,
            "decode_backend": decode_backend,
            "hwaccel": settings.rtsp_hwaccel,
            "max_streams": int(getattr(settings, "rtsp_max_streams", 0) or 0),
            "active_streams": active,
            "stalled_count": sum(1 for row in rows.values() if row.get("stalled")),
            "stations": [
                {
                    "station_id": s.id,
                    "station_name": s.name,
                    "rtsp_url": mask_url_credentials(getattr(s, "rtsp_url", None)),
                    **rows.get(s.id, {"state": "idle", "frames": 0}),
                }
                for s in stations
            ],
        }
