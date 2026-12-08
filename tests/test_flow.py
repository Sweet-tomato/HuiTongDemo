"""端到端用例: 覆盖五层闭环的关键判定.

运行: python -m pytest tests -q
"""



from __future__ import annotations

from conftest import PHOTO, feed

from app.core import taxonomy
from app.core.config import settings


def test_health_and_meta(api):
    health = api.get("/api/v1/health").json()
    assert health["status"] == "ok"
    assert health["stations"] >= 8, "文档要求管理平台支持 >=8 个站点并发接入"

    meta = api.get("/api/v1/meta").json()
    assert meta["taxonomy"]["levels"]["P0"]["name"] == "紧急"
    assert len(meta["taxonomy"]["events"]) == 6
    assert meta["sla_targets"]["满溢识别准确率"] == ">=90%"


def test_rule_engine_debounce(api):
    """连续 3 帧才立案: 第 1, 2 帧不应生成工单."""
    first = feed(api, "ST-B", ["overflow"], frames=1)
    assert first[0]["cases"] == []

    rest = feed(api, "ST-B", ["overflow"], frames=2)
    opened = [c for frame in rest for c in frame["cases"] if c["action"] in ("pushed", "suppressed")]
    assert opened, "第 3 帧应触发事件立案"
    cases = api.get("/api/v1/cases", params={"station_id": "ST-B"}).json()["cases"]
    assert any(c["event_type"] == "overflow" for c in cases)


def test_vlm_suppresses_false_positive(api):
    """低置信烟雾 2 帧: 规则引擎立案, 但 VLM 判定误报并抑制."""
    frames = feed(api, "ST-C", ["smoke"], frames=2, confidence=0.44)
    suppressed = [c for frame in frames for c in frame["cases"] if c["action"] == "suppressed"]
    assert suppressed, "低置信高危事件应被误报抑制"
    case = api.get(f"/api/v1/cases/{suppressed[0]['case_id']}").json()
    assert case["status"] == "suppressed"
    assert case["verdict"]["decision"] == "suppress"
    assert case["verdict"]["false_positive_risk"] >= 0.5
    # 抑制的工单不产生推送
    assert api.get("/api/v1/pushes", params={"case_id": case["id"]}).json()["pushes"] == []


def test_full_closed_loop(api):
    """满溢 -> P1 推给保洁员 -> 接单 -> 拍照回传 -> 复检核销."""
    feed(api, "ST-A", ["overflow"], frames=3)
    cases = api.get("/api/v1/cases", params={"station_id": "ST-A", "status": "open"}).json()["cases"]
    case = cases[0]
    assert case["level"] == "P1"
    assert case["role"] == "cleaner"
    assert case["status"] == "pushed"

    pushes = api.get("/api/v1/pushes", params={"case_id": case["id"]}).json()["pushes"]
    assert pushes and pushes[0]["role"] == "cleaner"

    ack = api.post(f"/api/v1/cases/{case['id']}/ack", json={"operator": "保洁-张师傅"})
    assert ack.json()["status"] == "acked"

    handled = api.post(
        f"/api/v1/cases/{case['id']}/handle",
        json={"photo_base64": PHOTO, "note": "已清运，桶已清空"},
    )
    assert handled.status_code == 200, handled.text
    body = handled.json()
    assert body["passed"] is True
    assert body["case"]["status"] == "verified"

    # 核销后站点负荷被清空
    station = next(s for s in api.get("/api/v1/stations").json() if s["id"] == "ST-A")
    assert station["fill_ratio"] < 0.3


def test_handle_requires_photo(api):
    feed(api, "ST-A", ["overflow"], frames=3)
    case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    resp = api.post(f"/api/v1/cases/{case['id']}/handle", json={"note": "口头说处理完了"})
    assert resp.status_code == 400


def test_verify_rejects_unresolved_photo(api):
    """处置未整改: 复检仍检出满溢 -> 回退整改并再次推送."""
    feed(api, "ST-A", ["overflow"], frames=3)
    case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    resp = api.post(
        f"/api/v1/cases/{case['id']}/handle",
        json={"photo_base64": PHOTO, "note": "到场但没带清运车", "simulate_unresolved": True},
    )
    body = resp.json()
    assert body["passed"] is False
    assert body["case"]["status"] == "rejected"
    timeline = api.get(f"/api/v1/cases/{case['id']}").json()["timeline"]
    assert any(item["kind"] == "verify" for item in timeline)


