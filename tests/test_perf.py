"""端侧性能相关: ONNX 线程预算、上传帧缩放与解码路径."""

from __future__ import annotations

import base64
import io

import numpy as np
from PIL import Image

from app.core.config import settings
from app.perception.edge_onnx import resolve_ort_threads
from app.pipeline import limit_image_size


def test_resolve_ort_threads_shares_cpu_between_models():
    assert resolve_ort_threads(8, 3) == 2
    assert resolve_ort_threads(4, 3) == 1
    assert resolve_ort_threads(2, 3) == 1
    assert resolve_ort_threads(16, 1) == 4
    assert resolve_ort_threads(8, 3, override=6) == 6


def test_limit_image_size_keeps_aspect_ratio():
    image = np.zeros((200, 100, 3), dtype=np.uint8)
    resized = limit_image_size(image, 100)
    assert resized.shape == (100, 50, 3)

    small = np.zeros((60, 80, 3), dtype=np.uint8)
    assert limit_image_size(small, 100) is small
    assert limit_image_size(small, 0) is small


def _jpeg_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (128, 128, 128)).save(buffer, format="JPEG")
    return buffer.getvalue()


def test_frames_endpoint_decodes_and_limits_upload(api, monkeypatch):
    ctx = api.app.state.ctx
    captured = []
    original = ctx.pipeline.ingest_frame

    def spy(frame):
        captured.append(frame)
        return original(frame)

    monkeypatch.setattr(ctx.pipeline, "ingest_frame", spy)
    monkeypatch.setattr(settings, "ingest_max_dim", 64)

    resp = api.post(
        "/api/v1/stations/ST-A/frames",
        files={"file": ("phone.jpg", _jpeg_bytes(200, 100), "image/jpeg")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["image_received"] is True
    assert captured, "应把解码后的帧送入 pipeline"
    frame = captured[0]
    assert frame.image is not None
    assert frame.image.shape[:2] == (32, 64)
    assert frame.image_b64 is None, "上传帧不应再走 base64 中转"


def test_frames_endpoint_rejects_bad_image(api):
    resp = api.post(
        "/api/v1/stations/ST-A/frames",
        files={"file": ("bad.jpg", b"not-an-image", "image/jpeg")},
    )
    assert resp.status_code == 400
    assert "无法解析" in resp.json()["detail"]


def test_detections_json_decodes_image_for_local_detector(api, monkeypatch):
    ctx = api.app.state.ctx
    captured = []
    original = ctx.pipeline.ingest_frame

    def spy(frame):
        captured.append(frame)
        return original(frame)

    monkeypatch.setattr(ctx.pipeline, "ingest_frame", spy)
    monkeypatch.setattr(settings, "detector_mode", "local")
    monkeypatch.setattr(settings, "ingest_max_dim", 64)

    encoded = base64.b64encode(_jpeg_bytes(200, 100)).decode()
    resp = api.post(
        "/api/v1/detections",
        json={"station_id": "ST-A", "image_base64": "data:image/jpeg;base64," + encoded},
    )
    assert resp.status_code == 200, resp.text
    frame = captured[0]
    assert frame.image is not None
    assert frame.image.shape[:2] == (32, 64)
    assert frame.image_b64 is None
