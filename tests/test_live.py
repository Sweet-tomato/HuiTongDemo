"""手机端实时识别: /live/detect 只做推理, 不写台账 / 不触发规则引擎."""

from __future__ import annotations

import io

from PIL import Image

from app.core.contracts import Detection


def _jpeg(size: tuple[int, int] = (320, 240)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 130, 125)).save(buffer, format="JPEG")
    return buffer.getvalue()


class _StubDetector:
    """替身检测器: 不依赖 model/ 权重, 也便于断言请求确实走了 detector."""

    name = "stub-detector"

    def __init__(self, detections: list[Detection]) -> None:
        self._detections = detections

    def detect(self, frame):  # noqa: ANN001 - 与 Detector Protocol 对齐
        frame.meta["engine"] = "onnx"
        return list(self._detections)


def _post(api, station_id: str = "ST-A", conf: float = 0.0, body: bytes | None = None):
    return api.post(
        f"/api/v1/live/detect?station_id={station_id}&conf={conf}",
        content=_jpeg() if body is None else body,
        headers={"Content-Type": "image/jpeg"},
    )


def test_live_detect_returns_normalized_boxes(api, monkeypatch):
    ctx = api.app.state.ctx
    stub = _StubDetector(
        [
            Detection(
                class_key="overflow",
                confidence=0.91,
                bbox=(0.1, 0.2, 0.5, 0.6),
                model="stub.onnx",
                latency_ms=12.5,
            )
        ]
    )
    monkeypatch.setattr(ctx.pipeline, "detector", stub)
    frames_before = ctx.store.stats()["frames_total"]

    resp = _post(api)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 1
    assert body["committed"] is False
    assert body["engine"] == "onnx"
    assert body["width"] > 0 and body["height"] > 0
    det = body["detections"][0]
    assert det["bbox"] == [0.1, 0.2, 0.5, 0.6]
    assert det["class_name"] == "垃圾桶满溢"
    assert det["confidence"] == 0.91
    # 预览接口不落库: 帧台账不增长
    assert ctx.store.stats()["frames_total"] == frames_before


def test_live_detect_filters_by_confidence(api, monkeypatch):
    ctx = api.app.state.ctx
    monkeypatch.setattr(
        ctx.pipeline,
        "detector",
        _StubDetector(
            [
                Detection(class_key="overflow", confidence=0.9, bbox=(0.0, 0.0, 0.2, 0.2)),
                Detection(class_key="litter", confidence=0.2, bbox=(0.4, 0.4, 0.6, 0.6)),
            ]
        ),
    )

    body = _post(api, conf=0.5).json()

    assert body["count"] == 1
    assert body["detections"][0]["class_key"] == "overflow"


def test_live_detect_rejects_empty_and_unknown_image(api):
    assert _post(api, body=b"").status_code == 400
    assert _post(api, body=b"not-an-image").status_code == 400


def test_live_detect_rejects_oversized_body(api):
    resp = _post(api, body=b"x" * 4_000_001)

    assert resp.status_code == 413


def test_live_detect_unknown_station_is_404(api):
    assert _post(api, station_id="ST-NOT-EXIST").status_code == 404


def test_live_page_is_served(api):
    resp = api.get("/live")

    assert resp.status_code == 200
    assert 'id="overlay"' in resp.text
    assert "/live/detect" in resp.text
