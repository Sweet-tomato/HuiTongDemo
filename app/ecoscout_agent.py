"""复用 Ecoscout 的研判智能体: `Reviewer`(研判) 与 `DispositionVerifier`(VLM 图文核销).

做法与 `edge_onnx.py` 复用其推理代码一致:
- 读取 `Ecoscout/app/agent/llm_provider.py` 源码;
- 把顶部对 `app.config` / `app.constants` 的导入改写到本项目 `ecoscout_compat`;
- exec 成独立模块 (不污染 sys.modules 里的本项目 `app` 包).
这样直接拿到他们的 prompt, 结构化输出 (`with_structured_output`),
`_rule_review` 规则兜底与 `verify_disposal` 的 VLM 图文核验, 不用重写.
"""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path
from typing import Any

from . import taxonomy
from .config import settings
from .contracts import (
    Detection,
    ReviewRequest,
    ReviewVerdict,
    VerifyOutcome,
    VerifyRequest,
)
from .review import MockVlmReviewer

_SEVERITY_TO_LEVEL = {"critical": "P0", "warning": "P1", "info": "P2"}
_LEVEL_TO_SEVERITY = {"P0": "critical", "P1": "warning", "P2": "info"}


def _load_llm_provider() -> Any:
    """源码级导入 Ecoscout 的 llm_provider(重写两个 import 头)."""
    path = Path(settings.ecoscout_root) / "app" / "agent" / "llm_provider.py"
    if not path.exists():
        return None
    try:
        source = path.read_text(encoding="utf-8")
        source = source.replace(
            "from app.config import Settings, get_settings",
            "from app.ecoscout_compat import Settings, get_settings",
        ).replace(
            "from app.constants import (",
            "from app.ecoscout_compat import (",
        )
        module = types.ModuleType("ecoscout_llm_provider")
        module.__file__ = str(path)
        sys.modules["ecoscout_llm_provider"] = module
        exec(compile(source, str(path), "exec"), module.__dict__)  # noqa: S102 - 复用团队现有代码
        return module
    except Exception:  # noqa: BLE001 - 外部工程不可用时不阻断主链路
        return None


class EcoscoutAgentReviewer:
    """把 Ecoscout 的 JudgmentProvider.review 适配成本项目的 Reviewer."""

    name = "ecoscout-agent"

    def __init__(self, fallback: MockVlmReviewer | None = None) -> None:
        self.fallback = fallback or MockVlmReviewer()
        self.module = _load_llm_provider()
        self.provider: Any = None
        self.provider_name = "unavailable"
        self.errors: list[str] = []
        if self.module is None:
            self.errors.append(f"未找到或无法加载 {settings.ecoscout_root}/app/agent/llm_provider.py")
            return
        try:
            from .ecoscout_compat import get_settings

            self.provider = self.module.get_judgment_provider(get_settings())
            self.provider_name = getattr(self.provider, "name", type(self.provider).__name__)
        except Exception as exc:  # noqa: BLE001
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
        }

    def review(self, request: ReviewRequest) -> ReviewVerdict:
        if not self.available:
            verdict = self.fallback.review(request)
            verdict.reason = f"Ecoscout 研判不可用，回退规则研判：{verdict.reason}"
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
            reason_parts = [summary or "Ecoscout 研判智能体完成研判"]
            if role_hint:
                reason_parts.append(f"建议派单：{role_hint}（实际路由以事件分级为准）")
            if request.extra.get("bins"):
                reason_parts.append("已结合桶体颜色证据")

            # 语义聚合: 模型判定与前序告警同一起事件 -> 并入最近一条未闭环工单
            merged_into = None
            decision = "suppress" if false_positive else "confirm"
            recent_alerts = [
                a
                for a in (request.extra.get("recent_alerts") or [])
                if a.get("status") in ("new", "pushed", "acked", "escalated", "rejected")
                and (a.get("age_seconds") or 0) <= 300
            ]
            if not false_positive and bool(result.get("merge_with_previous")) and recent_alerts:
                merged_into = recent_alerts[-1]["case_id"]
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
            verdict.reason = f"Ecoscout 研判异常({type(exc).__name__})，回退规则研判：{verdict.reason}"
            return verdict


class EcoscoutVlmVerifier:
    """把 Ecoscout 的 `verify_disposal`(VLM 看照片) 适配成本项目的核销校验器.

 只在真实 provider(非 stub) 时启用; stub 的“仅校验凭证存在”没有判别力.
 """

    name = "ecoscout-vlm"

    def __init__(self) -> None:
        self.module = _load_llm_provider()
        self.provider: Any = None
        self.provider_name = "unavailable"
        self.errors: list[str] = []
        if self.module is None:
            self.errors.append("llm_provider 不可用")
            return
        try:
            from .ecoscout_compat import get_settings

            self.provider = self.module.get_judgment_provider(get_settings())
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
        }

    def verify(self, request: VerifyRequest) -> VerifyOutcome:
        if not self.available:
            return VerifyOutcome(
                passed=False,
                score=0.0,
                reason="VLM 核销未启用（未配置可用的 LLM provider），已回退复检检测",
                checker=self.name,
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
            )


class ChainedVerifier:
    """先复检检测, 再按需叠加 VLM 图文核验; 任一不通过即回退整改."""

    name = "re-detect+vlm"

    def __init__(self, detector: Any, vlm: EcoscoutVlmVerifier | None = None) -> None:
        from .ops import ReDetectVerifier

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