def test_rejected_photo_preserves_fill_until_successful_retry(api, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.core.contracts import VerifyOutcome

    ctx = api.app.state.ctx
    store = ctx.store
    store.update_station("ST-A", fill_ratio=0.90)
    case_id = feed(api, "ST-A", ["overflow"])[-1]["cases"][0]["case_id"]
    before = store.fill_samples("ST-A")
    pushes = store.list_pushes(case_id=case_id)
    monkeypatch.setattr(ctx.pipeline.verifier, "verify", lambda request: VerifyOutcome(False, 0.9, "仍有满溢"))

    def handle():
        return api.post(f"/api/v1/cases/{case_id}/handle", json={"photo_base64": PHOTO})

    rejected = handle().json()
    assert not rejected["passed"] and rejected["case"]["status"] == "rejected"
    assert rejected["case"]["escalation_due_at"] and len(store.list_pushes(case_id=case_id)) > len(pushes)
    assert store.get_station("ST-A").fill_ratio == 0.90 and store.fill_samples("ST-A") == before

    monkeypatch.setattr(ctx.pipeline.verifier, "verify", lambda request: VerifyOutcome(True, 1.0, "已清运"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        retries = [pool.submit(handle) for _ in range(2)]
    assert sorted(f.result().status_code for f in retries) == [200, 409]
    assert store.get_case(case_id)["status"] == "verified" and store.get_station("ST-A").fill_ratio == 0.18
    assert [v for _, v in store.fill_samples("ST-A")] == [v for _, v in before] + [0.18]


def test_cleanup_rolls_back_if_timeline_write_fails(api, monkeypatch):
    import sqlite3

    import pytest

    from app.core.contracts import VerifyOutcome

    ctx = api.app.state.ctx
    case_id = feed(api, "ST-A", ["overflow"])[-1]["cases"][0]["case_id"]
    before = ctx.store.get_station("ST-A").fill_ratio, ctx.store.fill_samples("ST-A")
    monkeypatch.setattr(ctx.pipeline.verifier, "verify", lambda request: VerifyOutcome(True, 1.0, "已清运"))

    def fail(*args):
        raise sqlite3.OperationalError("timeline write failed")

    monkeypatch.setattr(ctx.store, "add_timeline", fail)
    with pytest.raises(sqlite3.OperationalError, match="timeline write failed"):
        ctx.pipeline.handle_case(case_id, PHOTO)
    assert ctx.store.get_case(case_id)["status"] == "pushed"
    assert (ctx.store.get_station("ST-A").fill_ratio, ctx.store.fill_samples("ST-A")) == before


def test_fire_is_p0_and_dual_channel_when_configured(api):
    feed(api, "ST-B", ["fire"], frames=2, confidence=0.93)
    case = next(
        c for c in api.get("/api/v1/cases", params={"station_id": "ST-B"}).json()["cases"]
        if c["event_type"] == "fire"
    )
    assert case["level"] == "P0"
    assert case["role"] in ("property", "grid")
    channels = {p["channel"] for p in api.get("/api/v1/pushes", params={"case_id": case["id"]}).json()["pushes"]}
    assert "inapp" in channels

    # 配置 Apprise 外部通道后, 高危事件自动走双通道
    ctx = api.app.state.ctx
    original = settings.apprise_urls
    settings.apprise_urls = ("json://demo-apprise-channel",)
    try:
        assert ctx.pipeline.dispatcher.channels_for("P0", "fire") == ["inapp", "apprise"]
        assert ctx.pipeline.dispatcher.channels_for("P2", "litter") == ["inapp"]
    finally:
        settings.apprise_urls = original


def test_aggregation_merges_duplicates(api):
    """同一站点同类事件在聚合窗口内重复触发 -> 合并到同一工单."""
    feed(api, "ST-D", ["litter"], frames=3)
    case = api.get("/api/v1/cases", params={"station_id": "ST-D"}).json()["cases"][0]
    # 先让事件被自动关闭 (连续 4 帧无目标)
    feed(api, "ST-D", [], frames=5)
    # 冷却期后再连续检出, 重新立案 -> 应聚合到已有工单
    feed(api, "ST-D", ["litter"], frames=6)
    same = api.get(f"/api/v1/cases/{case['id']}").json()
    assert same["duplicate_count"] >= 1
    total = api.get("/api/v1/cases", params={"station_id": "ST-D", "event_type": "litter"}).json()["total"]
    assert total == 1, "重复告警不应刷出多条工单"


def test_escalation_after_timeout(api):
    original = settings.escalation_seconds
    settings.escalation_seconds = -1.0
    try:
        feed(api, "ST-A", ["overflow"], frames=3)
        case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
        assert case["level"] == "P1"
        assert case["status"] == "pushed"
        ctx = api.app.state.ctx
        escalated = ctx.pipeline.sweep_escalations()
        assert escalated, "超时未处置应触发升级"
        refreshed = api.get(f"/api/v1/cases/{case['id']}").json()
        assert refreshed["level"] == "P0"
        assert refreshed["status"] == "escalated"
        timeline_kinds = {item["kind"] for item in refreshed["timeline"]}
        assert "escalate" in timeline_kinds
    finally:
        settings.escalation_seconds = original


def test_edge_offline_caches_then_flushes(api):
    api.post("/api/v1/stations/ST-F/edge/offline")
    frames = feed(api, "ST-F", ["overflow"], frames=3)
    assert all(frame["cached"] for frame in frames), "离线时不应上云处理"
    status = api.get("/api/v1/edge/status").json()
    backlog = next(s for s in status["stations"] if s["station_id"] == "ST-F")["backlog"]
    assert backlog >= 3

    api.post("/api/v1/stations/ST-F/edge/online")
    replay = api.post("/api/v1/stations/ST-F/edge/flush").json()
    assert replay["replayed_frames"] >= 3
    cases = api.get("/api/v1/cases", params={"station_id": "ST-F"}).json()["cases"]
    assert cases, "补传后应补出工单"


def test_forecast_and_route_plan(api):
    ctx = api.app.state.ctx

    from datetime import datetime, timedelta

    start = datetime.now() - timedelta(minutes=40)
    for i in range(20):
        ctx.store.add_fill_sample("ST-A", 0.40 + i * 0.02, at=start + timedelta(minutes=2 * i))

    predictions = api.get("/api/v1/dispatch/predictions").json()["predictions"]
    target = next(p for p in predictions if p["station_id"] == "ST-A")
    assert target["eta_minutes"] is not None
    assert target["slope_per_hour"] > 0

    plan = api.post("/api/v1/dispatch/plan").json()
    assert 1 <= len(plan["stops"]) <= 8, "路线只安排需要清运的站点"
    assert plan["estimated_minutes"] > 0
    assert plan["total_distance_km"] > 0
    assert plan["saved_minutes"] >= 0
    orders = [stop["order"] for stop in plan["stops"]]
    assert orders == list(range(1, len(orders) + 1))
    assert plan["baseline_minutes"] > plan["estimated_minutes"]


def test_role_task_inbox(api):
    feed(api, "ST-G", ["mixed_waste"], frames=2, confidence=0.8)
    tasks = api.get("/api/v1/tasks", params={"role": "grid"}).json()
    assert tasks["count"] >= 1
    assert all(t["role"] == "grid" for t in tasks["tasks"])
    assert any(t["event_type"] == "mixed_waste" for t in tasks["tasks"])


def test_metrics_shape(api):
    feed(api, "ST-H", ["overflow"], frames=3)
    metrics = api.get("/api/v1/metrics").json()
    assert metrics["edge"]["stations"] >= 8
    assert "suppression_rate" in metrics["intel"]
    assert metrics["sla_targets"]["fire_push_seconds"] == 5.0
    assert isinstance(metrics["ops"]["push_p95_ms"], float)


def test_metrics_reports_end_to_end_latency(api):
    """开单后 /metrics 应给出"采集→工单"的端到端延迟分布."""
    feed(api, "ST-H", ["overflow"], frames=3)
    latency = api.get("/api/v1/metrics").json()["latency"]
    assert latency["samples"] >= 1
    assert 0.0 <= latency["frame_to_case_p50_ms"] <= latency["frame_to_case_p95_ms"]


def test_latency_ignores_frames_without_case(api):
    """未触发工单的帧不应污染端到端延迟样本."""
    ctx = api.app.state.ctx
    before = len(ctx.pipeline._case_latencies)
    feed(api, "ST-G", ["overflow"], frames=1, confidence=0.1)  # 置信度过低, 不开单
    assert len(ctx.pipeline._case_latencies) == before


def test_normalize_strips_escaped_bom():
    """fire_smoke_p2.onnx 的 names 含字面 \\ufeff 文本, 归一化后须能映射 fire."""

    from app.perception.edge_onnx import _normalize
    assert _normalize("\\ufeffFire") == "fire"
    assert _normalize("﻿Fire") == "fire"  # 真 BOM 字符 (显式 \ufeff)


def test_onnx_detector_runs_on_sample(api, tmp_path, monkeypatch):
    """真实 YOLOv8 ONNX 推理: 示例画面 -> 结构化检测结果."""
    import base64

    info = api.get("/api/v1/detector").json()
    if not info.get("onnx_loaded"):
        import pytest

        pytest.skip("未加载 ONNX 模型（缺少 model/ 权重或 onnxruntime）")

    assert "engine" in info

    samples = api.get("/api/v1/samples").json()["samples"]
    if not samples:
        (tmp_path / "frame.png").write_bytes(base64.b64decode(PHOTO.split(",", 1)[1]))
        monkeypatch.setattr(settings, "samples_dir", tmp_path)
        samples = api.get("/api/v1/samples").json()["samples"]
    assert samples, "应至少有一张示例画面"
    resp = api.post(f"/api/v1/stations/ST-A/samples/{samples[0]['name']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["engine"] == "onnx"
    assert body["image_received"] is True
    assert isinstance(body["detections"], list)
    for det in body["detections"]:
        assert 0.0 <= det["confidence"] <= 1.0
        assert len(det["bbox"]) == 4


def test_route_planner_is_ortools(api):
    ctx = api.app.state.ctx
    assert ctx.pipeline.planner.name == "ortools-cvrptw"
    plan = api.post("/api/v1/dispatch/plan").json()
    assert plan["solver"] == "ortools-cvrptw"


def test_bin_color_service_classifies_crop(api):
    """A. 本地 ResNet18 颜色权重给桶体补 bin_type."""
    import numpy as np
    import pytest

    ctx = api.app.state.ctx
    detector = ctx.pipeline.detector
    onnx = getattr(detector, "onnx", None)
    service = getattr(onnx, "bin_color", None) if onnx else None
    if service is None or not service.loaded:
        pytest.skip("未加载桶体颜色模型（缺 torch 或权重）")

    blue = np.zeros((128, 128, 3), dtype=np.uint8)
    blue[:, :, 0] = 210
    result = service.classify_crop(blue, (0.0, 0.0, 1.0, 1.0))
    assert result is not None
    assert result["label"] in service.labels
    assert result["bin_type"]
    assert result["bin_type_name"]


def test_ecoscout_http_detector_maps_and_reports_failure():
    """B. HTTP 模式: 映射 Ecoscout 返回结构, 失败时返回 None 以便降级."""
    import base64
    import io
    from datetime import datetime

    import httpx
    from PIL import Image

    from app.core.contracts import FramePacket
    from app.perception.edge_http import EcoscoutHttpDetector
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 200, 200)).save(buf, format="PNG")
    image = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    frame = FramePacket(station_id="ST-A", ts=datetime.now(), image_b64=image)

    payload = {
        "detections": [
            {"class_id": 1, "confidence": 0.91, "bbox": [6, 8, 30, 58], "source": "garbage"},
            {"class_id": 4, "confidence": 0.7, "bbox": [2, 2, 20, 20], "source": "smoke"},
            {"class_id": 0, "confidence": 0.8, "bbox": [1, 1, 60, 60], "bin_type_key": "recyclable",
             "bin_type_name": "可回收物", "bin_color": "blue"},
            {"class_id": 99, "confidence": 0.9, "bbox": [0, 0, 1, 1]},
        ]
    }
    ok_client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)))
    detector = EcoscoutHttpDetector(base_url="http://ecoscout.test", client=ok_client)
    detections = detector.try_detect(frame)
    assert detections is not None
    assert {d.class_key for d in detections} == {"overflow", "smoke", "bin"}
    bin_detection = next(d for d in detections if d.class_key == "bin")
    assert bin_detection.bin_type == "recyclable"
    assert bin_detection.bin_type_name == "可回收物"
    # 像素 -> 归一化 (64x64 图)
    overflow = next(d for d in detections if d.class_key == "overflow")
    assert 0.0 < overflow.bbox[0] < 1.0 and 0.0 < overflow.bbox[3] <= 1.0

    def boom(request):
        raise httpx.ConnectTimeout("ecoscout timeout")

    broken = EcoscoutHttpDetector(
        base_url="http://ecoscout.test",
        client=httpx.Client(transport=httpx.MockTransport(boom)),
    )
    assert broken.try_detect(frame) is None
    assert broken.last_error


