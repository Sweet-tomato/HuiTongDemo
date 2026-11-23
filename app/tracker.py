"""目标跟踪: 本仓库自包含的贪心 IoU 跟踪器.

作用: 给同一目标分配稳定的 `track_id`, 让"同一垃圾桶/同一处明火"在多帧间可关联,
为事件去抖, 持续时长, 跨帧聚合提供依据 (生产可平滑替换 ByteTrack).

策略: 同类框按 IoU 降序贪心匹配; 未匹配的检测新建轨迹;
超过 `max_age_seconds` 未被命中的轨迹过期回收.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .config import settings
from .contracts import Detection, FramePacket

# 事件键 -> 稳定整数 id(轨迹只在同类检测间匹配)
_CLASS_IDS: dict[str, int] = {
    "bin": 0,
    "overflow": 1,
    "litter": 2,
    "fire": 3,
    "smoke": 4,
    "mixed_waste": 5,
    "dumping": 6,
}


@dataclass
class _Det:
    """跟踪引擎需要的最小检测对象 (class_id/class_name/confidence/bbox 归一化坐标)."""

    class_id: int
    class_name: str
    confidence: float
    bbox: list[float]


@dataclass
class _Track:
    track_id: int


@dataclass
class _LiveTrack:
    track_id: int
    class_id: int
    bbox: list[float]
    last_seen: float = field(default_factory=time.monotonic)


def _iou(a: list[float], b: list[float]) -> float:
    """两框交并比; bbox 为 [x1, y1, x2, y2]."""
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if inter <= 0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


class TrackEngine:
    """贪心 IoU 跟踪: 每次 update 输入一帧检测, 输出与输入对齐的轨迹列表."""

    iou_match_threshold = 0.3
    max_age_seconds = 6.0

    def __init__(self) -> None:
        self._next_id = 1
        self._tracks: dict[int, _LiveTrack] = {}

    def update(self, detections: list[_Det]) -> list[_Track]:
        now = time.monotonic()
        # 过期轨迹回收
        self._tracks = {
            tid: trk for tid, trk in self._tracks.items() if now - trk.last_seen <= self.max_age_seconds
        }
        # 同类候选对按 IoU 降序贪心匹配
        pairs = [
            (_iou(det.bbox, trk.bbox), idx, tid)
            for idx, det in enumerate(detections)
            for tid, trk in self._tracks.items()
            if trk.class_id == det.class_id
        ]
        pairs.sort(reverse=True)
        assigned: dict[int, int] = {}
        used_tracks: set[int] = set()
        for score, idx, tid in pairs:
            if score < self.iou_match_threshold:
                break
            if idx in assigned or tid in used_tracks:
                continue
            assigned[idx] = tid
            used_tracks.add(tid)

        result: list[_Track] = []
        for idx, det in enumerate(detections):
            tid = assigned.get(idx)
            if tid is None:
                tid = self._next_id
                self._next_id += 1
            self._tracks[tid] = _LiveTrack(
                track_id=tid, class_id=det.class_id, bbox=[float(v) for v in det.bbox]
            )
            result.append(_Track(track_id=tid))
        return result


class IoUTracker:
    name = "iou-tracker"

    def __init__(self) -> None:
        # 每站点一个 TrackEngine: 检测框本就用归一化坐标, 直接把归一化值
        # 送引擎做 IoU, 不再乘固定分辨率 -- IoU 尺度不变, 还省掉 int 取整的精度损失.
        # 若全局单实例, A 站点与 B 站点同位置的同类框会被错配成同一 track_id.
        self._engines: dict[str, TrackEngine] = {}
        self._probe = TrackEngine()
        self.available = settings.tracker_enabled

    def _engine_for(self, station_id: str) -> TrackEngine:
        engine = self._engines.get(station_id)
        if engine is None:
            engine = TrackEngine()
            self._engines[station_id] = engine
        return engine

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "available": self.available,
            "stations_tracked": len(self._engines),
            "iou_match_threshold": self._probe.iou_match_threshold,
            "max_age_seconds": self._probe.max_age_seconds,
        }

    def annotate(self, detections: list[Detection], frame: FramePacket) -> list[Detection]:
        """给每条检测补 track_id(原地修改并返回). 跟踪状态按 station_id 隔离."""
        if not self.available or not detections:
            return detections
        try:
            payload = [
                _Det(
                    class_id=_CLASS_IDS.get(det.class_key, 99),
                    class_name=det.class_key,
                    confidence=det.confidence,
                    bbox=[float(v) for v in det.bbox],
                )
                for det in detections
            ]
            tracks = self._engine_for(frame.station_id).update(payload)
            # zip 天然容错: track 数少于检测数时多余检测保持 track_id=None
            for det, track in zip(detections, tracks):
                det.track_id = int(track.track_id)
        except Exception:  # noqa: BLE001 - 跟踪失败不影响检测
            pass
        return detections
