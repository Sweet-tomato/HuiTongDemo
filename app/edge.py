"""边缘层: 检测适配器 + 边缘节点运行时.

真实模型见 `edge_onnx.py`(仓库内 model/ 权重 + `yolo_backend.py` 自包含解码);
本模块的 SimulatedDetector 是“数字孪生”兜底实现, 按站点实时负荷生成结构化检测结果,
因此无权重环境也能完整演示上层链路.
"""

from __future__ import annotations

import itertools
import random
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any

from .contracts import Detection, EdgeResult, FramePacket
from .config import settings
from .utils import clamp, new_frame_id, rng

# 检测框的归一化模板 (x1,y1,x2,y2), 只为让前端画框有位置感
_BBOX_TEMPLATES: dict[str, tuple[float, float, float, float]] = {
    "overflow": (0.30, 0.35, 0.62, 0.80),
    "litter": (0.55, 0.62, 0.80, 0.86),
    "fire": (0.38, 0.45, 0.52, 0.62),
    "smoke": (0.40, 0.30, 0.66, 0.58),
    "mixed_waste": (0.24, 0.48, 0.44, 0.74),
    "dumping": (0.50, 0.30, 0.66, 0.88),
}


class SimulatedDetector:
    """数字孪生检测器: 复用同一套接口, 无需模型文件即可演示."""

    name = "sim-yolov8n-int8"

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        self.width = width
        self.height = height
        self.calls = 0
        # itertools.count 的 next() 在 GIL 下原子, 替代原先 calls+=1 的竞态写法
        # (推理移出 pipeline 全局锁后, 不同站点的 detect 会真正并发)
        self._counter = itertools.count()

    def detect(self, frame: FramePacket) -> list[Detection]:
        started = time.perf_counter()
        self.calls = next(self._counter)
        rnd = rng(f"{frame.station_id}:{frame.frame_id or self.calls}")
        detections: list[Detection] = []

        injected = list(frame.forced_events)
        if injected:
            # `or` 会把注入的 0.0 置信度吞成默认 0.86, 必须与 api 层同用 is-not-None 判空
            forced_raw = frame.meta.get("forced_conf")
            forced_conf = float(forced_raw if forced_raw is not None else 0.86)
            for key in injected:
                detections.append(self._make(key, clamp(forced_conf + rnd.random() * 0.03, 0.0, 0.99), rnd))
        elif frame.fill_ratio is not None:
            fill = frame.fill_ratio
            # 满溢: 桶内容物超过桶口, 随负荷升高置信度上升
            if fill >= 0.80:
                conf = clamp(0.62 + (fill - 0.80) * 1.6 + rnd.random() * 0.06, 0.0, 0.98)
                detections.append(self._make("overflow", conf, rnd))
            # 落地垃圾: 满溢后大概率伴随桶外散落
            if fill >= 0.72 and rnd.random() < 0.45:
                detections.append(self._make("litter", clamp(0.58 + rnd.random() * 0.25, 0.0, 0.97), rnd))
            # 混投: 白天投放高峰偶发
            if frame.phase == "day" and rnd.random() < 0.06:
                detections.append(self._make("mixed_waste", clamp(0.6 + rnd.random() * 0.2, 0.0, 0.95), rnd))
            # 违规投放: 夜间高发
            if frame.phase == "night" and rnd.random() < 0.09:
                detections.append(self._make("dumping", clamp(0.62 + rnd.random() * 0.2, 0.0, 0.95), rnd))

        # 模拟一次 INT8 推理耗时 (目标 ≥10 FPS, 单路约 55~85ms)
        infer_ms = round(18.0 + rnd.random() * 45.0, 1)
        time.sleep(settings.sim_infer_ms / 1000.0)
        for det in detections:
            det.latency_ms = infer_ms
        frame.meta["infer_started"] = started
        return detections

    @staticmethod
    def _make(key: str, confidence: float, rnd: random.Random) -> Detection:
        return Detection(
            class_key=key,
            confidence=round(confidence, 3),
            bbox=_BBOX_TEMPLATES.get(key, (0.3, 0.3, 0.6, 0.7)),
            model="sim-yolov8n-int8",
            latency_ms=0.0,
        )


