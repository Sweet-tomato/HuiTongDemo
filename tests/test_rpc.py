"""gRPC 可选层的契约测试：开关、降级、真 RPC 往返。

不要求外部服务常驻：用 in-process grpc server 起真实服务，测完即停。
"""
from __future__ import annotations

import json
from concurrent import futures
from datetime import datetime

import grpc
import pytest

from app.core import contracts as C
from app.core.config import settings
from app.rpc import codec
from app.rpc.generated import huitong_pb2 as pb
from app.rpc.generated import huitong_pb2_grpc as rpc_pb_grpc


# ---------------------------------------------------------------- codec ----
def test_codec_roundtrip_datetime_tuple_nested():
    frame = C.FramePacket(
        station_id="ST-A",
        ts=datetime(2026, 11, 26, 12, 0, 0),
        forced_events=("overflow", "litter"),
        meta={"k": 1},
    )
    restored = codec.restore(C.FramePacket, json.loads(codec.encode(frame)))
    assert restored.ts == frame.ts
    assert restored.forced_events == ("overflow", "litter")  # JSON 变 list，复原回 tuple
    assert restored.meta == {"k": 1}


def test_frame_to_msg_encodes_raw_image_for_rpc():
    """RTSP 直通帧没有 base64, 跨进程必须编码成图片字节, 否则对端拿不到画面."""
    import cv2
    import numpy as np

    image = np.zeros((48, 64, 3), dtype=np.uint8)
    image[:, :, 1] = 200
    frame = C.FramePacket(
        station_id="ST-A",
        ts=datetime(2026, 11, 26, 12, 0, 0),
        image=image,
        width=64,
        height=48,
        source="rtsp",
    )
    msg = codec.frame_to_msg(frame)
    assert msg.image, "只有 ndarray 的帧也必须带图像字节"
    back = codec.msg_to_frame(msg)
    payload = np.frombuffer(__import__("base64").b64decode(back.image_b64.split(",", 1)[-1]), dtype=np.uint8)
    decoded = cv2.imdecode(payload, cv2.IMREAD_COLOR)
    assert decoded.shape[:2] == (48, 64)


def test_codec_roundtrip_route_plan():
    plan = C.RoutePlan(
        created_at=datetime(2026, 11, 26, 12, 0, 0),
        stops=[
            C.RouteStop(
                order=1,
                station_id="ST-A",
                station_name="A",
                eta_minutes=5.0,
                predicted_full_at=datetime(2026, 11, 26, 12, 30, 0),
                distance_km=1.2,
                urgency=0.9,
            )
        ],
        total_distance_km=1.2,
        estimated_minutes=10.0,
        baseline_minutes=20.0,
        saved_minutes=10.0,
    )
    got = codec.restore(C.RoutePlan, json.loads(codec.encode(plan)))
    assert got.stops[0].predicted_full_at == plan.stops[0].predicted_full_at
    assert got.saved_minutes == 10.0


# ------------------------------------------------------------- stub 服务 ----
class _EchoJudgment(rpc_pb_grpc.JudgmentServiceServicer):
    def Review(self, request, context):
        payload = json.loads(request.payload)
        verdict = C.ReviewVerdict(
            decision="confirm",
            level="P1",
            false_positive_risk=0.15,
            suggestion="去现场",
            workorder_title="t",
            workorder_body="b",
            reason="echo:" + payload["station_name"],
            model="echo",
        )
        return pb.JsonResponse(payload=codec.encode(verdict))

    def VerifyDisposal(self, request, context):
        outcome = C.VerifyOutcome(passed=True, score=1.0, reason="ok", checker="echo")
        return pb.JsonResponse(payload=codec.encode(outcome))

    def Health(self, request, context):
        return pb.HealthReply(ok=True, service="judgment", detail="echo")


