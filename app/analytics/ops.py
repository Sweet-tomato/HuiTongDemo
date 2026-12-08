"""应用层: 分级推送 + 处置回执 + 自动核销.

推送通道用开源库 Apprise: 企业微信, 钉钉, 邮件, 短信, Telegram 等上百种通道
只需在 `APPRISE_URLS` 里配置 URL, 无需为每家平台写适配代码.
未配置外部通道时, 站内消息 (Web 后台 / 小程序红点) 始终可用.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from app.core import taxonomy
from app.core.config import settings
from app.core.contracts import (
    Detection,
    PushMessage,
    PushReceipt,
    ReviewVerdict,
    VerifyOutcome,
)
from app.storage.db import Store
from app.core.utils import now, ts

class InAppChannel:
    """站内消息: Web 后台 + 微信小程序红点 (同一份推送表)."""

    name = "inapp"

    def send(self, message: PushMessage) -> PushReceipt:
        started = time.perf_counter()
        return PushReceipt(
            ok=True,
            channel=self.name,
            detail="站内消息已投递（后台/小程序）",
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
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

    def notify(
        self, case: dict[str, Any], level: str, title: str, body: str, origin: datetime,
        notifications: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """逐通道记回执；首次派单从立案计时，整改/升级从本轮提醒计时。"""
        station = self.store.get_station(case["station_id"])
        roles = taxonomy.roles_for(level, case["event_type"])
        spec = taxonomy.spec(case["event_type"])
        recipients = self._recipients(station, roles) if station else {r: r for r in roles}
        channels = self.channels_for(level, case["event_type"])
        messages = [
            PushMessage(
                case_id=case["id"], station_name=case["station_name"], event_type=case["event_type"],
                event_name=spec.name, level=level, role=role, recipient=recipients[role],
                title=title, body=(notifications or {}).get(role) or body, channel=channel, urgent=level == "P0",
            )
            for role in roles
            for channel in channels
        ]
        # 网络发送并行: P0 双通道 × 多角色时串行要数倍通道延迟, 而各接收人间本无依赖;
        # 落库与回执仍按 (role, channel) 顺序串行进行, 保证推送台账顺序与行为确定.
        if len(messages) > 1:
            with ThreadPoolExecutor(max_workers=min(len(messages), 8)) as pool:
                transmissions = list(pool.map(self._transmit, messages))
        else:
            transmissions = [self._transmit(message) for message in messages]
        receipts = [
            self._record(message, transmission, origin, spec.push_sla_seconds)
            for message, transmission in zip(messages, transmissions)
        ]

        successes = [r for r in receipts if r["ok"]]
        status = "sent" if len(successes) == len(receipts) else "partial" if successes else "failed"
        return {
            "roles": list(roles), "channels": channels, "receipts": receipts,
            "status": status, "first_success_at": successes[0]["sent_at"] if successes else None,
            "end_to_end_seconds": round(max(r["end_to_end_ms"] for r in receipts) / 1000, 3),
            "sla_seconds": spec.push_sla_seconds, "sla_ok": all(r["sla_ok"] for r in receipts),
        }

    def _transmit(self, message: PushMessage) -> tuple[PushReceipt, datetime, datetime]:
        """纯网络部分 (线程安全): 返回回执与实际收发时间, 不碰数据库."""
        started = now()
        try:
            receipt = self.channels[message.channel].send(message)
        except Exception as exc:  # 一个通道异常不应跳过其他接收人或通道
            receipt = PushReceipt(False, message.channel, f"{type(exc).__name__}: {exc}")
        return receipt, started, now()

    def _record(
        self, message: PushMessage, transmission: tuple[PushReceipt, datetime, datetime],
        origin: datetime, sla_seconds: float,
    ) -> dict[str, Any]:
        """落推送台账并组装回执 dict; 在发送完成后按固定顺序串行调用."""
        receipt, started, finished = transmission
        elapsed = (finished - origin).total_seconds()
        end_to_end_ms = round(elapsed * 1000, 1)
        sla_ok = receipt.ok and 0 <= elapsed <= sla_seconds
        self.store.add_push(
            message.case_id, message.channel, message.role, message.recipient, message.title, message.body,
            "sent" if receipt.ok else "failed", receipt.detail, end_to_end_ms,
            started_at=ts(started), sent_at=ts(finished), sla_ok=sla_ok,
        )
        return {
            "channel": message.channel, "role": message.role, "recipient": message.recipient,
            "ok": receipt.ok, "detail": receipt.detail, "started_at": ts(started), "sent_at": ts(finished),
            "latency_ms": round((finished - started).total_seconds() * 1000, 1),
            "end_to_end_ms": end_to_end_ms, "sla_ok": sla_ok,
        }

    def _send(self, message: PushMessage, origin: datetime, sla_seconds: float) -> dict[str, Any]:
        """单发串行路径 (保留给测试与调用方直接使用)."""
        return self._record(message, self._transmit(message), origin, sla_seconds)

    def dispatch(self, case: dict[str, Any], verdict: ReviewVerdict) -> dict[str, Any]:
        title = (f"【{taxonomy.LEVELS[verdict.level]['name']}】"
                 f"{verdict.incident_category + '·' if verdict.incident_category else ''}{verdict.workorder_title}")
        summary = self.notify(case, verdict.level, title, verdict.workorder_body,
                              datetime.fromisoformat(case["created_at"]), verdict.notifications)
        primary = summary["receipts"][0]
        completed = datetime.fromisoformat(summary["receipts"][-1]["sent_at"])

        self.store.update_case(
            case["id"],
            status="pushed" if summary["first_success_at"] else "reviewed",
            level=verdict.level,
            role=primary["role"],
            assignee=primary["recipient"],
            escalation_due_at=ts(completed + timedelta(seconds=settings.escalation_seconds)),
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
        label = {"sent": "成功", "partial": "部分成功", "failed": "失败"}[summary["status"]]
        self.store.add_timeline(
            case["id"],
            "push",
            f"按 {taxonomy.LEVELS[verdict.level]['name']} 级推送{label}："
            f"{'/'.join(taxonomy.ROLES[r]['name'] for r in summary['roles'])}"
            f"（通道 {'+'.join(summary['channels'])}，端到端 {summary['end_to_end_seconds']}s，"
            f"SLA {summary['sla_seconds']:.0f}s {'达标' if summary['sla_ok'] else '未达标'}）",
            {**summary, "latency_seconds": summary["end_to_end_seconds"], "sla": summary["sla_seconds"]},
        )
        return summary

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
