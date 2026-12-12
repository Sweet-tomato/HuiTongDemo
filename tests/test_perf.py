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
    # 集中式多路并发实测上限 2 最优; 单流边缘场景用 override 显式调大
    assert resolve_ort_threads(16, 1) == 2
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


def test_preprocess_matches_reference_formula():
    """blobFromImage 快速路径必须与 cvtColor+astype/255+transpose 等价."""
    import cv2
    import numpy as np

    from app.perception.yolo_backend import YoloOnnxBackend, _letterbox

    backend = object.__new__(YoloOnnxBackend)
    backend.imgsz = 640

    rng = np.random.default_rng(20261126)
    image = rng.integers(0, 256, (360, 540, 3), dtype=np.uint8)
    blob, scale, pad_x, pad_y = backend.preprocess(image)

    canvas, ref_scale, ref_pad_x, ref_pad_y = _letterbox(image, 640)
    reference = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    reference = np.transpose(reference, (2, 0, 1))[np.newaxis, ...]

    assert (scale, pad_x, pad_y) == (ref_scale, ref_pad_x, ref_pad_y)
    assert blob.shape == (1, 3, 640, 640) and blob.dtype == np.float32
    assert blob.flags["C_CONTIGUOUS"]
    assert np.allclose(blob, reference, atol=1e-6)


def test_preprocess_returns_contiguous_blob_for_dynamic_size():
    """动态输入尺寸时也要输出连续 NCHW, 避免 ORT 再拷一次."""
    import numpy as np

    from app.perception.yolo_backend import YoloOnnxBackend

    backend = object.__new__(YoloOnnxBackend)
    backend.imgsz = None
    blob, *_ = backend.preprocess(np.zeros((480, 640, 3), dtype=np.uint8))
    assert blob.shape == (1, 3, 640, 640)
    assert blob.flags["C_CONTIGUOUS"]


