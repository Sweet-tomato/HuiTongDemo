"""gRPC 服务端：把现有本地实现注册成独立 RPC 进程。

三种启动方式（可分开部署，也可一个进程起全部）：
  python -m app.rpc.servers judgment
  python -m app.rpc.servers edge
  python -m app.rpc.servers planner
  python -m app.rpc.servers all      # 默认，三个服务共用一个进程

服务侧直接复用 app 下现有的类（AgentVlmVerifier / EdgeNode / OrtoolsRoutePlanner），
因此模型、LLM、OR-Tools 都只在服务进程加载一次，主 demo 进程不需要这些重依赖。
"""
from __future__ import annotations

import logging
import sys
from concurrent import futures
from typing import Any

import grpc

from app.core.config import settings
from app.rpc import codec
from app.rpc.generated import huitong_pb2 as pb
from app.rpc.generated import huitong_pb2_grpc as rpc_pb_grpc

logger = logging.getLogger(__name__)


def _reply(value: Any) -> pb.JsonResponse:
    return pb.JsonResponse(payload=codec.encode(value))


class JudgmentService(rpc_pb_grpc.JudgmentServiceServicer):
    """研判 / VLM 核销。服务侧用 agent_provider 的 dict 契约，和本地 AgentReviewer 同一套代码。"""

    def __init__(self) -> None:
        from app.reasoning.agent import AgentReviewer, AgentVlmVerifier
        from app.reasoning.agent_provider import get_judgment_provider

        self.provider = get_judgment_provider()
        self.provider_name = getattr(self.provider, "name", "?")
        # 构造一次复用：避免每请求 new 包装器（其 __init__ 会构造 OpenAI client）
        self.reviewer = AgentReviewer(provider=self.provider)
        self.verifier = AgentVlmVerifier(provider=self.provider)
        self.calls = 0

    def Review(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        self.calls += 1
        payload = codec.decode(request.payload) or {}
        from app.core.contracts import ReviewRequest

        verdict = self.reviewer.review(codec.restore(ReviewRequest, payload))
        return _reply(verdict)

    def VerifyDisposal(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        self.calls += 1
        payload = codec.decode(request.payload) or {}
        from app.core.contracts import VerifyRequest

        outcome = self.verifier.verify(codec.restore(VerifyRequest, payload))
        return _reply(outcome)

    def Health(self, request: pb.Empty, context: Any) -> pb.HealthReply:
        return pb.HealthReply(ok=True, service="judgment", detail=self.provider_name)


class EdgeNodeService(rpc_pb_grpc.EdgeNodeServiceServicer):
    """边缘节点：服务进程持有 detector + tracker + 帧状态，主进程只做编排。"""

    def __init__(self) -> None:
        from app.perception.edge import EdgeNode, SimulatedDetector
        from app.perception.edge_onnx import HybridDetector, OnnxDetector
        from app.perception.tracker import IoUTracker

        twin = SimulatedDetector()
        mode = settings.detector_mode if settings.detector_mode in {"twin", "local", "http"} else "local"
        onnx = OnnxDetector() if mode == "local" and settings.model_enabled else None
        http_detector = None
        if mode == "http":
            from app.perception.edge_http import EcoscoutHttpDetector

            http_detector = EcoscoutHttpDetector()
        detector = HybridDetector(twin, onnx, http=http_detector, mode=mode)
        tracker = IoUTracker() if settings.tracker_enabled else None
        self.node = EdgeNode(detector, tracker=tracker)
        self.calls = 0

    def Infer(self, request: pb.FramePacketMsg, context: Any) -> pb.EdgeResultMsg:
        self.calls += 1
        frame = codec.msg_to_frame(request)
        return codec.result_to_msg(self.node.infer(frame))

    def Flush(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        self.calls += 1
        payload = codec.decode(request.payload) or {}
        return _reply(self.node.flush(str(payload.get("station_id", ""))))

    def SetOnline(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        self.calls += 1
        payload = codec.decode(request.payload) or {}
        self.node.set_online(str(payload.get("station_id", "")), bool(payload.get("online")))
        return _reply({"ok": True})

    def Status(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        self.calls += 1
        payload = codec.decode(request.payload) or {}
        return _reply(self.node.status(list(payload.get("station_ids") or [])))

    def Reset(self, request: pb.Empty, context: Any) -> pb.JsonResponse:
        self.node.reset()
        return _reply({"ok": True})

    def Health(self, request: pb.Empty, context: Any) -> pb.HealthReply:
        return pb.HealthReply(ok=True, service="edge", detail=f"calls={self.calls}")


class PlannerService(rpc_pb_grpc.PlannerServiceServicer):
    """清运路线规划：OR-Tools 只在这个进程里 import 与求解。"""

    def __init__(self) -> None:
        from app.analytics.forecast import OrtoolsRoutePlanner

        self.planner = OrtoolsRoutePlanner()
        self.calls = 0

    def Plan(self, request: pb.JsonRequest, context: Any) -> pb.JsonResponse:
        from app.core.contracts import FillPrediction, Station

        self.calls += 1
        payload = codec.decode(request.payload) or {}
        predictions = codec.restore_list(FillPrediction, payload.get("predictions") or [])
        stations = {
            sid: codec.restore(Station, raw)
            for sid, raw in (payload.get("stations") or {}).items()
        }
        return _reply(self.planner.plan(predictions, stations))

    def Health(self, request: pb.Empty, context: Any) -> pb.HealthReply:
        return pb.HealthReply(ok=True, service="planner", detail=f"calls={self.calls}")


def serve(which: str = "all", port: int | None = None) -> None:
    # 与客户端对称：处置照片 base64 可达 8MB，gRPC 默认 4MB 上限需抬高
    max_bytes = max(1, settings.rpc_max_message_mb) * 1024 * 1024
    options = (
        ("grpc.max_send_message_length", max_bytes),
        ("grpc.max_receive_message_length", max_bytes),
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8), options=options)
    if which in ("all", "judgment"):
        rpc_pb_grpc.add_JudgmentServiceServicer_to_server(JudgmentService(), server)
    if which in ("all", "edge"):
        rpc_pb_grpc.add_EdgeNodeServiceServicer_to_server(EdgeNodeService(), server)
    if which in ("all", "planner"):
        rpc_pb_grpc.add_PlannerServiceServicer_to_server(PlannerService(), server)

    listen_port = port or {
        "judgment": settings.rpc_judgment_port,
        "edge": settings.rpc_edge_port,
        "planner": settings.rpc_planner_port,
    }.get(which, 50200)  # all 模式：三个 service 注册在同一端口
    server.add_insecure_port(f"[::]:{listen_port}")
    server.start()
    logger.info("gRPC %s 服务已启动，端口 %s", which, listen_port)
    print(f"gRPC {which} service listening on :{listen_port}", flush=True)
    server.wait_for_termination()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    which = sys.argv[1].lower() if len(sys.argv) > 1 else "all"
    if which not in {"all", "judgment", "edge", "planner"}:
        raise SystemExit("usage: python -m app.rpc.servers [all|judgment|edge|planner] [port]")
    port = int(sys.argv[2]) if len(sys.argv) > 2 else None
    serve(which, port)


if __name__ == "__main__":
    main()
