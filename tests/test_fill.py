"""视觉反推满溢度: 几何估计 + 与主链路/模拟器的联动."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import settings
from app.core.contracts import Detection
from app.perception.fill_estimate import VisionFillEstimator

# 视觉样张体量大不入库; 只有本地放了样张才跑依赖它的用例
SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "station-sample-1.jpg"
needs_sample = pytest.mark.skipif(not SAMPLE.exists(), reason=f"requires local sample {SAMPLE}")


BIN = Detection("bin", 0.85, (0.20, 0.30, 0.60, 0.90))
OVERFLOW = Detection("overflow", 0.90, (0.22, 0.30, 0.45, 0.55))
LITTER_NEAR = Detection("litter", 0.70, (0.25, 0.88, 0.45, 0.95))
LITTER_FAR = Detection("litter", 0.70, (0.90, 0.05, 0.98, 0.15))


def test_overflow_over_bin_is_near_full():
    estimate = VisionFillEstimator().estimate([BIN, OVERFLOW])
    assert estimate is not None
    assert estimate.method == "vision-overflow"
    assert estimate.value >= 0.90
    assert estimate.confidence >= 0.7
    assert estimate.evidence["exposed_ratio"] > 0


def test_litter_near_bin_is_partial_evidence():
    estimate = VisionFillEstimator().estimate([BIN, LITTER_NEAR])
    assert estimate is not None
    assert estimate.method == "vision-litter"
    assert 0.70 <= estimate.value <= 0.85
    assert estimate.confidence < 0.7


def test_clean_scene_returns_none():
    assert VisionFillEstimator().estimate([BIN]) is None
    assert VisionFillEstimator().estimate([]) is None
    # 远离桶的垃圾不算桶满证据
    assert VisionFillEstimator().estimate([BIN, LITTER_FAR]) is None


def test_overflow_without_bin_still_flags():
    estimate = VisionFillEstimator().estimate([OVERFLOW])
    assert estimate is not None
    assert estimate.method == "vision-overflow-orphan"
    assert estimate.value >= 0.9


@needs_sample
def test_pipeline_updates_fill_from_vision(api):
    original = settings.fill_source
    settings.fill_source = "vision"
    try:
        before = next(s for s in api.get("/api/v1/stations").json() if s["id"] == "ST-A")["fill_ratio"]
        body = api.post("/api/v1/stations/ST-A/samples/station-sample-1.jpg").json()
        estimate = body.get("fill_estimate")
        assert estimate is not None, "样张里有桶+满溢，应给出视觉估计"
        assert estimate["method"] == "vision-overflow"
        assert body["station_fill_ratio"] > 0.85
        after = next(s for s in api.get("/api/v1/stations").json() if s["id"] == "ST-A")["fill_ratio"]
        assert after > max(before, 0.85)

        series = api.get("/api/v1/dispatch/series", params={"limit": 5}).json()["series"]
        st_a = next(s for s in series if s["station_id"] == "ST-A")
        assert st_a["samples"][-1]["v"] >= 0.85
    finally:
        settings.fill_source = original


@needs_sample
def test_default_sim_mode_keeps_fill(api):
    """默认 sim 模式: 视觉估计不应越权改站点负荷率."""
    body = api.post("/api/v1/stations/ST-B/samples/station-sample-1.jpg").json()
    assert body.get("fill_estimate") is None