def test_slow_review_blocks_neither_station(api, monkeypatch):
    """慢研判既不卡同站送帧也不卡别站送帧: 异步模式下 ingest 与研判完全解耦.

    异步化后的更强保证: 送帧线程只完成落库与去抖 (毫秒级), 研判在后台线程池执行;
    工单仍只开一单、只推一次, 且最终结论必须在研判放行后正确回写.
    """
    import time
    from threading import Event

    ctx = api.app.state.ctx
    review = ctx.pipeline.reviewer.review
    entered, release = Event(), Event()

    def held_review(request):
        if request.station_id == "ST-A":
            entered.set()
            assert release.wait(timeout=10)
        return review(request)

    def post(sid, events):
        resp = api.post(
            "/api/v1/detections",
            json={"station_id": sid, "forced_events": events, "forced_confidence": 0.9},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    monkeypatch.setattr(ctx.pipeline.reviewer, "review", held_review)
    for sid in ("ST-A", "ST-B"):
        ctx.store.update_station(sid, fill_ratio=0.95)

    # ST-A 凑满 3 帧开单, 研判在后台被人为按住
    for _ in range(2):
        post("ST-A", ["overflow"])
    started = time.perf_counter()
    opening = post("ST-A", ["overflow"])
    assert opening["cases"][0]["action"] == "pending_review", "异步模式立案应立即返回占位"
    assert entered.wait(timeout=5), "后台研判应已开始并被按住"

    # 同站后续帧与别站开单都不再等研判: 响应都是毫秒级返回
    same = post("ST-A", ["overflow"])
    assert same["cases"][0]["action"] in ("sustain", "aggregate")
    for _ in range(2):
        post("ST-B", ["overflow"])
    other = post("ST-B", ["overflow"])
    assert other["cases"][0]["action"] == "pending_review"
    assert time.perf_counter() - started < 3, "送帧线程不得被慢研判拖住"

    # 放行后两边研判都正确落地: 各产一单, 各推一次
    release.set()
    assert ctx.pipeline.wait_reviews(timeout=10)
    outcome_a = ctx.pipeline.review_outcome(opening["cases"][0]["case_id"])
    outcome_b = ctx.pipeline.review_outcome(other["cases"][0]["case_id"])
    assert outcome_a and outcome_a["action"] == "pushed"
    assert outcome_b and outcome_b["action"] == "pushed"
    cases = ctx.store.list_cases(station_id="ST-A")
    assert len(cases) == 1 and len(ctx.store.list_pushes(case_id=cases[0]["id"])) == 1


def test_station_cards_batch_each_stations_recent_window(api):
    from datetime import datetime, timedelta

    ctx = api.app.state.ctx
    store = ctx.store
    ids = [s.id for s in store.list_stations()]
    start = datetime(2025, 1, 1)
    for i in range(45):
        store.add_fill_sample("ST-A", i / 100, at=start + timedelta(minutes=i))
        store.add_fill_sample("ST-B", (i + 1) / 100, at=start + timedelta(minutes=i))
    history = store.fill_samples_by_station(["ST-A", "ST-B", "missing"])
    for sid, offset in (("ST-A", 0), ("ST-B", 1)):
        assert history[sid] == [(start + timedelta(minutes=i), (i + offset) / 100) for i in range(5, 45)]
    assert history["missing"] == [] and store.fill_samples_by_station([]) == {}
    for count in (1, 4, 8):
        queries = []
        store._conn.set_trace_callback(queries.append)
        try:
            cards = ctx.pipeline.stations_payload(ids[:count])
        finally:
            store._conn.set_trace_callback(None)
        assert [card["id"] for card in cards] == ids[:count]
        assert len(queries) <= 4 and sum("FROM fill_samples" in query for query in queries) == 1


def test_probe_image_size_parses_jpeg_and_png_headers():
    import cv2
    import numpy as np

    from app.media.imageutil import probe_b64_image_size, probe_image_size

    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    for ext in (".jpg", ".png"):
        ok, buf = cv2.imencode(ext, image)
        assert ok
        assert probe_image_size(buf.tobytes()) == (1280, 720)
        import base64

        payload = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()
        assert probe_b64_image_size(payload) == (1280, 720)
    assert probe_image_size(b"not an image") is None


def test_decode_image_bytes_rejects_decompression_bomb():
    import cv2
    import numpy as np
    import pytest
    from fastapi import HTTPException

    from app.api.routes.common import _decode_image_bytes

    # 纯黑 6000x5000 PNG 只有几十 KB, 但解码后会占 90MB 像素内存 -- 必须解码前拦截
    big = np.zeros((5000, 6000, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", big)
    assert ok and len(buf) < 1024 * 1024
    with pytest.raises(HTTPException) as excinfo:
        _decode_image_bytes(buf.tobytes())
    assert excinfo.value.status_code == 413

    small = np.zeros((720, 1280, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", small)
    assert ok and _decode_image_bytes(buf.tobytes()) is not None


def test_transaction_nesting_joins_outer_transaction(tmp_path):
    from app.storage.db import Store

    store = Store(tmp_path / "nested.db")
    with store.transaction():
        store.add_fill_sample("ST-NEST", 0.5)
        with store.transaction():  # 嵌套并入外层, 不做二次 BEGIN
            store.add_fill_sample("ST-NEST", 0.6)
    samples = store.fill_samples("ST-NEST")
    assert len(samples) == 2


def test_ecoscout_describe_uses_cached_health_without_network():
    from app.perception.edge_http import EcoscoutHttpDetector

    detector = EcoscoutHttpDetector(base_url="http://127.0.0.1:1", timeout=0.01)
    health = detector.cached_health()
    assert health["source"] == "unprobed" and health["ok"] is None
    detector._passive_ok, detector._passive_at = True, 1.0
    cached = detector.cached_health()
    assert cached["source"] == "passive" and cached["ok"] is True