def test_http_mode_degrades_to_twin(api):
    """B. HTTP 不可用时该帧降级数字孪生, 主链路不中断."""
    import base64
    import io
    from datetime import datetime

    import httpx
    from PIL import Image

    from app.core.contracts import FramePacket
    from app.perception.edge import SimulatedDetector
    from app.perception.edge_http import EcoscoutHttpDetector
    from app.perception.edge_onnx import HybridDetector
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 200, 200)).save(buf, format="PNG")
    image = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

    def boom(request):
        raise httpx.ConnectTimeout("down")

    http_detector = EcoscoutHttpDetector(
        base_url="http://ecoscout.test",
        client=httpx.Client(transport=httpx.MockTransport(boom)),
    )
    hybrid = HybridDetector(SimulatedDetector(), None, http=http_detector, mode="http")
    frame = FramePacket(station_id="ST-A", ts=datetime.now(), image_b64=image, fill_ratio=0.95)
    detections = hybrid.detect(frame)
    assert frame.meta["engine"] == "twin(http-degraded)"
    assert any(d.class_key == "overflow" for d in detections)


def test_reviewer_uses_bin_evidence(api):
    """A. 桶体颜色证据进入研判与工单文案."""

    from datetime import datetime

    from app.core.contracts import ReviewRequest
    from app.reasoning.review import MockVlmReviewer
    verdict = MockVlmReviewer().review(
        ReviewRequest(
            case_id="C-TEST",
            station_id="ST-A",
            station_name="南门垃圾分类亭",
            event_type="mixed_waste",
            level_hint="P2",
            started_at=datetime.now(),
            duration_seconds=8,
            hit_frames=3,
            avg_confidence=0.78,
            recent_same_type_cases=0,
            station_fill_ratio=0.7,
            extra={"bins": [{"bin_type_name": "可回收物（蓝色桶）", "bin_color": "blue", "bin_type": "recyclable"}]},
        )
    )
    assert verdict.decision == "confirm"
    assert "桶体" in verdict.workorder_body
    assert "可回收物" in verdict.workorder_body
    assert verdict.false_positive_risk <= 0.25


