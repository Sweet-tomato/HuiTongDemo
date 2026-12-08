"""编排层: 一帧画面从感知层到工单闭环的完整流水线.

 frame -> 边缘检测 -> 规则引擎 -> (开/续/关事件) -> VLM 研判 -> 分级推送 -> 处置回传 -> 复检核销

各层通过 contracts.py 的 Protocol 解耦, 这里只做编排与持久化.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from typing import Any

from app.analytics.digest import DailyDigest
from app.analytics.forecast import EmaForecaster, build_route_planner
from app.analytics.ops import DispatchService, ReDetectVerifier
from app.core import taxonomy
from app.core.config import settings
from app.core.contracts import (
    Detection,
    FillPrediction,
    FillSample,
    FramePacket,
    ReviewRequest,
    ReviewVerdict,
    RuleContext,
    Station,
    VerifyRequest,
)
from app.core.utils import (
    as_dict,
    current_phase,
    mask_url_credentials,
    new_frame_id,
    now,
    p95,
    ts,
)
from app.perception.bin_color import BinColorService
from app.perception.edge import EdgeNode, SimulatedDetector
from app.perception.edge_http import EcoscoutHttpDetector
from app.perception.edge_onnx import HybridDetector, OnnxDetector
from app.perception.fill_estimate import VisionFillEstimator
from app.perception.tracker import IoUTracker
from app.reasoning.agent import AgentReviewer, AgentVlmVerifier, ChainedVerifier
from app.reasoning.review import build_reviewer
from app.reasoning.rules import EventRuleEngine
from app.rpc.clients import GrpcEdgeNode, GrpcReviewer, GrpcRoutePlanner, GrpcVerifier
from app.storage.db import Store, new_case_id

logger = logging.getLogger(__name__)


def limit_image_size(image: Any, max_dim: int) -> Any:
    """把上传帧的最长边压到 max_dim 内.

    手机相机常见 3~4K, 先缩到 1280 再做 letterbox/颜色分类, 可显著减少内存带宽
    与预处理耗时; RTSP 帧已在 ffmpeg 侧 scale, 不重复处理.
    """
    if image is None or max_dim <= 0:
        return image
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_dim:
        return image
    import cv2

    scale = max_dim / longest
    target = (max(1, int(width * scale)), max(1, int(height * scale)))
    return cv2.resize(image, target, interpolation=cv2.INTER_AREA)


def detection_payload(detection: Any) -> dict[str, Any]:
    """检测结果的对外 JSON 形状.

    控制台的工单链路与手机端实时预览共用同一份字段定义, 避免两处各写一套
    导致 class_name/桶体属性在其中一处缺失.
    """
    return {
        "class_key": detection.class_key,
        "class_name": (
            "垃圾桶"
            if detection.class_key == "bin"
            else taxonomy.EVENT_SPECS.get(detection.class_key, taxonomy.spec("litter")).name
        ),
        "confidence": detection.confidence,
        "bbox": list(detection.bbox),
        "model": detection.model,
        "latency_ms": detection.latency_ms,
        "bin_color": getattr(detection, "bin_color", None),
        "bin_type": getattr(detection, "bin_type", None),
        "bin_type_name": getattr(detection, "bin_type_name", None),
        "track_id": getattr(detection, "track_id", None),
        "related_bin_type": getattr(detection, "related_bin_type", None),
        "related_bin_type_name": getattr(detection, "related_bin_type_name", None),
    }


class Pipeline:
    def __init__(self, store: Store) -> None:
        self.store = store
        twin = SimulatedDetector()
        mode = settings.detector_mode if settings.detector_mode in {"twin", "local", "http"} else "local"
        bin_color = BinColorService() if settings.bin_color_enabled else None
        onnx = OnnxDetector(bin_color=bin_color) if mode == "local" and settings.model_enabled else None
        http_detector = EcoscoutHttpDetector() if mode == "http" else None
        self.detector = HybridDetector(twin, onnx, http=http_detector, mode=mode)
        self.tracker = IoUTracker()
        # 三个可选 gRPC 服务：未配地址时 client 直接透传 local，行为与改造前完全一致
        self.edge = GrpcEdgeNode(EdgeNode(self.detector, tracker=self.tracker))
        self.engine = EventRuleEngine()
        self.fill_estimator = VisionFillEstimator()
        self.reviewer = GrpcReviewer(self._build_reviewer())
        self.dispatcher = DispatchService(store)
        self.vlm_verifier = GrpcVerifier(AgentVlmVerifier()) if settings.vlm_verify else None
        self.digest = DailyDigest()
        self.verifier = (
            ChainedVerifier(self.detector, self.vlm_verifier)
            if self.vlm_verifier is not None
            else ReDetectVerifier(self.detector)
        )
        self.forecaster = EmaForecaster()
        self.planner = GrpcRoutePlanner(build_route_planner())
        self._locks_guard = threading.Lock()
        self._station_locks: dict[str, threading.RLock] = {}
        # 研判闸门: VLM/外部推送是秒级网络调用, 不能占站点锁 (会连带阻塞该站的
        # 接单/处置回传/核销); 它只保证 reset_runtime 能等到"研判已回写"再重置演示,
        # 因此必须与站点锁一样按站粒度, 否则别站的慢研判会串行化本站研判.
        # 加锁顺序恒为 研判闸门 -> 站点锁, 避免与 reset_runtime 交叉死锁.
        self._review_locks: dict[str, threading.RLock] = {}
        self._station_bins: dict[str, list[dict[str, Any]]] = {}
        # 采集时间戳 -> 工单生成的端到端延迟 (最近 500 单), 供 /metrics 输出 p50/p95
        self._case_latencies: deque[tuple[str, float]] = deque(maxlen=500)
        # 后台研判线程池与在飞任务表: ingest 立案即返回, 慢 LLM/Apprise 不再占用送帧线程
        self._review_pool = ThreadPoolExecutor(max_workers=settings.review_workers, thread_name_prefix="review")
        self._pending_reviews: set[Any] = set()
        self._futures_guard = threading.Lock()
        # 最近研判结果 (case_id -> 结局): 异步后响应只剩 pending_review 占位,
        # 测试/排查用它还原最终动作; 有界, 超出丢弃最旧
        self._review_outcomes: dict[str, dict[str, Any]] = {}
        self.started_at = now()

    @staticmethod
    def _build_reviewer() -> Any:
        """REVIEWER=mock(规则)/ agent(强制用智能体, ecoscout 为旧别名)/ auto(配了真 LLM 才用)."""
        mode = settings.reviewer_mode
        has_llm = bool(settings.llm_api_key and settings.llm_model and (settings.llm_base_url or settings.agent_provider == "openai"))
        if mode in ("ecoscout", "agent") or (mode == "auto" and has_llm):
            reviewer = AgentReviewer()
            if reviewer.available and (mode in ("ecoscout", "agent") or reviewer.provider_name != "stub"):
                return reviewer
        return build_reviewer()

    # ------------------------------------------------------------------ #
    # 检测后处理 (置信度过滤 / 桶关联 / 帧内去重)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _enrich_detections(detections: list[Detection]) -> None:
        if not detections:
            return
        keys = {d.class_key for d in detections}
        if "fire" in keys:
            detections[:] = [
                d for d in detections if d.class_key not in ("litter", "mixed_waste", "dumping")
            ]
        # 2) 桶体关联: 满溢/落地垃圾挂上最近的桶体类型 (像素无关, 用归一化框中心距离)
        bins = [d for d in detections if d.class_key == "bin" and d.bin_type]
        if not bins:
            return
        for det in detections:
            if det.class_key not in ("overflow", "litter") or det.related_bin_type:
                continue
            cx = (det.bbox[0] + det.bbox[2]) / 2
            cy = (det.bbox[1] + det.bbox[3]) / 2
            nearest = min(
                bins,
                key=lambda b: abs((b.bbox[0] + b.bbox[2]) / 2 - cx) + abs((b.bbox[1] + b.bbox[3]) / 2 - cy),
            )
            det.related_bin_type = nearest.bin_type
            det.related_bin_type_name = nearest.bin_type_name

    # ------------------------------------------------------------------ #
    # 感知 -> 边缘 -> 智能 -> 应用
    # ------------------------------------------------------------------ #
    def _station_lock(self, station_id: str) -> threading.RLock:
        with self._locks_guard:
            if station_id not in self._station_locks:
                self._station_locks[station_id] = threading.RLock()
            return self._station_locks[station_id]

    def _review_lock(self, station_id: str) -> threading.RLock:
        with self._locks_guard:
            if station_id not in self._review_locks:
                self._review_locks[station_id] = threading.RLock()
            return self._review_locks[station_id]

    def ingest_frame(self, frame: FramePacket) -> dict[str, Any]:
        # 手机/上传帧可能 3~4K; RTSP 帧已在 ffmpeg 侧 scale, 不重复缩放
        if frame.source == "upload" and getattr(frame, "image", None) is not None:
            limited = limit_image_size(frame.image, settings.ingest_max_dim)
            if limited is not frame.image:
                frame.image = limited
                frame.height, frame.width = limited.shape[:2]

        # 同站送帧、补传与核销串行；慢研判或外部推送不占其他站的锁。
        with self._station_lock(frame.station_id):
            station = self.store.get_station(frame.station_id)
            if station is None:
                raise KeyError(f"未知站点 {frame.station_id}")
            frame.fill_ratio = station.fill_ratio if frame.fill_ratio is None else frame.fill_ratio
            frame.phase = frame.phase or current_phase()
            station.phase = frame.phase
            result = self.edge.infer(frame)
            self._enrich_detections(result.detections)
            fill_estimate = self._update_fill_from_vision(station, result, frame)
            self.store.add_frame(result)
            # 只刷新心跳与时段, 不把帧里的负荷率写回站点: 站点负荷的唯一写入方是模拟器/清运动作
            self.store.touch_station(station.id, phase=frame.phase)

            if result.cached:
                return {
                    "station_id": station.id,
                    "frame_id": result.frame_id,
                    "cached": True,
                    "note": "边缘节点离线，本帧已本地缓存，联网后补传",
                    "detections": [self._det_payload(d) for d in result.detections],
                    "decisions": [],
                    "cases": [],
                }

            ctx = RuleContext(
                station_id=station.id,
                station_name=station.name,
                ts=frame.ts,
                phase=frame.phase,
                lat=station.lat,
                lng=station.lng,
            )
            decisions = self.engine.feed(ctx, result.detections)
            bins = [self._bin_payload(d) for d in result.detections if d.class_key == "bin"]
            if bins:
                self._station_bins[station.id] = bins
            cases: list[dict[str, Any]] = []
            # 开单在锁内只完成"落库 + 备好研判请求"; VLM 研判与分级推送放到锁外.
            # 一次真实研判可达 LLM_TIMEOUT (且带 SDK 重试), 持站点锁会连带卡住该站的
            # 接单/处置回传/核销 与后续送帧, 却挡不住别站的帧 —— 锁的时间尺度必须留在 µs 级.
            pending: list[dict[str, Any]] = []
            for decision in decisions:
                payload = self._apply_decision(station, decision)
                if not payload:
                    continue
                if payload.pop("_pending_review", False):
                    pending.append(payload)
                else:
                    cases.append(payload)

        if settings.review_async:
            for item in pending:
                cases.append(self._submit_review(item, frame))
        else:
            for item in pending:
                cases.append(self._review_and_dispatch(item["case"], item["request"]))
            if cases:
                self._record_case_latency(frame, cases)

        return {
            "station_id": station.id,
            "station_name": station.name,
            "frame_id": result.frame_id,
            "cached": False,
            "infer_ms": result.infer_ms,
            "engine": frame.meta.get("engine", "twin"),
            "bins": bins,
            "fill_estimate": as_dict(fill_estimate) if fill_estimate else None,
            "station_fill_ratio": round(station.fill_ratio, 3),
            "detections": [self._det_payload(d) for d in result.detections],
            "decisions": [as_dict(d) for d in decisions],
            "cases": cases,
        }

    def _record_case_latency(self, frame: FramePacket, cases: list[dict[str, Any]]) -> None:
        """记录"帧采集 → 工单生成"的端到端延迟, 只统计真正新建工单的帧。

        续报(sustain)、聚合(aggregate)与关闭(close)都复用既有工单, 计入会拉低均值、
        掩盖首次开单的真实时延, 因此只统计本轮真正新建工单的帧:
        `pushed`、`reviewed`(派单失败) 与 `suppressed`(开单后被研判抑制) 都已完成落库,
        都能代表"采集 → 工单"的真实耗时。
        RTSP 帧的 ts 取自解码线程, 上传帧取自请求体, 该指标覆盖感知层到开单的完整耗时。
        """
        if not any(case.get("action") in {"pushed", "reviewed", "suppressed"} for case in cases):
            return
        try:
            delta_ms = (now() - frame.ts).total_seconds() * 1000
        except (TypeError, ValueError):
            return
        if delta_ms < 0:
            return
        self._case_latencies.append((frame.station_id, delta_ms))

    def _apply_decision(self, station: Station, decision: Any) -> dict[str, Any] | None:
        if decision.action == "open" and decision.event_type:
            return self._open_case(station, decision)
        if decision.action == "sustain" and decision.event_type:
            existing = self.store.open_case_for(station.id, decision.event_type)
            if existing:
                self.store.update_case(
                    existing["id"],
                    hit_frames=decision.hits,
                    avg_confidence=decision.avg_confidence,
                )
                return {"case_id": existing["id"], "action": "sustain", "hit_frames": decision.hits}
            return None
        if decision.action == "close" and decision.event_type:
            existing = self.store.open_case_for(station.id, decision.event_type)
            if existing:
                self.store.add_timeline(
                    existing["id"], "event_close", f"边缘复检未再检出目标：{decision.reason}"
                )
                return {"case_id": existing["id"], "action": "close"}
        return None

    def _open_case(self, station: Station, decision: Any) -> dict[str, Any]:
        event_type = decision.event_type
        spec = taxonomy.spec(event_type)
        existing = self.store.open_case_for(station.id, event_type)
        recent = self.store.recent_same_type(
            station.id, event_type, settings.aggregate_window_seconds
        )

        if existing:
            with self.store.transaction():
                self.store.update_case(
                    existing["id"],
                    duplicate_count=int(existing["duplicate_count"]) + 1,
                )
                self.store.add_timeline(
                    existing["id"],
                    "aggregate",
                    f"窗口内第 {int(existing['duplicate_count']) + 2} 次{spec.name}告警已合并，"
                    f"不重复推送（聚合窗口 {int(settings.aggregate_window_seconds)}s）",
                )
            return {"case_id": existing["id"], "action": "aggregate", "duplicate_count": int(existing["duplicate_count"]) + 1}

        with self.store.transaction():
            case = self.store.create_case(
                id=new_case_id(),
                station_id=station.id,
                station_name=station.name,
                event_type=event_type,
                level=spec.level,
                status="new",
                title=f"{station.name}·{spec.name}",
                hit_frames=decision.hits,
                avg_confidence=decision.avg_confidence,
                duplicate_count=0,
            )
            self.store.add_timeline(
                case["id"],
                "edge",
                f"边缘层触发事件：{decision.reason}",
                {"hits": decision.hits, "avg_confidence": decision.avg_confidence},
            )

        request = ReviewRequest(
            case_id=case["id"],
            station_id=station.id,
            station_name=station.name,
            event_type=event_type,
            level_hint=spec.level,
            started_at=datetime.fromisoformat(case["created_at"]),
            duration_seconds=decision.duration_seconds,
            hit_frames=decision.hits,
            avg_confidence=decision.avg_confidence,
            recent_same_type_cases=recent,
            phase=station.phase,
            station_fill_ratio=station.fill_ratio,
            extra={
                "bins": self._station_bins.get(station.id, []),
                "recent_alerts": self._recent_alerts(station.id, exclude_id=case["id"]),
            },
        )
        return {"_pending_review": True, "case": case, "request": request}

    def _submit_review(self, item: dict[str, Any], frame: FramePacket) -> dict[str, Any]:
        """把研判+推送交给后台线程池, ingest 立即返回 pending_review 占位结果."""
        case = item["case"]
        future = self._review_pool.submit(self._run_review_task, item, frame)
        with self._futures_guard:
            self._pending_reviews.add(future)

        def _forget(done: Any) -> None:
            with self._futures_guard:
                self._pending_reviews.discard(done)

        future.add_done_callback(_forget)
        return {
            "case_id": case["id"],
            "action": "pending_review",
            "event_type": case["event_type"],
            "level": case["level"],
        }

    def _run_review_task(self, item: dict[str, Any], frame: FramePacket) -> dict[str, Any] | None:
        """后台执行研判+落定+推送; 异常时按规则兜底确认派单 (火警不因研判故障沉默)."""
        case, request = item["case"], item["request"]
        try:
            result = self._review_and_dispatch(case, request)
        except Exception as exc:
            logger.warning("后台研判异常, 按规则兜底派单 case=%s: %s", case["id"], exc, exc_info=True)
            try:
                spec = taxonomy.spec(case["event_type"])
                verdict = ReviewVerdict(
                    decision="confirm",
                    level=request.level_hint,
                    false_positive_risk=0.5,
                    suggestion=spec.suggestion,
                    workorder_title=case["title"],
                    workorder_body=f"研判服务异常（{type(exc).__name__}），按事件规则兜底派单，请人工复核",
                    reason=f"研判异常兜底: {type(exc).__name__}",
                    model="rule-fallback",
                )
                with self._station_lock(case["station_id"]):
                    result = self._finalize_case(case, verdict)
            except Exception:
                logger.exception("兜底派单也失败 case=%s", case["id"])
                return None
        if result is not None:
            with self._futures_guard:
                self._review_outcomes[case["id"]] = result
                if len(self._review_outcomes) > 500:
                    for stale_key in list(self._review_outcomes)[: len(self._review_outcomes) - 500]:
                        del self._review_outcomes[stale_key]
            self._record_case_latency(frame, [result])
        return result

    def review_outcome(self, case_id: str) -> dict[str, Any] | None:
        with self._futures_guard:
            return self._review_outcomes.get(case_id)

    def wait_reviews(self, timeout: float = 15.0) -> bool:
        """等待所有在飞研判完成 (测试/重置用); 返回是否已全部落地."""
        deadline = time.monotonic() + timeout
        while True:
            with self._futures_guard:
                pending = [f for f in self._pending_reviews if not f.done()]
            if not pending:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            wait_futures(pending, timeout=remaining)

    def _review_and_dispatch(self, case: dict[str, Any], request: ReviewRequest) -> dict[str, Any]:
        """锁外执行: VLM 研判 -> 状态落定 -> 分级推送.

        LLM 与 Apprise 都是秒级网络调用, 不能持站点锁; "工单是否已存在" 仍由
        _open_case 在锁内判定, 因此这里只补研判结论与推送, 不做二次去重.
        研判闸门只用于让 reset_runtime 等到研判回写完成, 不与站点锁争用.
        """
        with self._review_lock(case["station_id"]):
            verdict = self.reviewer.review(request)
            with self._station_lock(case["station_id"]):
                return self._finalize_case(case, verdict)

    def _finalize_case(self, case: dict[str, Any], verdict: Any) -> dict[str, Any]:
        """研判结论写回工单并分级推送: 钳制 -> 时间线 -> 聚合/抑制 -> 派单."""
        station_id = case["station_id"]
        spec = taxonomy.spec(case["event_type"])
        # 兜底钳制: LLM/外部研判可能返回非法等级 (下游 taxonomy.LEVELS[level] 会 KeyError)
        # 或非法 decision(会静默落入 confirm 分支). 两个真实 Reviewer 已各自白名单化,
        if verdict.level not in taxonomy.LEVELS:
            verdict.level = spec.level
        if verdict.decision not in ("confirm", "suppress", "merge"):
            verdict.decision = "confirm"

        # 研判在锁外, 期间工单可能已被接单/处置. 状态已不是 new 时只补研判留痕,
        # 不再改状态也不再推送, 否则会把 verified/rejected 覆写成 pushed 并重复派单.
        current = self.store.get_case(case["id"], station_ids=[station_id])
        if current is None or current["status"] != "new":
            self.store.add_timeline(
                case["id"],
                "review",
                f"VLM 研判完成（{verdict.model}），但工单已流转至"
                f"「{taxonomy.CASE_STATUS.get(current['status'], current['status']) if current else '已删除'}」，"
                f"研判结论仅留痕不改变状态 —— {verdict.reason}",
                {"decision": verdict.decision, "level": verdict.level, "model": verdict.model},
            )
            return {
                "case_id": case["id"],
                "action": "stale",
                "level": verdict.level,
                "verdict": {
                    "decision": verdict.decision,
                    "level": verdict.level,
                    "reason": verdict.reason,
                    "model": verdict.model,
                },
            }

        with self.store.transaction():
            self.store.add_timeline(
                case["id"],
                "review",
                f"VLM 研判（{verdict.model}，{verdict.latency_ms:.0f}ms）："
                f"{'抑制误报' if verdict.decision == 'suppress' else ('语义聚合' if verdict.decision == 'merge' else '确认告警，' + str(taxonomy.LEVELS[verdict.level]['name']) + '级')}"
                f" —— {verdict.reason}",
                {
                    "decision": verdict.decision,
                    "level": verdict.level,
                    "risk": verdict.false_positive_risk,
                    "model": verdict.model,
                    "incident_category": verdict.incident_category,
                },
            )
            if verdict.summary:
                self.store.add_timeline(
                    case["id"],
                    "vlm_summary",
                    f"VLM 总结：{verdict.summary}",
                    {"category": verdict.incident_category},
                )

        if verdict.decision == "merge" and verdict.merged_into and verdict.merged_into != case["id"]:
            target = self.store.get_case(verdict.merged_into, station_ids=[station_id])
            if target and target["status"] in taxonomy.OPEN_CASE_STATUSES:
                # 并入目标单 + 关闭本单是同一逻辑动作, 必须一起提交或一起回滚
                with self.store.transaction():
                    self.store.update_case(
                        target["id"],
                        duplicate_count=int(target["duplicate_count"]) + 1,
                    )
                    self.store.add_timeline(
                        target["id"],
                        "aggregate",
                        f"VLM 语义聚合：并入 {case['id']}（{spec.name}，同站点同一起事件）",
                        {"merged_from": case["id"], "summary": verdict.summary},
                    )
                    self.store.update_case(
                        case["id"],
                        status="closed",
                        closed_reason=f"VLM 语义聚合并入 {target['id']}",
                        verdict=json.dumps(as_dict(verdict), ensure_ascii=False, default=str),
                    )
                    self.store.add_timeline(
                        case["id"], "merged", f"已并入 {target['id']}，本单不再推送"
                    )
                return {
                    "case_id": target["id"],
                    "action": "merged",
                    "merged_from": case["id"],
                    "incident_category": verdict.incident_category,
                    "summary": verdict.summary,
                }

        if verdict.decision == "suppress":
            self.store.update_case(
                case["id"],
                status="suppressed",
                level=verdict.level,
                verdict=json.dumps(
                    {
                        "decision": verdict.decision,
                        "level": verdict.level,
                        "false_positive_risk": verdict.false_positive_risk,
                        "reason": verdict.reason,
                        "model": verdict.model,
                        "latency_ms": verdict.latency_ms,
                    },
                    ensure_ascii=False,
                ),
                closed_reason="VLM 判定为误报，已抑制不推送",
            )
            return {"case_id": case["id"], "action": "suppressed", "verdict": as_dict(verdict)}

        push_summary = self.dispatcher.dispatch(case, verdict)
        return {
            "case_id": case["id"],
            "action": "pushed" if push_summary["first_success_at"] else "reviewed",
            "level": verdict.level,
            "verdict": {
                "decision": verdict.decision,
                "level": verdict.level,
                "reason": verdict.reason,
                "model": verdict.model,
            },
            "push": push_summary,
        }

    # ------------------------------------------------------------------ #
    # 应用层: 接单, 处置回传, 核销
    # ------------------------------------------------------------------ #
    @contextmanager
    def _locked_case(
        self, case_id: str, station_ids: list[str] | None, role: str | None,
    ) -> Iterator[dict[str, Any]]:
        station_id = self.store.case_station_id(case_id)
        if station_id is None or (station_ids is not None and station_id not in station_ids):
            raise KeyError("工单不存在或无权限")
        with self._station_lock(station_id):
            case = self.store.get_case(case_id, station_ids=[station_id], role=role)
            if case is None:
                raise KeyError("工单不存在或无权限")
            yield case

    def ack_case(
        self, case_id: str, operator: str | None = None, *,
        station_ids: list[str] | None = None, role: str | None = None,
    ) -> dict[str, Any]:
        with self._locked_case(case_id, station_ids, role) as case, self.store.transaction():
            if case["status"] in ("verified", "closed", "suppressed"):
                raise ValueError(f"工单 {case_id} 已结束，无法接单")
            self.store.update_case(case_id, status="acked", ack_at=ts(now()))
            self.store.add_timeline(case_id, "ack", f"{operator or case['assignee']} 已接单，赶赴现场")
            return self.store.get_case(case_id) or case

    def handle_case(
        self,
        case_id: str,
        photo_b64: str | None,
        note: str = "",
        operator: str | None = None,
        simulate_unresolved: bool = False,
        photo_url: str | None = None,
        *, station_ids: list[str] | None = None, role: str | None = None,
    ) -> dict[str, Any]:
        with self._locked_case(case_id, station_ids, role) as case:
            return self._verify_disposition(case, photo_b64, note, operator, simulate_unresolved, photo_url)

    def _verify_disposition(
        self, case: dict[str, Any], photo_b64: str | None, note: str, operator: str | None,
        simulate_unresolved: bool, photo_url: str | None,
    ) -> dict[str, Any]:
        case_id = case["id"]
        if case["status"] in ("verified", "closed", "suppressed"):
            raise ValueError(f"工单 {case_id} 已结束，无法再次处置")
        station = self.store.get_station(case["station_id"])
        if station is None:
            raise KeyError("站点不存在")

        event_type = case["event_type"]
        cleanup = event_type in ("overflow", "litter") and not simulate_unresolved
        after_fill = 0.18 if cleanup else station.fill_ratio
        forced: tuple[str, ...] = (event_type,) if simulate_unresolved else ()

        after_frame = FramePacket(
            station_id=station.id,
            ts=now(),
            frame_id=new_frame_id(),
            fill_ratio=after_fill,
            # 复检照片是"当下"拍的, 用钟点算时段; station.phase 在非模拟链路下可能是陈旧种子值
            phase=current_phase(),
            source="upload",
            image_b64=photo_b64,
            forced_events=forced,
            meta={"forced_conf": 0.8, "verify": True},
        )
        outcome = self.verifier.verify(
            VerifyRequest(
                case_id=case_id,
                station_id=station.id,
                event_type=event_type,
                after_frame=after_frame,
                photo_b64=photo_b64,
                note=note,
                station_name=station.name,
            )
        )

        completed = now()
        result = {
            "passed": outcome.passed,
            "score": outcome.score,
            "checker": outcome.checker,
            "degraded": outcome.degraded,
        }
        with self.store.transaction():
            if outcome.passed and cleanup:
                self.store.update_station(station.id, fill_ratio=after_fill)
                self.store.add_fill_sample(station.id, after_fill, at=completed, source="cleanup")
            self.store.update_case(
                case_id,
                status="verified" if outcome.passed else "rejected",
                resolved_at=ts(completed),
                verified_at=ts(completed) if outcome.passed else None,
                escalation_due_at=None if outcome.passed else ts(completed + timedelta(seconds=settings.escalation_seconds)),
                photo_after=photo_url or photo_b64,
                verify=json.dumps({**result, "reason": outcome.reason}, ensure_ascii=False),
                closed_reason=outcome.reason if outcome.passed else None,
            )
            self.store.add_timeline(
                case_id, "verify",
                f"{operator or case['assignee']} 回传处置照片（{'含备注：' + note if note else '无备注'}）；"
                f"自动核销{'通过' if outcome.passed else '未通过'}：{outcome.reason}", result,
            )
        if outcome.passed:
            self.engine.resolve(station.id, event_type)
        else:
            self._repush(case, case["level"], "复检未通过，回退整改并再次提醒")
        return {
            "case_id": case_id,
            "passed": outcome.passed,
            "score": outcome.score,
            "reason": outcome.reason,
            "degraded": outcome.degraded,
            "case": self.store.get_case(case_id),
        }

    # ------------------------------------------------------------------ #
    # 升级
    # ------------------------------------------------------------------ #
    def sweep_escalations(self) -> list[dict[str, Any]]:
        escalated: list[dict[str, Any]] = []
        for candidate in self.store.pending_escalation():
            with self._station_lock(candidate["station_id"]):
                # 等待核销或另一轮扫描期间，此单可能已结束或重新计时。
                due = self.store.pending_escalation(candidate["id"])
                if due:
                    reason = f"超时未处置（>{int(settings.escalation_seconds)}s）"
                    escalated.append(self._escalate(due[0], reason))
        return escalated

    def manual_escalate(
        self, case_id: str, reason: str = "人工升级", *,
        station_ids: list[str] | None = None, role: str | None = None,
    ) -> dict[str, Any]:
        with self._locked_case(case_id, station_ids, role) as case:
            if case["status"] in ("verified", "closed", "suppressed"):
                raise ValueError(f"工单 {case_id} 已结束（{case['status']}），无法升级")
            if case["level"] not in taxonomy.LEVELS:
                raise ValueError(f"工单 {case_id} 等级数据异常（{case['level']}），无法升级")
            if int(case["escalated"]) >= 2 or case["level"] == "P0":
                raise ValueError(f"工单 {case_id} 已到最高等级 {case['level']}，无法继续升级")
            return self._escalate(case, reason)

    def _escalate(self, case: dict[str, Any], reason: str) -> dict[str, Any]:
        case_id = case["id"]
        target = taxonomy.next_level(case["level"])
        roles = taxonomy.roles_for(target, case["event_type"])
        with self.store.transaction():
            self.store.update_case(
                case_id, level=target, status="escalated", escalated=int(case["escalated"]) + 1,
                role=roles[0], assignee=self._assignee(case["station_id"], roles[0]),
                escalation_due_at=ts(now() + timedelta(seconds=settings.escalation_seconds)),
            )
            self.store.add_timeline(
                case_id, "escalate", f"{reason}：{case['level']} -> {target}，"
                f"转派 {'/'.join(taxonomy.ROLES[r]['name'] for r in roles)}",
            )
        self._repush(case, target, reason)
        return self.store.get_case(case_id) or case

    def _repush(self, case: dict[str, Any], level: str, reason: str) -> None:
        summary = self.dispatcher.notify(
            case, level, f"【提醒】{case['title']}",
            (case.get("workorder_body") or "") + f"\n提醒原因：{reason}", now(),
        )
        self.store.add_timeline(case["id"], "repush", reason, summary)

    def _assignee(self, station_id: str, role: str) -> str:
        station = self.store.get_station(station_id)
        if station is None:
            return role
        return {
            "cleaner": station.cleaner,
            "grid": station.grid_member,
            "property": station.property_owner,
        }.get(role, role)

    # ------------------------------------------------------------------ #
    # 边缘补传
    # ------------------------------------------------------------------ #
    def set_edge_online(self, station_id: str, online: bool) -> dict[str, Any]:
        with self._station_lock(station_id):
            self.edge.set_online(station_id, online)
            self.store.update_station(station_id, online=1 if online else 0)
            return {
                "station_id": station_id, "online": online,
                "backlog": self.edge.status([station_id])[station_id]["backlog"],
            }

    def flush_station(self, station_id: str) -> dict[str, Any]:
        with self._station_lock(station_id):
            backlog = self.edge.flush(station_id)
            station = self.store.get_station(station_id)
            if station is None:
                return {"station_id": station_id, "replayed_frames": 0}
            for result in backlog:
                ctx = RuleContext(
                    station_id=station.id, station_name=station.name, ts=result.ts,
                    phase=station.phase, lat=station.lat, lng=station.lng,
                )
                for decision in self.engine.feed(ctx, result.detections):
                    self._apply_decision(station, decision)
            return {"station_id": station_id, "replayed_frames": len(backlog)}

    # ------------------------------------------------------------------ #
    # 调度层
    # ------------------------------------------------------------------ #
    def _predict_stations(self, stations: list[Station]) -> dict[str, FillPrediction]:
        active = [s for s in stations if not s.disabled]
        history = self.store.fill_samples_by_station([s.id for s in active])
        return {
            s.id: self.forecaster.predict(s, [FillSample(t, v) for t, v in history[s.id]])
            for s in active
        }

    def predictions(self, station_ids: list[str] | None = None) -> list[dict[str, Any]]:
        stations = self.store.list_stations(station_ids)
        predictions = self._predict_stations(stations)
        out = []
        for station in stations:
            if station.disabled:
                continue
            prediction = predictions[station.id]
            out.append(
                {
                    **as_dict(prediction),
                    "predicted_full_at": ts(prediction.predicted_full_at) if prediction.predicted_full_at else None,
                    "lat": station.lat,
                    "lng": station.lng,
                }
            )
        out.sort(key=lambda p: (p["eta_minutes"] if p["eta_minutes"] is not None else 10_000, -p["current_fill"]))
        return out

    def build_plan(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        stations = self.store.list_stations(station_ids)
        preds = self._predict_stations(stations)
        plan = self.planner.plan(list(preds.values()), {s.id: s for s in stations})
        payload = {
            "created_at": ts(plan.created_at),
            "solver": getattr(self.planner, "name", "?"),
            "stops": [
                as_dict(stop)
                | {"predicted_full_at": ts(stop.predicted_full_at) if stop.predicted_full_at else None}
                for stop in plan.stops
            ],
            "total_distance_km": plan.total_distance_km,
            "estimated_minutes": plan.estimated_minutes,
            "baseline_minutes": plan.baseline_minutes,
            "saved_minutes": plan.saved_minutes,
            "note": plan.note,
        }
        self.store.add_plan(payload)
        return payload

    # ------------------------------------------------------------------ #
    # 总览与指标
    # ------------------------------------------------------------------ #
    def stations_payload(self, station_ids: list[str] | None = None, case_role: str | None = None) -> list[dict[str, Any]]:
        """站点卡片载荷: /stations 与 /overview 共用.

 刻意只查三类数据: 站点表 + 边缘状态 (内存)+ 预测/未闭环工单 (各一次聚合查询),
 不跑 stats()/list_pushes()/recent_frames() -- /stations 不需要总览级别的统计,
 避免为一个站点清单接口付出整页总览的代价.
 station_ids 收窄后, 预测/工单聚合也只在可见站点上计算.
 """
        stations = self.store.list_stations(station_ids)
        edge_status = self.edge.status([s.id for s in stations])
        predictions = self._predict_stations(stations)
        # 一次查询拿回每站最新未闭环工单与总数 (窗口函数按站分区取 top-1,
        open_map = self.store.open_case_top_per_station(station_ids, role=case_role)
        payload = []
        for station in stations:
            prediction = predictions.get(station.id)
            top_case = open_map.get(station.id)
            open_count = int(top_case.pop("open_cases")) if top_case else 0
            payload.append(
                {
                    "id": station.id,
                    "code": station.code,
                    "name": station.name,
                    "address": station.address,
                    "lat": station.lat,
                    "lng": station.lng,
                    "camera": station.camera,
                    # rtsp_url 可能内嵌 user:pass 凭据, 对外输出一律脱敏
                    "rtsp_url": mask_url_credentials(station.rtsp_url),
                    "edge_device": station.edge_device,
                    "online": station.online and edge_status.get(station.id, {}).get("online", True),
                    "fill_ratio": round(station.fill_ratio, 3),
                    "phase": station.phase,
                    "cleaner": station.cleaner,
                    "grid_member": station.grid_member,
                    "property_owner": station.property_owner,
                    "eta_minutes": prediction.eta_minutes if prediction else None,
                    "confidence": prediction.confidence if prediction else None,
                    "disabled": station.disabled,
                    "open_cases": open_count,
                    "top_case": top_case,
                    "edge": edge_status.get(station.id, {}),
                }
            )
        return payload

    def dashboard(self, station_ids: list[str]) -> dict[str, Any]:
        at = now()
        data = self.store.dashboard_data(station_ids, at.date())
        open_by_station = data.pop("open_by_station")
        stations = self.store.list_stations(station_ids)
        names = {s.id: s.name for s in stations}
        edge = self.edge.status(list(names))
        return {
            **data, "server_time": ts(at),
            "stations": [{"id": s.id, "code": s.code, "name": s.name, "lat": s.lat, "lng": s.lng,
                          "fill_ratio": s.fill_ratio, "online": s.online and edge.get(s.id, {}).get("online", True),
                          "open_cases": open_by_station.get(s.id, 0)} for s in stations],
            "active_events": [dict(event, station_name=names[event["station_id"]])
                              for event in self.engine.snapshot() if event["station_id"] in names],
        }

    def overview(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        """总览载荷; station_ids 收窄后所有聚合与列表都只在可见站点内计算 (行级隔离)."""
        stats = self.store.stats(station_ids=station_ids)
        cases = self.store.list_cases(limit=12, station_ids=station_ids)
        scope = set(station_ids) if station_ids is not None else None
        return {
            "server_time": ts(now()),
            "started_at": ts(self.started_at),
            "stations": self.stations_payload(station_ids=station_ids),
            "stats": stats,
            "cases": cases,
            "active_events": [
                e for e in self.engine.snapshot() if scope is None or e["station_id"] in scope
            ],
            "pushes": self.store.list_pushes(limit=10, station_ids=station_ids),
            "frames": self.store.recent_frames(limit=12, station_ids=station_ids),
            "reviewer": getattr(self.reviewer, "name", "?"),
            "reviewer_info": (
                self.reviewer.describe()
                if hasattr(self.reviewer, "describe")
                else {"engine": getattr(self.reviewer, "name", "?")}
            ),
            "verifier_info": (
                self.verifier.describe()
                if hasattr(self.verifier, "describe")
                else {"engine": getattr(self.verifier, "name", "?")}
            ),
            "tracker": self.tracker.describe(),
            "cooldown": self.engine.cooldown.describe(),
            "detector": (
                self.detector.describe()
                if hasattr(self.detector, "describe")
                else {"engine": getattr(self.detector, "name", "?")}
            ),
            "solver": getattr(self.planner, "name", "?"),
            "sim_enabled": settings.sim_enabled,
            "taxonomy": taxonomy_payload(),
        }

    def metrics(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        stats = self.store.stats(station_ids=station_ids)
        stations = self.store.list_stations(station_ids)
        edge_status = self.edge.status([s.id for s in stations])
        latencies = [v["infer_ms_avg"] for v in edge_status.values() if v["infer_ms_avg"]]
        fps_values = [v["fps"] for v in edge_status.values() if v["fps"]]
        # 单列查询代替整行往返 (p95 只需要 latency_ms)
        push_latencies = self.store.push_latencies(limit=500, station_ids=station_ids)
        verified = stats["cases_by_status"].get("verified", 0)
        rejected = stats["cases_by_status"].get("rejected", 0)
        reviewed = stats["cases_total"] - stats["cases_by_status"].get("new", 0)
        verify_total = verified + rejected
        detector = (
            self.detector.describe() if hasattr(self.detector, "describe") else {"engine": getattr(self.detector, "name", "?")}
        )
        visible = {s.id for s in stations}
        case_latencies = sorted(ms for sid, ms in self._case_latencies.copy() if sid in visible)
        return {
            "edge": {
                "stations": len(stations),
                "online": stats["stations_online"],
                "avg_fps": round(sum(fps_values) / len(fps_values), 1) if fps_values else 0.0,
                "avg_infer_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
                "frames_total": stats["frames_total"],
                "frames_today": self.store.frames_today(station_ids=station_ids),
                "backlog": sum(v["backlog"] for v in edge_status.values()),
                "detector": detector,
            },
            "intel": {
                "reviewer": getattr(self.reviewer, "name", "?"),
                "reviewer_info": (
                    self.reviewer.describe()
                    if hasattr(self.reviewer, "describe")
                    else {"engine": getattr(self.reviewer, "name", "?")}
                ),
                "verifier_info": (
                    self.verifier.describe()
                    if hasattr(self.verifier, "describe")
                    else {"engine": getattr(self.verifier, "name", "?")}
                ),
                "tracker": self.tracker.describe(),
                "cooldown": self.engine.cooldown.describe(),
                "reviewed": max(reviewed, 0),
                "suppressed": stats["suppressed"],
                "suppression_rate": stats["suppression_rate"],
                "cases_by_level": stats["cases_by_level"],
                "cases_by_type": stats["cases_by_type"],
            },
            "ops": {
                "push_total": stats["push_total"],
                "push_avg_ms": stats["push_avg_ms"],
                "push_p95_ms": p95(push_latencies),
                "verify_pass": verified,
                "verify_fail": rejected,
                "verify_rate": round(verified / verify_total, 3) if verify_total else None,
            },
            "latency": {
                "frame_to_case_p50_ms": round(case_latencies[len(case_latencies) // 2], 1) if case_latencies else 0.0,
                "frame_to_case_p95_ms": p95(case_latencies),
                "samples": len(case_latencies),
            },
            "sla_targets": {
                "infer_fps": settings.infer_fps_target,
                "edge_response_seconds": 3,
                "fire_push_seconds": 5.0,
                "false_positive_rate": 0.10,
                "stations_concurrent": 8,
                "hardware_budget": 1500,
            },
        }

    # ------------------------------------------------------------------ #
    def reset_runtime(self, *, reset_store: bool = False) -> None:
        """等正在处理的站点与在飞研判完成，再统一重置，避免旧研判回写到新一轮演示。"""
        # 异步模式下先排空已提交但尚未拿到研判锁的任务, 再走原有的锁等待
        self.wait_reviews(timeout=settings.llm_timeout + settings.review_workers)
        # 加锁顺序: 研判闸门 -> 站点锁, 与 _review_and_dispatch 一致.
        # 研判已移出站点锁, 因此必须显式等它落地, 否则旧研判会在重置后改写新工单.
        # 先在不持锁时快照锁对象, 避免与 _station_lock/_review_lock 里对 _locks_guard
        # 的短暂持有形成"持 A 求 B / 持 B 求 A"的交叉.
        with self._locks_guard:
            review_locks = list(self._review_locks.values())
            station_locks = list(self._station_locks.values())
        with ExitStack() as locks:
            for lock in review_locks:
                locks.enter_context(lock)
            for lock in station_locks:
                locks.enter_context(lock)
            if reset_store:
                self.store.reset()
            self.engine.reset()
            self.edge.reset()
            self._station_bins.clear()
            self._case_latencies.clear()

    def _update_fill_from_vision(self, station: Station, result: Any, frame: Any) -> Any:
        """按 FILL_SOURCE 决定是否用视觉估计更新站点负荷率 (有证据才更新)."""
        if settings.fill_source not in ("vision", "fusion"):
            return None
        if not (getattr(frame, "image_b64", None) or getattr(frame, "image", None) is not None):
            return None  # 没有真实画面 (模拟器帧) 不做视觉估计
        estimate = self.fill_estimator.estimate(result.detections)
        if estimate is None:
            return None
        if settings.fill_source == "fusion" and estimate.confidence < settings.fill_min_confidence:
            return estimate  # 仅上报, 不覆盖站点值
        alpha = settings.fill_ema_alpha
        smoothed = station.fill_ratio + (estimate.value - station.fill_ratio) * alpha
        smoothed = round(min(max(smoothed, 0.0), 1.0), 3)
        self.store.update_station(station.id, fill_ratio=smoothed)
        self.store.add_fill_sample(station.id, smoothed, source="vision")
        station.fill_ratio = smoothed
        estimate.evidence["source"] = "vision"
        return estimate

    def _recent_alerts(self, station_id: str, exclude_id: str, limit: int = 5) -> list[dict[str, Any]]:
        """给 VLM 的"近期告警"上下文: 同站点, 按时间倒序, 带年龄便于语义聚合."""
        current = now()
        alerts: list[dict[str, Any]] = []
        for case in self.store.list_cases(station_id=station_id, limit=limit + 2):
            if case["id"] == exclude_id:
                continue
            try:
                created = datetime.fromisoformat(case["created_at"])
                age = max(0.0, (current - created).total_seconds())
            except ValueError:
                age = 10_000.0
            alerts.append(
                {
                    "case_id": case["id"],
                    "event_type": case["event_type"],
                    "event_name": case["event_name"],
                    "status": case["status"],
                    "level": case["level"],
                    "age_seconds": round(age, 1),
                }
            )
            if len(alerts) >= limit:
                break
        return alerts

    # 对外载荷统一由模块级 detection_payload 定义, 这里保留静态方法别名,
    # 既有的 self._det_payload(...) 调用与测试无需改动
    _det_payload = staticmethod(detection_payload)

    @staticmethod
    def _bin_payload(detection: Any) -> dict[str, Any]:
        return {
            "bin_color": getattr(detection, "bin_color", None),
            "bin_type": getattr(detection, "bin_type", None),
            "bin_type_name": getattr(detection, "bin_type_name", None),
            "confidence": detection.confidence,
            "bbox": list(detection.bbox),
        }


def taxonomy_payload() -> dict[str, Any]:
    return {
        "events": [
            {
                "key": spec.key,
                "name": spec.name,
                "level": spec.level,
                "roles": list(spec.roles),
                "sla_seconds": spec.push_sla_seconds,
                "suggestion": spec.suggestion,
                "description": spec.description,
            }
            for spec in (taxonomy.EVENT_SPECS[k] for k in taxonomy.EVENT_ORDER)
        ],
        "levels": {
            k: {"name": v["name"], "color": v["color"], "escalate_after": v["escalate_after"]}
            for k, v in taxonomy.LEVELS.items()
        },
        "roles": taxonomy.ROLES,
        "case_status": taxonomy.CASE_STATUS,
    }
