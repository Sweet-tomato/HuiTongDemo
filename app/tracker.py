"""目标跟踪：复用 Ecoscout 的 `app/upgrade/tracker.py`（IoU + 寿命的贪心跟踪）。

作用：给同一目标分配稳定的 `track_id`，让"同一垃圾桶/同一处明火"在多帧间可关联，
为事件去抖、持续时长、跨帧聚合提供依据（生产可平滑替换 ByteTrack）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from .config import settings
from .contracts import Detection, FramePacket

# 事件键 -> 稳定整数 id（Ecoscout tracker 用 class_id 做同类匹配）
_CLASS_IDS: dict[str, int] = {
    "bin": 0,
    "overflow": 1,
    "litter": 2,
    "fire": 3,
    "smoke": 4,
    "mixed_waste": 5,
    "dumping": 6,
}


class _Det:
    """Ecoscout tracker 需要的最小检测对象（class_id/class_name/confidence/bbox 像素）。"""

    __slots__ = ("class_id", "class_name", "confidence", "bbox")

    def __init__(self, class_id: int, class_name: str, confidence: float, bbox: list[int]) -> None:
        self.class_id = class_id
        self.class_name = class_name
        self.confidence = confidence
        self.bbox = bbox


def _load_track_engine() -> Any:
    path = Path(settings.ecoscout_root) / "app" / "upgrade" / "tracker.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("ecoscout_tracker", path)
        if not spec or not spec.loader:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["ecoscout_tracker"] = module
        spec.loader.exec_module(module)
        return module.TrackEngine
    except Exception:  # noqa: BLE001
        return None


class IoUTracker:
    name = "ecoscout-iou-tracker"

    def __init__(self, frame_w: int = 1280, frame_h: int = 720) -> None:
        self.frame_w = frame_w
        self.frame_h = frame_h
        engine_cls = _load_track_engine() if settings.tracker_enabled else None
        self.engine = engine_cls() if engine_cls else None
        self.available = self.engine is not None

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "available": self.available,
            "iou_match_threshold": getattr(self.engine, "iou_match_threshold", None),
            "max_age_seconds": getattr(self.engine, "max_age_seconds", None),
        }

    def annotate(self, detections: list[Detection], frame: FramePacket) -> list[Detection]:
        """给每条检测补 track_id（原地修改并返回）。"""
        if not self.available or not detections:
            return detections
        try:
            payload = [
                _Det(
                    class_id=_CLASS_IDS.get(det.class_key, 99),
                    class_name=det.class_key,
                    confidence=det.confidence,
                    bbox=[
                        int(det.bbox[0] * self.frame_w),
                        int(det.bbox[1] * self.frame_h),
                        int(det.bbox[2] * self.frame_w),
                        int(det.bbox[3] * self.frame_h),
                    ],
                )
                for det in detections
            ]
            tracks = self.engine.update(payload)
            for det, track in zip(detections, tracks):
                det.track_id = int(track.track_id)
        except Exception:  # noqa: BLE001 - 跟踪失败不影响检测
            pass
        return detections
