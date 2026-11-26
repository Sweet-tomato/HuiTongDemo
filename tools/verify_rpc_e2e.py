"""端到端自检：连到 :50200 的 gRPC 服务，验证三个 client 真走远程且能往返。

用法：
  terminal 1: python -m app.rpc.servers all
  terminal 2: python tools/verify_rpc_e2e.py
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import config, contracts as C

# 必须在 import 使用 settings 的模块前设好地址
config.settings.rpc_judgment_url = "127.0.0.1:50200"
config.settings.rpc_edge_url = "127.0.0.1:50200"
config.settings.rpc_planner_url = "127.0.0.1:50200"
config.settings.rpc_timeout = 5.0

from app.rpc.clients import GrpcEdgeNode, GrpcReviewer, GrpcRoutePlanner  # noqa: E402


class _LocalReviewer:
    name = "local-reviewer"

    def review(self, request):
        raise AssertionError("不应走到本地：RPC 服务在线")

    def describe(self):
        return {"engine": "local"}


class _LocalEdge:
    name = "local-edge"
    tracker = None

    def infer(self, frame):
        raise AssertionError("不应走到本地：RPC 服务在线")

    def set_online(self, sid, online):
        raise AssertionError("不应走到本地")

    def status(self, ids):
        raise AssertionError("不应走到本地")

    def flush(self, sid):
        raise AssertionError("不应走到本地")

    def state_of(self, sid):
        raise AssertionError("不应走到本地")

    def reset(self):
        raise AssertionError("不应走到本地")


class _LocalPlanner:
    name = "local-planner"

    def plan(self, predictions, stations):
        raise AssertionError("不应走到本地：RPC 服务在线")


def main() -> None:
    # 1) 研判
    reviewer = GrpcReviewer(_LocalReviewer())
    request = C.ReviewRequest(
        case_id="C-RPC", station_id="ST-A", station_name="站点A",
        event_type="overflow", level_hint="P1",
        started_at=datetime.now(), duration_seconds=6.0,
        hit_frames=3, avg_confidence=0.8, recent_same_type_cases=0,
    )
    verdict = reviewer.review(request)
    print(f"[judgment] model={verdict.model} decision={verdict.decision} reason={verdict.reason}")
    assert reviewer.failures == 0, "研判 RPC 失败，检查服务日志"

    # 2) 边缘推理（服务侧持有 detector，本地 _LocalEdge 必然不可用）
    edge = GrpcEdgeNode(_LocalEdge())
    frame = C.FramePacket(
        station_id="ST-A", ts=datetime.now(), fill_ratio=0.95,
        phase="day", forced_events=("overflow",),
    )
    result = edge.infer(frame)
    print(f"[edge] frame_id={result.frame_id} model={result.model} detections={len(result.detections)}")
    assert result.detections and result.detections[0].class_key == "overflow"
    print(f"[edge] status={edge.status(['ST-A'])}")
    assert edge.failures == 0, "边缘 RPC 失败，检查服务日志"

    # 3) 路线规划
    planner = GrpcRoutePlanner(_LocalPlanner())
    station = C.Station(
        id="ST-A", code="HT-001", name="站点A", address="测试路1号",
        lat=23.41, lng=113.73, camera="cam-1", edge_device="edge-1",
        online=True, fill_ratio=0.95,
    )
    prediction = C.FillPrediction(
        station_id="ST-A", station_name="站点A", current_fill=0.95,
        slope_per_hour=0.5, eta_minutes=0.0,
        predicted_full_at=datetime.now(), confidence=0.9,
    )
    plan = planner.plan([prediction], {"ST-A": station})
    print(f"[planner] solver={planner.name} stops={len(plan.stops)} km={plan.total_distance_km}")
    assert planner.failures == 0, "规划 RPC 失败，检查服务日志"

    print("E2E PASS：三个服务均通过 gRPC 调用成功")


if __name__ == "__main__":
    main()