@pytest.fixture
def judgment_server():
    max_bytes = 32 * 1024 * 1024
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=2),
        options=(
            ("grpc.max_send_message_length", max_bytes),
            ("grpc.max_receive_message_length", max_bytes),
        ),
    )
    rpc_pb_grpc.add_JudgmentServiceServicer_to_server(_EchoJudgment(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    yield f"127.0.0.1:{port}"
    server.stop(0)


def _request():
    return C.ReviewRequest(
        case_id="C-1",
        station_id="ST-A",
        station_name="站点A",
        event_type="overflow",
        level_hint="P1",
        started_at=datetime(2026, 11, 26, 12, 0, 0),
        duration_seconds=6.0,
        hit_frames=3,
        avg_confidence=0.8,
        recent_same_type_cases=0,
    )


class _LocalReviewer:
    name = "local-stub"

    def review(self, request):
        return C.ReviewVerdict(
            decision="suppress", level="P2", false_positive_risk=0.9,
            suggestion="local", workorder_title="local", workorder_body="local",
            reason="local", model="local",
        )

    def describe(self):
        return {"engine": "local"}


def test_client_passthrough_when_not_configured(monkeypatch):
    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", "")
    client = GrpcReviewer(_LocalReviewer())
    assert client.name == "local-stub"
    assert client.review(_request()).model == "local"
    assert not client.enabled


def test_client_calls_remote_and_roundtrips(monkeypatch, judgment_server):
    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", judgment_server)
    client = GrpcReviewer(_LocalReviewer())
    verdict = client.review(_request())
    assert verdict.model == "echo"
    assert verdict.reason == "echo:站点A"
    assert client.calls == 1 and client.failures == 0


def test_client_reuses_channel(monkeypatch, judgment_server):
    """channel 必须复用：两次调用拿到的应是同一个对象，且地址不变时不重建。"""
    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", judgment_server)
    client = GrpcReviewer(_LocalReviewer())
    client.review(_request())
    first = client._channel
    client.review(_request())
    assert client._channel is first
    assert client.calls == 2 and client.failures == 0


def test_client_degrades_when_server_unavailable(monkeypatch):
    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", "127.0.0.1:1")  # 必然拒连
    monkeypatch.setattr(settings, "rpc_timeout", 0.5)
    client = GrpcReviewer(_LocalReviewer())
    verdict = client.review(_request())
    assert verdict.model == "local"  # 降级到本地
    assert client.failures == 1
    assert client.last_error


def test_judgment_service_calls_provider_once(monkeypatch):
    """回归：服务端 Review 只调一次 provider（曾因重复调用导致真 LLM 双份费用）。"""
    from app.rpc.servers import JudgmentService

    class _CountingProvider:
        name = "counting"

        def __init__(self):
            self.review_calls = 0

        def review(self, payload):
            self.review_calls += 1
            return {
                "severity": "warning", "false_positive": False,
                "assigned_role": "cleaner", "summary": "s",
            }

    provider = _CountingProvider()
    monkeypatch.setattr("app.reasoning.agent_provider.get_judgment_provider", lambda: provider)
    service = JudgmentService()
    verdict = service.Review(codec.wrap(_request()), None)
    assert provider.review_calls == 1
    assert codec.unwrap(verdict)["model"] == "agent:counting"


def test_channel_creation_is_thread_safe(monkeypatch, judgment_server):
    """回归：模拟器线程与 API 线程同时首次调用，只能建一个 channel。"""
    import threading

    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", judgment_server)
    client = GrpcReviewer(_LocalReviewer())
    barrier = threading.Barrier(8)
    channels = []

    def worker():
        barrier.wait()
        client._get_stub()
        channels.append(client._channel)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(channels) == 8
    assert all(c is channels[0] for c in channels)


def test_large_payload_over_grpc_default_limit(monkeypatch, judgment_server):
    """回归：处置照片 base64 可达 8MB，必须超过 gRPC 默认 4MB 限制。"""
    from app.rpc.clients import GrpcVerifier

    monkeypatch.setattr(settings, "rpc_judgment_url", judgment_server)
    client = GrpcVerifier(_LocalVerifier())
    request = C.VerifyRequest(
        case_id="C-BIG", station_id="ST-A", event_type="overflow",
        after_frame=C.FramePacket(station_id="ST-A", ts=datetime.now()),
        photo_b64="x" * (5 * 1024 * 1024),  # 5MB，超过默认 4MB
    )
    outcome = client.verify(request)
    assert outcome.passed
    assert client.failures == 0


class _LocalVerifier:
    name = "local-verifier"

    def verify(self, request):
        raise AssertionError("不应降级到本地：大 payload 应走 RPC 成功")

    def describe(self):
        return {"engine": "local"}


# ------------------------------------------------------------ 熔断器 ----
def test_circuit_opens_after_consecutive_failures(monkeypatch):
    """服务宕机时连续失败达到阈值后熔断: 后续调用短路走本地, 不再付出 timeout."""
    import time

    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", "127.0.0.1:1")
    monkeypatch.setattr(settings, "rpc_timeout", 0.5)
    monkeypatch.setattr(settings, "rpc_circuit_failures", 3)
    monkeypatch.setattr(settings, "rpc_circuit_cooldown", 60.0)
    client = GrpcReviewer(_LocalReviewer())
    for _ in range(3):
        assert client.review(_request()).model == "local"
    assert client.circuit_open
    t = time.perf_counter()
    for _ in range(5):
        client.review(_request())
    assert (time.perf_counter() - t) < 0.1, "熔断期间每次调用不应再等 timeout"
    assert client.calls == 3, "熔断后不应再发起 RPC"


def test_circuit_half_open_probe_and_recovery(monkeypatch, judgment_server):
    """冷却后放行半开探测; 探测成功即闭合恢复远程调用."""
    import time

    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", "127.0.0.1:1")
    monkeypatch.setattr(settings, "rpc_circuit_failures", 2)
    monkeypatch.setattr(settings, "rpc_circuit_cooldown", 0.2)
    monkeypatch.setattr(settings, "rpc_timeout", 0.5)
    client = GrpcReviewer(_LocalReviewer())
    client.review(_request())
    client.review(_request())
    assert client.circuit_open
    # 冷却结束后服务恢复: 半开探测成功 -> 熔断闭合
    monkeypatch.setattr(settings, "rpc_judgment_url", judgment_server)
    time.sleep(0.25)
    verdict = client.review(_request())
    assert verdict.model == "echo", "半开探测应真正打到恢复后的远程服务"
    assert not client.circuit_open
    assert client._consecutive_failures == 0


def test_circuit_probe_failure_reopens(monkeypatch):
    """半开探测失败则重新断开, 且不会放并发探测."""
    import time

    from app.rpc.clients import GrpcReviewer

    monkeypatch.setattr(settings, "rpc_judgment_url", "127.0.0.1:1")
    monkeypatch.setattr(settings, "rpc_circuit_failures", 1)
    monkeypatch.setattr(settings, "rpc_circuit_cooldown", 0.1)
    monkeypatch.setattr(settings, "rpc_timeout", 0.3)
    client = GrpcReviewer(_LocalReviewer())
    client.review(_request())
    assert client.circuit_open
    time.sleep(0.15)
    client.review(_request())  # 半开探测, 仍然失败
    assert client.calls == 2
    assert client.circuit_open, "探测失败必须重新断开"
    client.review(_request())
    assert client.calls == 2, "重新断开后立即调用应被短路"