def test_http_mode_sends_persist_false(api):
    """B. 默认调用 Ecoscout 时带 persist=false & with_image=false, 避免重复台账与多余带宽."""
    import base64
    import io
    from datetime import datetime

    import httpx
    from PIL import Image

    from app.core.contracts import FramePacket
    from app.perception.edge_http import EcoscoutHttpDetector
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (210, 210, 210)).save(buf, format="PNG")
    frame = FramePacket(
        station_id="ST-A",
        ts=datetime.now(),
        image_b64="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
    )

    captured: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json={"detections": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    detector = EcoscoutHttpDetector(base_url="http://ecoscout.test", client=client, persist=False, with_image=False)
    detector.try_detect(frame)
    assert captured["params"] == {"persist": "false", "with_image": "false"}
    assert detector.describe()["persist"] is False

    # 显式打开时 (不推荐) 才会要求落库/返回结果图
    detector2 = EcoscoutHttpDetector(base_url="http://ecoscout.test", client=client, persist=True, with_image=True)
    detector2.try_detect(frame)
    assert captured["params"] == {"persist": "true", "with_image": "true"}


def test_agent_reviewer_and_cooldown_and_tracker(api):
    """自包含的研判智能体 / 分级冷却表 / IoU 跟踪."""

    from datetime import datetime

    from app.core.contracts import Detection, FramePacket, ReviewRequest
    from app.perception.tracker import IoUTracker
    from app.reasoning.agent import AgentReviewer
    from app.reasoning.cooldown import CooldownPolicy
    # 研判: stub provider 走本地规则实现, 也能映射成我们的 verdict
    reviewer = AgentReviewer()
    assert reviewer.available
    verdict = reviewer.review(
        ReviewRequest(
            case_id="C-1",
            station_id="ST-A",
            station_name="南门垃圾分类亭",
            event_type="overflow",
            level_hint="P1",
            started_at=datetime.now(),
            duration_seconds=15,
            hit_frames=4,
            avg_confidence=0.86,
            recent_same_type_cases=0,
            station_fill_ratio=0.9,
        )
    )
    assert verdict.decision in ("confirm", "suppress")
    assert verdict.level in ("P0", "P1", "P2")
    assert verdict.model.startswith("agent:")

    # 冷却: 烟火比垃圾短, 来自本地分级表
    policy = CooldownPolicy()
    assert policy.source == "graded"
    assert policy.seconds_for("fire") < policy.seconds_for("litter")

    # 跟踪: 同一位置的框应拿到同一个 track_id
    tracker = IoUTracker()
    assert tracker.available
    frame = FramePacket(station_id="ST-A", ts=datetime.now())
    first = tracker.annotate([Detection(class_key="overflow", confidence=0.8, bbox=(0.3, 0.4, 0.6, 0.8))], frame)
    second = tracker.annotate([Detection(class_key="overflow", confidence=0.82, bbox=(0.31, 0.41, 0.61, 0.81))], frame)
    assert first[0].track_id is not None
    assert first[0].track_id == second[0].track_id


def test_post_rules_bin_association_and_fire_priority(api):
    """检测后处理: 火焰优先抑制垃圾类; 满溢/落地垃圾关联最近桶体."""

    from app.core.contracts import Detection
    from app.pipeline import Pipeline
    detections = [
        Detection(class_key="bin", confidence=0.8, bbox=(0.1, 0.3, 0.3, 0.9), bin_color="blue",
                  bin_type="recyclable", bin_type_name="可回收物（蓝色桶）"),
        Detection(class_key="overflow", confidence=0.7, bbox=(0.12, 0.35, 0.28, 0.85)),
        Detection(class_key="litter", confidence=0.6, bbox=(0.5, 0.6, 0.7, 0.9)),
    ]
    Pipeline._enrich_detections(detections)
    overflow = next(d for d in detections if d.class_key == "overflow")
    assert overflow.related_bin_type == "recyclable"
    assert overflow.related_bin_type_name.startswith("可回收物")

    fire_frame = [
        Detection(class_key="fire", confidence=0.9, bbox=(0.4, 0.4, 0.5, 0.6)),
        Detection(class_key="litter", confidence=0.6, bbox=(0.5, 0.6, 0.7, 0.9)),
    ]
    Pipeline._enrich_detections(fire_frame)
    assert [d.class_key for d in fire_frame] == ["fire"], "火焰优先应抑制同帧垃圾类告警"


def test_reviewer_and_report_endpoints(api):
    ctx = api.app.state.ctx
    info = api.get("/api/v1/reviewer").json()
    assert "reviewer" in info and "verifier" in info and "tracker" in info and "cooldown" in info
    assert info["tracker"]["engine"] == "iou-tracker"
    assert info["cooldown"]["source"] == "graded"

    feed(api, "ST-A", ["overflow"], frames=3)
    report = api.get("/api/v1/reports/summary").json()
    assert len(report["hourly_cases"]) == 24
    assert report["total_cases"] >= 1
    assert any(item["event_type"] == "overflow" for item in report["class_stats"])
    assert ctx is not None


def test_vlm_semantic_merge_across_types(api):
    """VLM 语义聚合: 同站点 300s 内不同类型告警判为同一起事件 -> 并入已有工单."""
    feed(api, "ST-A", ["overflow"], frames=3)
    first = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    assert first["status"] == "pushed"

    frames = feed(api, "ST-A", ["litter"], frames=3)
    merged = [c for frame in frames for c in frame["cases"] if c["action"] == "merged"]
    assert merged, "落地垃圾应被 VLM 并入满溢工单"
    assert merged[0]["case_id"] == first["id"]
    assert merged[0]["merged_from"] != first["id"]

    detail = api.get(f"/api/v1/cases/{first['id']}").json()
    assert detail["duplicate_count"] >= 1
    kinds = {item["kind"] for item in detail["timeline"]}
    assert {"review", "vlm_summary", "aggregate"} <= kinds
    assert detail["verdict"]["summary"], "VLM 应给出总结"
    assert detail["verdict"]["incident_category"] == "站点满溢外溢"

    merged_case = api.get(f"/api/v1/cases/{merged[0]['merged_from']}").json()
    assert merged_case["status"] == "closed"
    assert "语义聚合" in (merged_case["closed_reason"] or "")


def test_merge_picks_newest_recent_alert(api):
    """回归: recent_alerts 按创建时间倒序, 语义聚合须并入 [0] 最近一条而非 [-1] 最旧一条."""

    from datetime import datetime

    from app.core.contracts import ReviewRequest
    from app.reasoning.agent import AgentReviewer
    from app.reasoning.review import MockVlmReviewer
    recent = [
        {"case_id": "C-NEW", "event_type": "overflow", "status": "pushed", "level": "P1", "age_seconds": 30},
        {"case_id": "C-OLD", "event_type": "litter", "status": "pushed", "level": "P2", "age_seconds": 200},
    ]
    reviewer = AgentReviewer()
    assert reviewer.available
    verdict = reviewer.review(
        ReviewRequest(
            case_id="C-CUR",
            station_id="ST-A",
            station_name="南门垃圾分类亭",
            event_type="litter",
            level_hint="P2",
            started_at=datetime.now(),
            duration_seconds=15,
            hit_frames=4,
            avg_confidence=0.86,
            recent_same_type_cases=0,
            extra={"recent_alerts": recent},
        )
    )
    assert verdict.decision == "merge"
    assert verdict.merged_into == "C-NEW"

    # MockVlmReviewer._pick_merge_target 是同缺陷的孪生路径, 一并回归
    target = MockVlmReviewer._pick_merge_target(recent, "litter")
    assert target["case_id"] == "C-NEW"


def test_builtin_cooldown_is_not_scaled(api):
    """回归: builtin 模式 = 统一 EDGE_COOLDOWN_SECONDS, 不乘 COOLDOWN_SCALE."""

    from app.reasoning.cooldown import CooldownPolicy
    original = (settings.cooldown_mode, settings.cooldown_scale, settings.edge_cooldown_seconds)
    try:
        settings.cooldown_scale = 0.1
        settings.edge_cooldown_seconds = 30
        settings.cooldown_mode = "builtin"
        policy = CooldownPolicy()
        assert policy.source == "builtin"
        assert policy.seconds_for("litter") == 30.0

        settings.cooldown_mode = "graded"
        graded = CooldownPolicy()
        assert graded.seconds_for("litter") == 90.0  # 900 * 0.1, 分级表才缩放
    finally:
        settings.cooldown_mode, settings.cooldown_scale, settings.edge_cooldown_seconds = original


def test_decode_malformed_base64_returns_none(api):
    """回归: 畸形 base64 按"无图"返回 None, 不能让 binascii.Error 冒成 500."""

    from app.perception.edge_onnx import OnnxDetector
    assert OnnxDetector._decode("!!!not-base64!!!") is None
    assert OnnxDetector._decode("a" * 7) is None  # 非法 padding -> binascii.Error
    assert OnnxDetector._decode(f"data:image/jpeg;base64,{'a' * 7}") is None
    assert OnnxDetector._decode("") is None


def test_yolo_backend_handles_both_output_layouts(api):
    """回归: predict 按 names 判定布局, (1,4+C,N) 与 (1,N,4+C) 解出同一检测."""

    from pathlib import Path

    import numpy as np

    from app.perception.yolo_backend import YoloOnnxBackend
    class _FakeSession:
        def __init__(self, output):
            self.output = output

        def run(self, _outputs, _inputs):
            return [self.output]

    backend = YoloOnnxBackend.__new__(YoloOnnxBackend)
    backend.path = Path("fake.onnx")
    backend.loaded = True
    backend.names = {0: "a", 1: "b"}  # 特征宽 = 4 + 2 = 6
    backend.imgsz = 64
    backend.input_name = "images"
    image = np.zeros((64, 64, 3), dtype=np.uint8)

    # 布局一: Ultralytics 默认 (1, 4+C, N)
    out = np.zeros((1, 6, 3), dtype=np.float32)
    out[0, :4, 0] = [32, 32, 10, 10]  # cx, cy, w, h
    out[0, 5, 0] = 0.9               # proposal0 类别 1 置信度 0.9
    backend.session = _FakeSession(out)
    preds = backend.predict(image, 0.5, 0.5)
    assert len(preds) == 1 and preds[0].class_id == 1

    # 布局二: 已转置 (1, N, 4+C)
    out = np.zeros((1, 3, 6), dtype=np.float32)
    out[0, 0] = [32, 32, 10, 10, 0.1, 0.9]
    backend.session = _FakeSession(out)
    preds = backend.predict(image, 0.5, 0.5)
    assert len(preds) == 1 and preds[0].class_id == 1


def test_edge_infers_parallel_across_stations(api):
    """回归: EdgeNode 无站点锁 (评审口径: demo 不上锁), 跨站点 detect 仍真并行.

    若退化回"全局串行"则 ST-B 的 span 不会与任何 ST-A span 重叠;
    同站并发帧的保序性在去掉站点锁后不再断言.
    """
    import threading
    import time
    from datetime import datetime

    from app.core.contracts import FramePacket
    from app.perception.edge import EdgeNode
    spans: list[tuple[str, float, float]] = []
    spans_lock = threading.Lock()

    class _SlowDetector:
        name = "slow-stub"

        def detect(self, frame):
            t0 = time.monotonic()
            time.sleep(0.1)
            with spans_lock:
                spans.append((frame.station_id, t0, time.monotonic()))
            return []

    edge = EdgeNode(_SlowDetector())
    threads = [
        threading.Thread(target=edge.infer, args=(FramePacket(station_id=s, ts=datetime.now()),))
        for s in ("ST-A", "ST-B", "ST-A")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive(), "infer 线程超时未完成"
    assert len(spans) == 3

    a_spans = sorted(s for s in spans if s[0] == "ST-A")
    b_spans = [s for s in spans if s[0] == "ST-B"]
    assert len(a_spans) == 2 and len(b_spans) == 1
    # 跨站确实并行: B 的 100ms 窗口必然落在某一段 A 窗口内,
    # 全局串行实现下两个站点绝不重叠
    overlap = any(b_spans[0][1] < a[2] and a[1] < b_spans[0][2] for a in a_spans)
    assert overlap, "跨站点推理未并行 (疑似退化回全局串行)"


def test_vlm_role_specific_notifications(api):
    """面向不同角色的提示语由 VLM 生成: 同一起火情, 物业与网格员收到的文案不同."""
    feed(api, "ST-B", ["fire"], frames=2, confidence=0.93)
    case = next(
        c for c in api.get("/api/v1/cases", params={"station_id": "ST-B"}).json()["cases"]
        if c["event_type"] == "fire"
    )
    pushes = {
        p["role"]: p["body"] for p in api.get("/api/v1/pushes", params={"case_id": case["id"]}).json()["pushes"]
        if p["channel"] == "inapp"
    }
    assert {"property", "grid"} <= set(pushes)
    assert pushes["property"] != pushes["grid"], "不同角色的提示语应当不同"
    assert "烟火隐患" in pushes["property"], "提示语应带 VLM 归类"
    assert case["verdict"]["notifications"], "工单里应保存分角色文案"


def test_report_digest_rule_fallback(api):
    feed(api, "ST-D", ["litter"], frames=3)
    digest = api.get("/api/v1/reports/digest").json()
    assert digest["source"] in ("rule", "vlm")
    assert digest["summary"] and len(digest["summary"]) > 10
    assert isinstance(digest["top_issues"], list) and digest["top_issues"]
    assert digest["totals"]["total_cases"] >= 1


def test_vlm_verifier_fail_closed_on_degraded(api):
    """VLM 核验降级时必须判不通过 (fail-closed), 不能因为"有照片"就放行."""

    from app.core.contracts import FramePacket, VerifyRequest
    from app.core.utils import now
    from app.reasoning.agent import AgentVlmVerifier
    class FakeProvider:
        name = "langchain"

        def __init__(self, result):
            self.result = result
            self.payload = None

        def verify_disposal(self, payload):
            self.payload = payload
            return self.result

    verifier = AgentVlmVerifier()
    verifier.provider_name = "langchain"

    request = VerifyRequest(
        case_id="C-TEST",
        station_id="ST-A",
        event_type="overflow",
        after_frame=FramePacket(station_id="ST-A", ts=now()),
        photo_b64="data:image/png;base64,AAA",
        note="已清运",
        station_name="南门垃圾分类亭",
    )

    verifier.provider = FakeProvider({"passed": True, "reason": "看着干净", "degraded": True})
    outcome = verifier.verify(request)
    assert outcome.passed is False
    assert "转人工" in outcome.reason
    assert verifier.provider.payload["event_name"] == "垃圾桶满溢"
    assert verifier.provider.payload["station_name"] == "南门垃圾分类亭"

    verifier.provider = FakeProvider({"passed": True, "reason": "桶已清空"})
    assert verifier.verify(request).passed is True


def test_taxonomy_routing_is_consistent(api):
    for key, spec in taxonomy.EVENT_SPECS.items():
        assert spec.roles, f"{key} 必须指定处置角色"
        for role in spec.roles:
            assert role in taxonomy.ROLES


def test_scenario_repeatable(api):
    """一键剧本连续跑两轮: 核销后仍能重新立案 (验证站点负荷不再被帧写回的竞态修复)."""
    ids: list[str] = []
    for round_no in (1, 2):
        scenario = api.post("/api/v1/demo/scenario/closed_loop").json()
        assert scenario["scenario"] == "closed_loop"
        assert scenario["case_ids"], f"第 {round_no} 次剧本应立案并返回非空 case_ids"
        case_id = scenario["case_ids"][0]
        assert case_id not in ids

        ack = api.post(f"/api/v1/cases/{case_id}/ack", json={"operator": "保洁-张师傅"})
        assert ack.status_code == 200, ack.text
        handled = api.post(
            f"/api/v1/cases/{case_id}/handle",
            json={"photo_base64": PHOTO, "note": f"第 {round_no} 轮已清运，桶已清空"},
        )
        assert handled.status_code == 200, handled.text
        assert handled.json()["passed"] is True
        assert handled.json()["case"]["status"] == "verified"
        ids.append(case_id)

        stale = api.post("/api/v1/detections", json={"station_id": "ST-A", "fill_ratio": 0.9})
        assert stale.status_code == 200, stale.text
        station = next(s for s in api.get("/api/v1/stations").json() if s["id"] == "ST-A")
        assert station["fill_ratio"] < 0.3, "帧不应把旧负荷率写回站点（ingest_frame 竞态）"

    cases = api.get(
        "/api/v1/cases", params={"station_id": "ST-A", "event_type": "overflow"}
    ).json()["cases"]
    assert len({case["id"] for case in cases}) >= 2, "两轮剧本应各自生成独立工单"


def test_handle_with_real_png_passes(api):
    """合法 PNG 照片走真实解码路径: 复检未检出满溢, 核销通过."""
    assert PHOTO.startswith("data:image/png;base64,")
    import base64

    import cv2
    import numpy as np

    raw = base64.b64decode(PHOTO.split(",", 1)[1])
    decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None, "PHOTO 必须是 cv2 可解码的合法 PNG"

    feed(api, "ST-A", ["overflow"], frames=3)
    case = api.get(
        "/api/v1/cases", params={"station_id": "ST-A", "event_type": "overflow"}
    ).json()["cases"][0]

    resp = api.post(
        f"/api/v1/cases/{case['id']}/handle",
        json={"photo_base64": PHOTO, "note": "已清运，桶已清空"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["passed"] is True
    assert body["case"]["status"] == "verified"
    assert body["case"]["photo_after"] == PHOTO


def test_detector_reports_models(api):
    """检测器自述接口: 模型加载状态, 已加载模型清单与失败原因."""
    info = api.get("/api/v1/detector").json()
    for key in ("loaded", "models", "errors"):
        assert key in info, f"/api/v1/detector 缺少 {key} 字段"
    assert isinstance(info["loaded"], bool)
    assert isinstance(info["models"], list)
    assert isinstance(info["errors"], list)
    if info["loaded"]:
        assert len(info["models"]) >= 1, "loaded=True 时至少应报告一个模型"
        for model in info["models"]:
            assert model.get("mapped"), f"{model.get('file')} 缺少类别映射 mapped"


def test_dispatch_series_shape(api):
    """趋势图接口: 8 个站点, 每个 samples 为 [{t, v}], 且 limit 生效."""
    store = api.app.state.ctx.store
    for i in range(12):  # 种子数据每个站点 1 个采样, 补 12 个以验证截断
        store.add_fill_sample("ST-A", 0.20 + i * 0.01)

    series = api.get("/api/v1/dispatch/series", params={"limit": 10}).json()["series"]
    assert len(series) == 8
    by_station = {item["station_id"]: item["samples"] for item in series}
    for station_id, samples in by_station.items():
        assert isinstance(samples, list) and samples, f"{station_id} 缺少负荷采样"
        assert len(samples) <= 10, "samples 数量不应超过 limit"
        for point in samples:
            assert set(point) == {"t", "v"}
            assert len(point["t"]) == 8, f"时间格式应为 HH:MM:SS：{point['t']}"
            assert 0.0 <= point["v"] <= 1.0
    assert len(by_station["ST-A"]) == 10, "超过 limit 的采样应被截断"


def test_rejected_case_escalates_again(api):
    """回退整改不是终点: rejected 也要进升级扫描, 否则整改超时工单永远卡死."""
    original = settings.escalation_seconds
    settings.escalation_seconds = -1.0  # 让所有 due_at 立即过期
    try:
        feed(api, "ST-A", ["overflow"], frames=3)
        case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
        handled = api.post(
            f"/api/v1/cases/{case['id']}/handle",
            json={"photo_base64": PHOTO, "simulate_unresolved": True},
        )
        rejected_case = handled.json()["case"]
        assert rejected_case["status"] == "rejected"

        escalated = api.app.state.ctx.pipeline.sweep_escalations()
        assert escalated, "rejected 工单整改超时应继续升级"
        refreshed = api.get(f"/api/v1/cases/{case['id']}").json()
        assert refreshed["status"] == "escalated"
        assert refreshed["level"] == taxonomy.next_level(rejected_case["level"])
    finally:
        settings.escalation_seconds = original


def test_manual_escalate_rejects_terminal_case(api):
    """已核销的工单不能再人工升级 (与 ack/handle 的终态校验对齐), 返回 409."""
    feed(api, "ST-A", ["overflow"], frames=3)
    case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    api.post(
        f"/api/v1/cases/{case['id']}/handle",
        json={"photo_base64": PHOTO, "note": "已清运"},
    )
    resp = api.post(f"/api/v1/cases/{case['id']}/escalate", json={"reason": "试试"})
    assert resp.status_code == 409, resp.text
    assert api.get(f"/api/v1/cases/{case['id']}").json()["status"] == "verified"


def test_list_cases_excludes_photo(api):
    """列表查询不带照片列 (base64 动辄数 MB); 详情页才返回 photo_after."""
    feed(api, "ST-A", ["overflow"], frames=3)
    case = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    api.post(
        f"/api/v1/cases/{case['id']}/handle",
        json={"photo_base64": PHOTO, "note": "已清运"},
    )
    listed = api.get("/api/v1/cases", params={"station_id": "ST-A"}).json()["cases"][0]
    assert "photo_after" not in listed, "列表响应不应携带照片 base64"
    detail = api.get(f"/api/v1/cases/{case['id']}").json()
    assert detail["photo_after"] == PHOTO, "详情响应应携带照片"


def test_detections_image_too_large(api):
    """/detections 的 image_base64 超上限应 413(与 handle 的照片上限口径一致)."""
    resp = api.post(
        "/api/v1/detections",
        json={"station_id": "ST-A", "image_base64": "x" * 8_000_001},
    )
    assert resp.status_code == 413


def test_prune_history(api):
    """时序表 TTL 清理: 过期的 fill_samples / edge_frames / audit_logs 被清掉, 新数据保留."""

    from datetime import datetime, timedelta

    from app.core.utils import ts
    store = api.app.state.ctx.store
    old = datetime.now() - timedelta(hours=48)
    store.add_fill_sample("ST-A", 0.5, at=old)
    store.add_fill_sample("ST-A", 0.6)  # 新采样应保留
    store._conn.execute(
        "INSERT INTO audit_logs(ts, action, target_type, community_id) VALUES (?,?,?,?)",
        (ts(old), "old-action", "test", "C-001"),
    )
    store._conn.execute(
        "INSERT INTO audit_logs(ts, action, target_type, community_id) VALUES (?,?,?,?)",
        (ts(), "fresh-action", "test", "C-001"),
    )
    store._conn.commit()

    removed = store.prune_history(keep_hours=24.0)
    assert removed["fill_samples"] >= 1
    assert removed["audit_logs"] >= 1

    samples = store.fill_samples("ST-A", limit=50)
    assert all((datetime.now() - t) < timedelta(hours=24) for t, _ in samples)
    actions = [row["action"] for row in store.list_audit(limit=100)]
    assert "old-action" not in actions
    assert "fresh-action" in actions


def test_tracker_is_scoped_per_station(api):
    """IoU 跟踪按站点隔离: 不同站点的框不能续上同一 track_id."""

    from datetime import datetime

    from app.core.contracts import Detection, FramePacket
    from app.perception.tracker import IoUTracker
    tracker = IoUTracker()
    if not tracker.available:
        import pytest

        pytest.skip("IoU 跟踪未启用")

    frame_a = FramePacket(station_id="ST-A", ts=datetime.now())
    frame_b = FramePacket(station_id="ST-B", ts=datetime.now())
    bbox = (0.3, 0.4, 0.6, 0.8)
    tracker.annotate([Detection("overflow", 0.8, bbox)], frame_a)
    tracker.annotate([Detection("overflow", 0.81, bbox)], frame_a)
    tracker.annotate([Detection("overflow", 0.82, bbox)], frame_b)

    assert set(tracker._engines) == {"ST-A", "ST-B"}, "跟踪状态应按站点隔离"


def test_roles_for_escalation_expands_audience():
    """回归: 升级要扩通知面 — 事件角色 ∪ 等级角色; overflow 升 P0 应并入物业+网格员."""
    assert set(taxonomy.roles_for("P1", "overflow")) == {"cleaner"}
    assert set(taxonomy.roles_for("P0", "overflow")) == {"cleaner", "property", "grid"}
    # 立案级不变: fire 基线就是 P0, 并集退化为事件自身角色
    assert set(taxonomy.roles_for("P0", "fire")) == {"property", "grid"}


def test_phase_backfilled_by_clock(api):
    """回归: 上传帧 phase 缺省时按钟点回填并落库, 不再恒为种子值 day."""

    from app.core.utils import current_phase
    feed(api, "ST-A", [], frames=1)
    station = api.app.state.ctx.store.get_station("ST-A")
    assert station.phase == current_phase()


def test_scheduler_owns_long_lived_jobs(api):
    """回归: 升级扫描/历史裁剪挂在 context 共享调度器上, 与模拟器是否运行无关."""
    ctx = api.app.state.ctx
    assert ctx.simulator._scheduler is ctx.scheduler
    assert ctx.simulator._owns_scheduler is False
    # 调度器未启动时 job 在 pending 列表而非 jobstore, 两种形态都兼容地取 id
    pending = getattr(ctx.scheduler, "_pending_jobs", None)
    if pending:
        job_ids = {item[0].id if isinstance(item, tuple) else item.id for item in pending}
    else:
        job_ids = {job.id for job in ctx.scheduler.get_jobs()}
    assert "escalation_sweep" in job_ids
    if settings.retention_hours > 0:
        assert "history_prune" in job_ids


def test_forced_confidence_zero_not_swallowed(api):
    """回归: forced_confidence=0.0 是合法注入值, `or` 判空会把它吞成 0.86."""
    resp = api.post(
        "/api/v1/detections",
        json={"station_id": "ST-A", "forced_events": ["overflow"], "forced_confidence": 0.0},
    )
    assert resp.status_code == 200, resp.text
    conf = resp.json()["detections"][0]["confidence"]
    assert conf < 0.05, f"0.0 置信度被吞成默认值: {conf}"


def test_edge_backlog_is_bounded(api):
    """回归: 离线缓存 deque 有 maxlen 上限, 断网站点不能无限堆内存."""
    backlog = api.app.state.ctx.pipeline.edge.state_of("ST-F")["backlog"]
    assert backlog.maxlen is not None and backlog.maxlen > 0


def test_dispatch_series_excludes_disabled(api):
    """回归: /dispatch/series 与 predictions 同口径, 停用站点不进时序."""
    api.delete("/api/v1/stations/ST-C")
    series = api.get("/api/v1/dispatch/series").json()["series"]
    assert "ST-C" not in {s["station_id"] for s in series}
    preds = api.app.state.ctx.pipeline.predictions(station_ids=["ST-A"])
    assert {p["station_id"] for p in preds} <= {"ST-A"}


def test_stations_include_coordinates(api):
    """回归: 站点卡片要出坐标 (控制台地图依赖), response_model 不能裁掉 lat/lng."""
    station = api.get("/api/v1/stations").json()[0]
    assert station["lat"] != 0.0 and station["lng"] != 0.0


def test_overview_honors_station_scope(api):
    """回归: overview/metrics 聚合按站点范围收窄 (行级隔离的最小验证)."""
    feed(api, "ST-A", ["overflow"], frames=3)
    ctx = api.app.state.ctx
    scoped = ctx.pipeline.overview(station_ids=["ST-A"])
    assert {s["id"] for s in scoped["stations"]} == {"ST-A"}
    assert {c["station_id"] for c in scoped["cases"]} <= {"ST-A"}
    metrics = ctx.pipeline.metrics(station_ids=["ST-A"])
    assert metrics["edge"]["stations"] == 1