class EdgeNode:
    """单个站点的边缘运行时: 本地推理, 帧率统计, 断网缓存与补传."""

    def __init__(self, detector: Any, tracker: Any = None) -> None:
        self.detector = detector
        self.tracker = tracker
        self._state: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        # 每站点一把锁: 同站帧保序(跟踪器/帧统计依赖顺序), 跨站并行推理.
        # 推理移出 pipeline 全局锁后, 站点吞吐不再互相阻塞
        self._station_locks: dict[str, threading.Lock] = {}

    def _station_lock(self, station_id: str) -> threading.Lock:
        with self._lock:
            lock = self._station_locks.get(station_id)
            if lock is None:
                lock = self._station_locks[station_id] = threading.Lock()
            return lock

    def state_of(self, station_id: str) -> dict[str, Any]:
        with self._lock:
            st = self._state.get(station_id)
            if st is None:
                st = {
                    "online": True,
                    # deque maxlen 给离线缓存封顶: 断网站点每帧一条 EdgeResult,
                    # 不设上限会一直堆内存直到补传或重启
                    "backlog": deque(maxlen=500),
                    "frame_count": 0,
                    "latencies": deque(maxlen=60),
                    "infer_times": deque(maxlen=60),
                    "last_frame_at": None,
                }
                self._state[station_id] = st
            return st

    def set_online(self, station_id: str, online: bool) -> None:
        self.state_of(station_id)["online"] = online

    def reset(self) -> None:
        """清空所有站点的在线/缓存/统计状态 (演示重置用)."""
        with self._lock:
            self._state.clear()
            self._station_locks.clear()

    def infer(self, frame: FramePacket) -> EdgeResult:
        frame.frame_id = frame.frame_id or new_frame_id()
        # 站点锁内完成 detect+track+统计: 同站严格保序; 不同站点互不阻塞
        with self._station_lock(frame.station_id):
            st = self.state_of(frame.station_id)
            started = time.perf_counter()
            detections = self.detector.detect(frame)
            if self.tracker is not None and detections:
                detections = self.tracker.annotate(detections, frame)
            infer_ms = round((time.perf_counter() - started) * 1000, 1)
            result = EdgeResult(
                station_id=frame.station_id,
                frame_id=frame.frame_id,
                ts=frame.ts,
                detections=detections,
                infer_ms=infer_ms,
                model=getattr(self.detector, "name", "detector"),
            )
            st["frame_count"] += 1
            st["latencies"].append(infer_ms)
            st["infer_times"].append(time.monotonic())
            st["last_frame_at"] = datetime.now().isoformat(timespec="seconds")
            if not st["online"]:
                st["backlog"].append(result)
                result.cached = True
        return result

    def flush(self, station_id: str) -> list[EdgeResult]:
        """网络恢复后补传本地缓存的事件帧."""
        st = self.state_of(station_id)
        backlog: list[EdgeResult] = list(st["backlog"])
        st["backlog"].clear()
        return backlog

    def status(self, station_ids: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for sid in station_ids:
            st = self.state_of(sid)
            times = list(st["infer_times"])
            sample_fps = 0.0
            if len(times) >= 2 and times[-1] > times[0]:
                sample_fps = round((len(times) - 1) / (times[-1] - times[0]), 1)
            lat = list(st["latencies"])
            avg_ms = round(sum(lat) / len(lat), 1) if lat else 0.0
            # 单路推理帧率按平均推理耗时折算 (采样率受模拟器 2 秒一帧限制, 不等于推理能力)
            capacity_fps = round(1000.0 / avg_ms, 1) if avg_ms > 0 else 0.0
            out[sid] = {
                "online": st["online"],
                "frames": st["frame_count"],
                "fps": min(capacity_fps, 60.0),
                "sample_fps": min(sample_fps, 30.0),
                "infer_ms_avg": avg_ms,
                "backlog": len(st["backlog"]),
                "last_frame_at": st["last_frame_at"],
            }
        return out
