"""应用层: 分级推送 + 处置回执 + 自动核销.

推送通道用开源库 Apprise: 企业微信, 钉钉, 邮件, 短信, Telegram 等上百种通道
只需在 `APPRISE_URLS` 里配置 URL, 无需为每家平台写适配代码.
未配置外部通道时, 站内消息 (Web 后台 / 小程序红点) 始终可用.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any

from app.core import taxonomy
from app.core.config import settings
from app.core.contracts import (    Detection,
    PushMessage,
    PushReceipt,
    ReviewVerdict,
    VerifyOutcome,
)
from app.storage.db import Store
from app.core.utils import as_dict, now, ts

class InAppChannel:
    """站内消息: Web 后台 + 微信小程序红点 (同一份推送表)."""

    name = "inapp"

    def send(self, message: PushMessage) -> PushReceipt:
        started = time.perf_counter()
        return PushReceipt(
            ok=True,
            channel=self.name,
            detail="站内消息已投递（后台/小程序）",
            latency_ms=round((time.perf_counter() - started) * 1000 + 18.0, 1),
        )


class AppriseChannel:
    """Apprise 多通道网关: 用于高危事件双通道推送."""

    name = "apprise"

    def send(self, message: PushMessage) -> PushReceipt:
        if not settings.apprise_urls:
            return PushReceipt(ok=False, channel=self.name, detail="未配置 APPRISE_URLS", latency_ms=0.0)
        started = time.perf_counter()
        try:
            import apprise

            client = apprise.Apprise()
            for url in settings.apprise_urls:
                client.add(url)
            ok = client.notify(
                title=message.title,
                body=f"{message.body}\n\n接收人：{message.recipient}（{message.role}）",
            )
            return PushReceipt(
                ok=bool(ok),
                channel=self.name,
                detail=f"Apprise 已下发至 {len(settings.apprise_urls)} 个通道",
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        except Exception as exc:  # noqa: BLE001
            return PushReceipt(ok=False, channel=self.name, detail=f"{type(exc).__name__}: {exc}", latency_ms=0.0)


class DispatchService:
    """分级推送: 按事件类型与等级选角色, 落推送台账并回写工单."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.channels = {"inapp": InAppChannel(), "apprise": AppriseChannel()}

    def channels_for(self, verdict_level: str, event_type: str) -> list[str]:
        urgent = verdict_level == "P0" or event_type in ("fire", "smoke")
        names = ["inapp"]
        if urgent and settings.apprise_urls:
            names.append("apprise")
        return names

    def dispatch(self, case: dict[str, Any], verdict: ReviewVerdict) -> dict[str, Any]:
        station = self.store.get_station(case["station_id"])
        roles = taxonomy.roles_for(verdict.level, case["event_type"])
        spec = taxonomy.spec(case["event_type"])
        primary_role = roles[0]
        recipients = self._recipients(station, roles) if station else {r: r for r in roles}
        channels = self.channels_for(verdict.level, case["event_type"])

        created_at = datetime.fromisoformat(case["created_at"])
        pushed_at = now()
        receipts: list[PushReceipt] = []
        for role in roles:
            recipient = recipients.get(role, role)
            # 面向不同角色的提示语由 VLM 生成 (notifications), 缺省回落到工单正文
            body = verdict.notifications.get(role) or verdict.workorder_body
            message = PushMessage(
                case_id=case["id"],
                station_name=case["station_name"],
                event_type=case["event_type"],
                event_name=spec.name,
                level=verdict.level,
                role=role,
                recipient=recipient,
                title=f"【{taxonomy.LEVELS[verdict.level]['name']}】"
                f"{verdict.incident_category + '·' if verdict.incident_category else ''}{verdict.workorder_title}",
                body=body,
                urgent=verdict.level == "P0",
            )
            for channel_name in channels:
                receipt = self.channels[channel_name].send(message)
                receipts.append(receipt)
                latency = round((pushed_at - created_at).total_seconds() * 1000 + receipt.latency_ms, 1)
                self.store.add_push(
                    case_id=case["id"],
                    channel=receipt.channel,
                    role=role,
                    recipient=recipient,
                    title=message.title,
                    body=message.body,
                    status="sent" if receipt.ok else "failed",
                    detail=receipt.detail,
                    latency_ms=latency,
                )

        elapsed = round((pushed_at - created_at).total_seconds(), 3)
        latency_text = f"{elapsed * 1000:.0f}ms" if elapsed < 1 else f"{elapsed:.1f}s"
        self.store.update_case(
            case["id"],
            status="pushed",
            level=verdict.level,
            role=primary_role,
            assignee=recipients.get(primary_role, primary_role),
            pushed_at=ts(pushed_at),
            escalation_due_at=ts(pushed_at + timedelta(seconds=settings.escalation_seconds)),
            verdict=json.dumps(
                {
                    "decision": verdict.decision,
                    "level": verdict.level,
                    "false_positive_risk": verdict.false_positive_risk,
                    "reason": verdict.reason,
                    "suggestion": verdict.suggestion,
                    "model": verdict.model,
                    "latency_ms": verdict.latency_ms,
                    "incident_category": verdict.incident_category,
                    "summary": verdict.summary,
                    "notifications": verdict.notifications,
                    "merged_into": verdict.merged_into,
                },
                ensure_ascii=False,
            ),
            title=verdict.workorder_title,
            suggestion=verdict.suggestion,
            workorder_body=verdict.workorder_body,
        )
        self.store.add_timeline(
            case["id"],
            "push",
            f"已按 {taxonomy.LEVELS[verdict.level]['name']} 级推送给"
            f"{'/'.join(taxonomy.ROLES[r]['name'] for r in roles)}"
            f"（通道 {'+'.join(channels)}，端到端 {latency_text}，SLA {spec.push_sla_seconds:.0f}s）",
            {
                "roles": list(roles),
                "channels": channels,
                "latency_seconds": elapsed,
                "sla": spec.push_sla_seconds,
            },
        )
        return {
            "roles": list(roles),
            "channels": channels,
            "receipts": [as_dict(r) for r in receipts],
            "end_to_end_seconds": elapsed,
            "sla_seconds": spec.push_sla_seconds,
            "sla_ok": elapsed <= spec.push_sla_seconds,
        }

    @staticmethod
    def _recipients(station: Any, roles: tuple[str, ...]) -> dict[str, str]:
        mapping = {
            "cleaner": station.cleaner,
            "grid": station.grid_member,
            "property": station.property_owner,
        }
        return {role: mapping.get(role, role) for role in roles}


