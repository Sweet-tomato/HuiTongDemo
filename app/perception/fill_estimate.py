"""视觉反推满溢度: 用检测框几何估桶口外露比例, 代替模拟器灌的 fill_ratio.

思路 (可按现场标定调整):

1. **有 overflow 且与某个桶框重叠** → 已经溢出: 按"外露面积 / 桶框面积"给 0.90~0.99;
2. **有 litter 落在桶框附近** → 桶满外溢的间接证据: 给 0.80, 置信度较低;
3. **只检出桶, 没有溢出/落地垃圾** → 不判断 (返回 None), 保留上一次值或人工校准值.

只做"有证据才更新", 不凭一张干净照片把负荷率压到 0 -- 因为桶内不可见.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings
from app.core.contracts import Detection


def _area(box: tuple[float, float, float, float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _intersection(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def _center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _near(box: tuple[float, float, float, float], target: tuple[float, float, float, float], pad: float = 0.15) -> bool:
    """中心点是否落在 target 外扩 pad 的范围内."""
    cx, cy = _center(box)
    w, h = target[2] - target[0], target[3] - target[1]
    return (
        target[0] - w * pad <= cx <= target[2] + w * pad
        and target[1] - h * pad <= cy <= target[3] + h * pad
    )


@dataclass(slots=True)
class FillEstimate:
    value: float
    confidence: float
    method: str
    evidence: dict[str, Any] = field(default_factory=dict)


class VisionFillEstimator:
    """基于检测框的满溢度估计 (无状态, 可单测)."""

    name = "vision-bbox"

    def estimate(self, detections: list[Detection]) -> FillEstimate | None:
        bins = [d for d in detections if d.class_key == "bin"]
        overflow = [d for d in detections if d.class_key == "overflow"]
        litter = [d for d in detections if d.class_key == "litter"]

        # 1) 溢出框与桶框重叠: 最直接的证据
        best: tuple[float, Detection, Detection] | None = None
        for det in overflow:
            for bin_det in bins:
                bin_area = _area(bin_det.bbox)
                if bin_area <= 0:
                    continue
                ratio = _intersection(det.bbox, bin_det.bbox) / bin_area
                if ratio > 0 and (best is None or ratio > best[0]):
                    best = (ratio, det, bin_det)
        if best is not None:
            ratio, det, _bin_det = best
            # 外露面积占桶框 30% 以上按"完全溢出"处理
            value = min(settings.fill_overflow_floor + 0.09 * min(ratio / 0.30, 1.0), 0.99)
            confidence = min(0.55 + 0.4 * float(det.confidence), 0.95)
            return FillEstimate(
                value=round(value, 3),
                confidence=round(confidence, 3),
                method="vision-overflow",
                evidence={"exposed_ratio": round(ratio, 3), "bins": len(bins)},
            )

        # 2) 只有落地垃圾, 但落在桶附近: 桶满外溢的间接证据
        if bins:
            near_litter = [d for d in litter if any(_near(d.bbox, b.bbox) for b in bins)]
            if near_litter:
                confidence = min(0.35 + 0.3 * max(float(d.confidence) for d in near_litter), 0.6)
                return FillEstimate(
                    value=settings.fill_litter_value,
                    confidence=round(confidence, 3),
                    method="vision-litter",
                    evidence={"litter": len(near_litter), "bins": len(bins)},
                )

        # 3) 有溢出但没桶框: 仍可判"已溢出", 置信度略低
        if overflow:
            det = max(overflow, key=lambda d: d.confidence)
            return FillEstimate(
                value=0.92,
                confidence=round(min(0.45 + 0.35 * float(det.confidence), 0.8), 3),
                method="vision-overflow-orphan",
                evidence={"bins": 0},
            )

        # 4) 画面干净: 不覆盖既有负荷率 (桶内不可见)
        return None
