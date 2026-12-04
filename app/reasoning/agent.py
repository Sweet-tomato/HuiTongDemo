"""研判智能体适配层: 把 `agent_provider` 的 dict 结果映射成本项目契约.

- `AgentReviewer`: provider.review() -> `ReviewVerdict`
 (含语义聚合 merge_with_previous -> decision=merge, 角色文案, 误报抑制)
- `AgentVlmVerifier`: provider.verify_disposal() -> `VerifyOutcome`
 (stub provider 声明 degraded, 上层自动回落复检检测)
- `ChainedVerifier`: 复检检测 + VLM 图文核验串联, 双通过才核销
"""

from __future__ import annotations

import time
from typing import Any

from app.core import taxonomy
from app.reasoning.agent_provider import get_judgment_provider
from app.core.contracts import (    Detection,
    ReviewRequest,
    ReviewVerdict,
    VerifyOutcome,
    VerifyRequest,
)
from app.reasoning.review import MockVlmReviewer
_SEVERITY_TO_LEVEL = {"critical": "P0", "warning": "P1", "info": "P2"}
_LEVEL_TO_SEVERITY = {"P0": "critical", "P1": "warning", "P2": "info"}


def _provider_state(provider: Any) -> dict[str, Any] | None:
    """provider 自述 (含熔断计数), 供 /reviewer 与 /overview 显示在线模型健康度."""
    describe = getattr(provider, "describe", None)
    return describe() if callable(describe) else None


class AgentReviewer:
    """把 provider 的 review 结果适配成本项目的 Reviewer."""

    name = "agent"

    def __init__(self, fallback: MockVlmReviewer | None = None, provider: Any = None) -> None:
        self.fallback = fallback or MockVlmReviewer()
        self.provider: Any = None
        self.provider_name = "unavailable"
        self.errors: list[str] = []
        if provider is not None:
            # gRPC 服务端复用已构造的 provider，避免重复初始化 OpenAI client
            self.provider = provider
            self.provider_name = getattr(provider, "name", type(provider).__name__)
            return
        try:
            self.provider = get_judgment_provider()
            self.provider_name = getattr(self.provider, "name", type(self.provider).__name__)
        except Exception as exc:  # noqa: BLE001 - provider 初始化失败不阻断主链路
            self.errors.append(f"{type(exc).__name__}: {exc}")

    @property
    def available(self) -> bool:
        return self.provider is not None

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "provider": self.provider_name,
            "available": self.available,
            "errors": self.errors,
            "fallback": "MockVlmReviewer",
            "provider_state": _provider_state(self.provider),
        }

    def review(self, request: ReviewRequest) -> ReviewVerdict:
        if not self.available:
            verdict = self.fallback.review(request)
            verdict.reason = f"智能体研判不可用，回退规则研判：{verdict.reason}"
            return verdict
        started = time.perf_counter()
        try:
            payload = {
                "site_id": request.station_id,
                "alerts": [
                    {
                        "en": request.event_type,
                        "class_name": taxonomy.spec(request.event_type).name,
                        "confidence": request.avg_confidence,
                        "station_name": request.station_name,
                        "duration_seconds": request.duration_seconds,
                        "hit_frames": request.hit_frames,
                        "bins": request.extra.get("bins", []),
                    }
                ],
                "recent_alerts": request.extra.get("recent_alerts", []),
            }
            result = self.provider.review(payload)
            severity = str(result.get("severity") or _LEVEL_TO_SEVERITY.get(request.level_hint, "warning"))
            level = _SEVERITY_TO_LEVEL.get(severity, request.level_hint or "P2")
            false_positive = bool(result.get("false_positive"))
            spec = taxonomy.spec(request.event_type)
            role_hint = str(result.get("assigned_role") or "")
            summary = str(result.get("summary") or "")
            suggestion = str(result.get("suggestion") or spec.suggestion)
            category = str(result.get("incident_category") or "")
            reason_parts = [summary or "智能体研判完成"]
            if role_hint:
                reason_parts.append(f"建议派单：{role_hint}（实际路由以事件分级为准）")
            if request.extra.get("bins"):
                reason_parts.append("已结合桶体颜色证据")

            # 语义聚合: 模型判定与前序告警同一起事件 -> 并入最近一条未闭环工单
            merged_into = None
            decision = "suppress" if false_positive else "confirm"
            # recent_alerts 来自 list_cases(created_at DESC), [0] 才是"最近一条",
            # 取 [-1] 会并入窗口内最旧的工单
            recent_alerts = [
                a
                for a in (request.extra.get("recent_alerts") or [])
                if a.get("status") in ("new", "pushed", "acked", "escalated", "rejected")
                and (a.get("age_seconds") or 0) <= 300
            ]
            if not false_positive and bool(result.get("merge_with_previous")) and recent_alerts:
                merged_into = recent_alerts[0]["case_id"]
                decision = "merge"
                reason_parts.append(f"与前序告警 {merged_into} 判为同一起事件，合并处置")

            notifications = {
                role: str(result.get(f"{role}_message") or "")
                for role in ("cleaner", "property", "grid")
                if str(result.get(f"{role}_message") or "").strip()
            }
            return ReviewVerdict(
                decision=decision,
                level=level,
                false_positive_risk=round(1.0 - float(result.get("confidence") or 0.5), 2)
                if false_positive
                else round(1.0 - float(result.get("confidence") or 0.8), 2),
                suggestion=suggestion,
                workorder_title=f"{request.station_name}·{spec.name}",
                workorder_body=(
                    f"站点：{request.station_name}（{request.station_id}）\n"
                    f"事件：{spec.name}（{spec.description}）\n"
                    f"归类：{category or '—'}\n"
                    f"总结：{summary or '智能体研判'}\n"
                    f"证据：连续命中 {request.hit_frames} 帧，平均置信度 {request.avg_confidence:.2f}，"
                    f"持续 {request.duration_seconds:.0f} 秒\n"
                    f"处置建议：{suggestion}\n"
                    f"核销方式：处置后拍照回传，系统复检 + VLM 图文核验"
                ),
                reason="；".join(reason_parts),
                model=f"{self.name}:{self.provider_name}",
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
                merged_into=merged_into,
                incident_category=category,
                summary=summary,
                notifications=notifications,
            )
        except Exception as exc:  # noqa: BLE001 - LLM 失败回退规则研判
            verdict = self.fallback.review(request)
            verdict.reason = f"智能体研判异常({type(exc).__name__})，回退规则研判：{verdict.reason}"
            return verdict