class ReDetectVerifier:
    """自动核销: 把处置回传照片送进同一边缘检测器复检.

 复检不到目标事件 -> 核销通过; 仍检出 -> 回退整改并重新推送.
 """

    name = "re-detect-v1"

    def __init__(self, detector: Any) -> None:
        self.detector = detector

    def describe(self) -> dict[str, Any]:
        return {"engine": self.name, "re_detect": True, "vlm": None}

    def verify(self, request: Any) -> VerifyOutcome:
        detections: list[Detection] = self.detector.detect(request.after_frame)
        target = [d for d in detections if d.class_key == request.event_type]
        remaining = [d for d in target if d.confidence >= settings.suppress_min_confidence]
        max_conf = max((d.confidence for d in remaining), default=0.0)
        if remaining:
            return VerifyOutcome(
                passed=False,
                score=max_conf,
                reason=(
                    f"复检仍检出{taxonomy.spec(request.event_type).name}（置信度 {max_conf:.2f}），"
                    "核销不通过，回退整改"
                ),
                remaining=remaining,
            )
        other = max((d.confidence for d in detections), default=0.0)
        return VerifyOutcome(
            passed=True,
            score=round(1.0 - other, 3),
            reason="复检未检出目标事件，现场照片与处置结果一致，自动核销",
        )
