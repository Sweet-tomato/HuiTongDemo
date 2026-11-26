"""编排层: 一帧画面从感知层到工单闭环的完整流水线.

 frame -> 边缘检测 -> 规则引擎 -> (开/续/关事件) -> VLM 研判 -> 分级推送 -> 处置回传 -> 复检核销

各层通过 contracts.py 的 Protocol 解耦, 这里只做编排与持久化.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from app.core import taxonomy
from app.core.config import settings
from app.core.contracts import (    Detection,
    FillSample,
    FramePacket,
    PushMessage,
    ReviewRequest,
    ReviewVerdict,
    RuleContext,
    Station,
    VerifyRequest,
)
from app.perception.bin_color import BinColorService
from app.analytics.digest import DailyDigest
from app.storage.db import Store, new_case_id
from app.reasoning.agent import AgentReviewer, AgentVlmVerifier, ChainedVerifier
from app.perception.edge import EdgeNode, SimulatedDetector
from app.perception.edge_http import EcoscoutHttpDetector
from app.perception.edge_onnx import HybridDetector, OnnxDetector
from app.perception.fill_estimate import VisionFillEstimator
from app.perception.tracker import IoUTracker
from app.analytics.forecast import EmaForecaster, build_route_planner
from app.analytics.ops import DispatchService, ReDetectVerifier
from app.reasoning.review import build_reviewer
from app.reasoning.rules import EventRuleEngine
from app.core.utils import as_dict, current_phase, mask_url_credentials, new_frame_id, now, p95, ts
from app.rpc.clients import GrpcEdgeNode, GrpcReviewer, GrpcRoutePlanner, GrpcVerifier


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
        self._lock = threading.RLock()
        self._station_bins: dict[str, list[dict[str, Any]]] = {}
        # 采集时间戳 -> 工单生成的端到端延迟 (最近 500 单), 供 /metrics 输出 p50/p95
        self._case_latencies: deque[float] = deque(maxlen=500)
        self.started_at = now()

    @staticmethod
    def _build_reviewer() -> Any:
        """REVIEWER=mock(规则)/ agent(强制用智能体, ecoscout 为旧别名)/ auto(配了真 LLM 才用)."""
        mode = settings.reviewer_mode
        if mode in ("ecoscout", "agent", "auto"):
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
    def ingest_frame(self, frame: FramePacket) -> dict[str, Any]:
        station = self.store.get_station(frame.station_id)
        if station is None:
            raise KeyError(f"未知站点 {frame.station_id}")
        frame.fill_ratio = station.fill_ratio if frame.fill_ratio is None else frame.fill_ratio
        # 帧未显式指定时段时按钟点回填 (RTSP/上传帧 phase 默认为空);
        frame.phase = frame.phase or current_phase()
        station.phase = frame.phase

        # 手机/上传帧可能 3~4K; RTSP 帧已在 ffmpeg 侧 scale, 不重复缩放
        if frame.source == "upload" and getattr(frame, "image", None) is not None:
            limited = limit_image_size(frame.image, settings.ingest_max_dim)
            if limited is not frame.image:
                frame.image = limited
                frame.height, frame.width = limited.shape[:2]

        # 不上站点锁, 同站并发帧的跟踪/统计不保序属可接受代价.
        # 全局锁只守规则引擎去抖与工单/台账写入 (µs 级),
        result = self.edge.infer(frame)
        with self._lock:
            self._enrich_detections(result.detections)
            fill_estimate = self._update_fill_from_vision(station, result, frame)
            self.store.add_frame(result)
            # 只刷新心跳与时段, 不把帧里的负荷率写回站点: 站点负荷的唯一写入方是模拟器/清运动作
            self.store.touch_station(station.id, phase=frame.phase)

            if not self.edge.state_of(station.id)["online"]:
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
            for decision in decisions:
                payload = self._apply_decision(station, decision)
                if payload:
                    cases.append(payload)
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
        `pushed`(开单并推送) 与 `suppressed`(开单后被研判抑制) 都已完成落库,
        都能代表"采集 → 工单"的真实耗时。
        RTSP 帧的 ts 取自解码线程, 上传帧取自请求体, 该指标覆盖感知层到开单的完整耗时。
        """
        if not any(case.get("action") in {"pushed", "suppressed"} for case in cases):
            return
        try:
            delta_ms = (now() - frame.ts).total_seconds() * 1000
        except (TypeError, ValueError):
            return
        if delta_ms < 0:
            return
        self._case_latencies.append(delta_ms)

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
        verdict = self.reviewer.review(request)
        # 兜底钳制: LLM/外部研判可能返回非法等级 (下游 taxonomy.LEVELS[level] 会 KeyError)
        # 或非法 decision(会静默落入 confirm 分支). 两个真实 Reviewer 已各自白名单化,
        if verdict.level not in taxonomy.LEVELS:
            verdict.level = spec.level
        if verdict.decision not in ("confirm", "suppress", "merge"):
            verdict.decision = "confirm"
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
            target = self.store.get_case(verdict.merged_into)
            if target and target["status"] in taxonomy.OPEN_CASE_STATUSES:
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
            "action": "pushed",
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
    def ack_case(self, case_id: str, operator: str | None = None) -> dict[str, Any]:
        case = self._require_case(case_id)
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
    ) -> dict[str, Any]:
        case = self._require_case(case_id)
        if case["status"] in ("verified", "closed", "suppressed"):
            raise ValueError(f"工单 {case_id} 已结束，无法再次处置")
        station = self.store.get_station(case["station_id"])
        if station is None:
            raise KeyError("站点不存在")

        event_type = case["event_type"]
        resolved = event_type in ("overflow", "litter")
        after_fill = station.fill_ratio if simulate_unresolved else (0.18 if resolved else station.fill_ratio)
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

        if not simulate_unresolved and resolved:
            self.store.update_station(station.id, fill_ratio=after_fill)
            self.store.add_fill_sample(station.id, after_fill)

        if outcome.passed:
            self.engine.resolve(station.id, event_type)
        self.store.update_case(
            case_id,
            status="verified" if outcome.passed else "rejected",
            resolved_at=ts(now()),
            verified_at=ts(now()) if outcome.passed else None,
            # 走对象存储直传时只落 URL, 不把 base64 大图写进工单表
            photo_after=photo_url or photo_b64,
            verify=json.dumps(
                {
                    "passed": outcome.passed,
                    "score": outcome.score,
                    "reason": outcome.reason,
                    "checker": outcome.checker,
                },
                ensure_ascii=False,
            ),
            closed_reason=outcome.reason if outcome.passed else None,
        )
        self.store.add_timeline(
            case_id,
            "verify",
            f"{operator or case['assignee']} 回传处置照片（{'含备注：' + note if note else '无备注'}）；"
            f"自动核销{ '通过' if outcome.passed else '未通过' }：{outcome.reason}",
            {"passed": outcome.passed, "score": outcome.score, "checker": outcome.checker},
        )
        if not outcome.passed:
            # 回退整改: 重新计时并再次推送本角色
            self.store.update_case(
                case_id,
                escalation_due_at=ts(now() + timedelta(seconds=settings.escalation_seconds)),
                hit_frames=int(case["hit_frames"]),
            )
            refreshed = self.store.get_case(case_id)
            if refreshed:
                self._repush(refreshed, refreshed["level"], "复检未通过，回退整改并再次提醒")
        return {
            "case_id": case_id,
            "passed": outcome.passed,
            "score": outcome.score,
            "reason": outcome.reason,
            "case": self.store.get_case(case_id),
        }

    # ------------------------------------------------------------------ #
    # 升级
    # ------------------------------------------------------------------ #
    def sweep_escalations(self) -> list[dict[str, Any]]:
        escalated: list[dict[str, Any]] = []
        for case in self.store.pending_escalation():
            current = case["level"]
            target = taxonomy.next_level(current)
            role_chain = taxonomy.roles_for(target, case["event_type"])
            self.store.update_case(
                case["id"],
                level=target,
                status="escalated",
                escalated=int(case["escalated"]) + 1,
                role=role_chain[0],
                assignee=self._assignee(case["station_id"], role_chain[0]),
                escalation_due_at=ts(now() + timedelta(seconds=settings.escalation_seconds)),
            )
            self.store.add_timeline(
                case["id"],
                "escalate",
                f"超时未处置（>{int(settings.escalation_seconds)}s），等级 {current} -> {target}，"
                f"转派 {'/'.join(taxonomy.ROLES[r]['name'] for r in role_chain)}",
            )
            refreshed = self.store.get_case(case["id"])
            if refreshed:
                self._repush(refreshed, target, f"超时未处置，自动升级至 {target}")
                escalated.append(refreshed)
        return escalated

    def manual_escalate(self, case_id: str, reason: str = "人工升级") -> dict[str, Any]:
        case = self._require_case(case_id)
        # 与 ack/handle 同样的终态保护: 已结束的工单不能再升级, 再推送
        if case["status"] in ("verified", "closed", "suppressed"):
            raise ValueError(f"工单 {case_id} 已结束（{case['status']}），无法升级")
        # 等级字段本应只由钳制后的路径写入; 万一库里有脏数据先拦下,
        if case["level"] not in taxonomy.LEVELS:
            raise ValueError(f"工单 {case_id} 等级数据异常（{case['level']}），无法升级")
        # 与自动升级扫描 (pending_escalation 的 escalated<2) 保持同一上限
        if int(case["escalated"]) >= 2 or case["level"] == "P0":
            raise ValueError(f"工单 {case_id} 已到最高等级 {case['level']}，无法继续升级")
        target = taxonomy.next_level(case["level"])
        self.store.update_case(
            case_id,
            level=target,
            status="escalated",
            escalated=int(case["escalated"]) + 1,
            escalation_due_at=ts(now() + timedelta(seconds=settings.escalation_seconds)),
        )
        self.store.add_timeline(case_id, "escalate", f"{reason}：{case['level']} -> {target}")
        refreshed = self.store.get_case(case_id) or case
        self._repush(refreshed, target, reason)
        return refreshed

    def _repush(self, case: dict[str, Any], level: str, reason: str) -> None:
        verdict = ReviewVerdict(
            decision="confirm",
            level=level,
            false_positive_risk=float((case.get("verdict") or {}).get("false_positive_risk", 0.2)),
            suggestion=case.get("suggestion") or taxonomy.spec(case["event_type"]).suggestion,
            workorder_title=f"【升级】{case['title']}",
            workorder_body=(case.get("workorder_body") or "") + f"\n升级原因：{reason}",
            reason=reason,
            model="escalator",
        )
        roles = taxonomy.roles_for(level, case["event_type"])
        spec = taxonomy.spec(case["event_type"])
        channels = self.dispatcher.channels_for(level, case["event_type"])
        for role in roles:
            recipient = self._assignee(case["station_id"], role)
            message = PushMessage(
                case_id=case["id"],
                station_name=case["station_name"],
                event_type=case["event_type"],
                event_name=spec.name,
                level=level,
                role=role,
                recipient=recipient,
                title=verdict.workorder_title,
                body=verdict.workorder_body,
                urgent=level == "P0",
            )
            for channel_name in channels:
                receipt = self.dispatcher.channels[channel_name].send(message)
                self.store.add_push(
                    case_id=case["id"],
                    channel=receipt.channel,
                    role=role,
                    recipient=recipient,
                    title=message.title,
                    body=message.body,
                    status="sent" if receipt.ok else "failed",
                    detail=f"升级推送：{receipt.detail}",
                    latency_ms=receipt.latency_ms,
                )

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
        self.edge.set_online(station_id, online)
        self.store.update_station(station_id, online=1 if online else 0)
        return {
            "station_id": station_id,
            "online": online,
            "backlog": self.edge.status([station_id])[station_id]["backlog"],
        }

    def flush_station(self, station_id: str) -> dict[str, Any]:
        backlog = self.edge.flush(station_id)
        processed = 0
        for result in backlog:
            station = self.store.get_station(result.station_id)
            if station is None:
                continue
            ctx = RuleContext(
                station_id=station.id, station_name=station.name, ts=result.ts,
                phase=station.phase, lat=station.lat, lng=station.lng,
            )
            decisions = self.engine.feed(ctx, result.detections)
            for decision in decisions:
                self._apply_decision(station, decision)
            processed += 1
        return {"station_id": station_id, "replayed_frames": processed}

    # ------------------------------------------------------------------ #
    # 调度层
    # ------------------------------------------------------------------ #
    def predictions(self, station_ids: list[str] | None = None) -> list[dict[str, Any]]:
        stations = {s.id: s for s in self.store.list_stations()}
        out = []
        for station in stations.values():
            if station.disabled or (station_ids is not None and station.id not in station_ids):
                continue
            samples = [FillSample(ts=t, fill_ratio=v) for t, v in self.store.fill_samples(station.id)]
            prediction = self.forecaster.predict(station, samples)
            out.append(
                {
                    "station_id": prediction.station_id,
                    "station_name": prediction.station_name,
                    "current_fill": prediction.current_fill,
                    "slope_per_hour": prediction.slope_per_hour,
                    "eta_minutes": prediction.eta_minutes,
                    "predicted_full_at": ts(prediction.predicted_full_at) if prediction.predicted_full_at else None,
                    "confidence": prediction.confidence,
                    "method": prediction.method,
                    "lat": station.lat,
                    "lng": station.lng,
                }
            )
        out.sort(key=lambda p: (p["eta_minutes"] if p["eta_minutes"] is not None else 10_000, -p["current_fill"]))
        return out

    def build_plan(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        stations = {
            s.id: s for s in self.store.list_stations()
            if station_ids is None or s.id in station_ids
        }
        preds = []
        for station in stations.values():
            if station.disabled:
                continue
            samples = [FillSample(ts=t, fill_ratio=v) for t, v in self.store.fill_samples(station.id)]
            preds.append(self.forecaster.predict(station, samples))
        plan = self.planner.plan(preds, stations)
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
    def stations_payload(self, station_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """站点卡片载荷: /stations 与 /overview 共用.

 刻意只查三类数据: 站点表 + 边缘状态 (内存)+ 预测/未闭环工单 (各一次聚合查询),
 不跑 stats()/list_pushes()/recent_frames() -- /stations 不需要总览级别的统计,
 避免为一个站点清单接口付出整页总览的代价.
 station_ids 收窄后, 预测/工单聚合也只在可见站点上计算.
 """
        stations = self.store.list_stations()
        if station_ids is not None:
            scope = set(station_ids)
            stations = [s for s in stations if s.id in scope]
        edge_status = self.edge.status([s.id for s in stations])
        predictions = {p["station_id"]: p for p in self.predictions(station_ids=station_ids)}
        # 一次查询拿回每站最新未闭环工单与总数 (窗口函数按站分区取 top-1,
        open_map = self.store.open_case_top_per_station()
        payload = []
        for station in stations:
            prediction = predictions.get(station.id, {})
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
                    "eta_minutes": prediction.get("eta_minutes"),
                    "confidence": prediction.get("confidence"),
                    "disabled": station.disabled,
                    "open_cases": open_count,
                    "top_case": top_case,
                    "edge": edge_status.get(station.id, {}),
                }
            )
        return payload

    def overview(self, station_ids: list[str] | None = None) -> dict[str, Any]:
        """总览载荷; station_ids 收窄后所有聚合与列表都只在可见站点内计算 (行级隔离)."""
        stats = self.store.stats(station_ids=station_ids)
        cases = self.store.list_cases(limit=40, station_ids=station_ids)
        scope = set(station_ids) if station_ids is not None else None
        return {
            "server_time": ts(now()),
            "started_at": ts(self.started_at),
            "stations": self.stations_payload(station_ids=station_ids),
            "stats": stats,
            "cases": cases[:12],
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
        stations = [
            s for s in self.store.list_stations()
            if station_ids is None or s.id in station_ids
        ]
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
        case_latencies = sorted(self._case_latencies)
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
    def reset_runtime(self) -> None:
        """清空内存态: 事件状态机, 边缘运行时, 站点桶体缓存. 演示重置时统一调用."""
        self.engine.reset()
        self.edge.reset()
        self._station_bins.clear()

    def _require_case(self, case_id: str) -> dict[str, Any]:
        case = self.store.get_case(case_id)
        if case is None:
            raise KeyError(f"工单 {case_id} 不存在")
        return case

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

    @staticmethod
    def _det_payload(detection: Any) -> dict[str, Any]:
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