class AgentVlmVerifier:
    """把 provider 的 `verify_disposal`(VLM 看照片) 适配成本项目的核销校验器.

 只在真实 provider(非 stub) 时启用; stub 的“仅校验凭证存在”没有判别力.
 """

    name = "agent-vlm"

    def __init__(self, provider: Any = None) -> None:
        self.provider: Any = None
        self.provider_name = "unavailable"
        self.errors: list[str] = []
        if provider is not None:
            self.provider = provider
            self.provider_name = getattr(provider, "name", "")
            return
        try:
            self.provider = get_judgment_provider()
            self.provider_name = getattr(self.provider, "name", "")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"{type(exc).__name__}: {exc}")

    @property
    def available(self) -> bool:
        return self.provider is not None and self.provider_name not in ("stub", "unavailable")

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "provider": self.provider_name,
            "available": self.available,
            "errors": self.errors,
            "provider_state": _provider_state(self.provider),
        }

    def verify(self, request: VerifyRequest) -> VerifyOutcome:
        if not self.available:
            return VerifyOutcome(
                passed=False,
                score=0.0,
                reason="VLM 核销未启用（未配置可用的 LLM provider），已回退复检检测",
                checker=self.name,
                degraded=True,
            )
        try:
            spec = taxonomy.spec(request.event_type)
            result = self.provider.verify_disposal(
                {
                    "proof_image": request.photo_b64 or "",
                    "note": request.note or "",
                    "event_type": request.event_type,
                    "event_name": spec.name,
                    "station_name": request.station_name or request.station_id,
                    "site_id": request.station_id,
                }
            )
            if result.get("degraded"):
                return VerifyOutcome(
                    passed=False,
                    score=0.0,
                    reason=f"VLM 核验降级，转人工复核（{result.get('reason') or '模型不可用'}）",
                    checker=self.name,
                    degraded=True,
                )
            return VerifyOutcome(
                passed=bool(result.get("passed")),
                score=1.0 if result.get("passed") else 0.0,
                reason=str(result.get("reason") or "VLM 图文核验完成"),
                checker=self.name,
            )
        except Exception as exc:  # noqa: BLE001
            return VerifyOutcome(
                passed=False,
                score=0.0,
                reason=f"VLM 核验异常（{type(exc).__name__}），回退复检检测",
                checker=self.name,
                degraded=True,
            )


class ChainedVerifier:
    """先复检检测, 再按需叠加 VLM 图文核验; 任一不通过即回退整改."""

    name = "re-detect+vlm"

    def __init__(self, detector: Any, vlm: AgentVlmVerifier | None = None) -> None:
        from app.analytics.ops import ReDetectVerifier
        self.redetect = ReDetectVerifier(detector)
        self.vlm = vlm

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "re_detect": True,
            "vlm": self.vlm.describe() if self.vlm else None,
        }

    def verify(self, request: VerifyRequest) -> VerifyOutcome:
        first = self.redetect.verify(request)
        if not first.passed:
            return first
        if self.vlm is None or not self.vlm.available:
            return first
        second = self.vlm.verify(request)
        # 降级 = "没法判", 不是"判为不合格": 回落复检结论, 不推翻已通过的核销.
        # 这一支若与真实不通过混同, 一次 LLM 超时就会把该站所有回传照片判成 rejected
        # 并触发 _repush 重新派单.
        if second.degraded:
            return VerifyOutcome(
                passed=True,
                score=first.score,
                reason=f"复检通过；VLM 核验不可用（{second.reason}），按复检结论核销",
                checker=self.name,
                degraded=True,
            )
        if second.passed:
            return VerifyOutcome(
                passed=True,
                score=min(first.score, second.score),
                reason=f"复检通过；VLM 核验通过：{second.reason}",
                checker=self.name,
            )
        return VerifyOutcome(
            passed=False,
            score=second.score,
            reason=f"复检通过但 VLM 核验不通过：{second.reason}",
            checker=self.name,
            remaining=[Detection(class_key=request.event_type, confidence=0.0)],
        )
