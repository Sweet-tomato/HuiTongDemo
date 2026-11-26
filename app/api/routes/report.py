"""报表层：台账汇总、当日运营总结（原 api.py 813-859 行）。"""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, Request

from app.api.auth import Actor, require_permission
from app.api.deps import ctx_of
from app.core.utils import now, ts

router = APIRouter()


@router.get("/reports/summary", tags=["应用层"])
def report_summary(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    """台账报表: 24 小时分布, 按事件类型统计, 状态/等级分布, 推送与核销."""
    return ctx_of(request).store.report_summary(station_ids=actor.station_ids)


@router.get("/reports/digest", tags=["应用层"])
def report_digest(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    """当日 VLM 运营总结: 一段人话总结 + 主要问题 + 处置建议 (无 LLM 时走规则化总结)."""
    ctx = ctx_of(request)
    summary = ctx.store.report_summary(station_ids=actor.station_ids)
    cases = ctx.store.list_cases(limit=200, station_ids=actor.station_ids)
    station_counter = Counter(case["station_name"] for case in cases)
    payload = {
        "date": summary.get("date"),
        "total_cases": summary.get("total_cases"),
        "level_counts": summary.get("level_counts"),
        "status_counts": summary.get("status_counts"),
        "class_stats": summary.get("class_stats"),
        "suppressed": summary.get("suppressed"),
        "rejected": (summary.get("status_counts") or {}).get("rejected", 0),
        "station_stats": [
            {"station_name": name, "count": count} for name, count in station_counter.most_common(5)
        ],
        "sample_cases": [
            {
                "id": case["id"],
                "station_name": case["station_name"],
                "event_name": case["event_name"],
                "level": case["level"],
                "status": case["status"],
                "summary": (case.get("verdict") or {}).get("summary") if isinstance(case.get("verdict"), dict) else None,
            }
            for case in cases[:5]
        ],
    }
    digest = ctx.pipeline.digest.build(payload)
    return {
        "date": payload["date"],
        "generated_at": ts(now()),
        **digest,
        "totals": {
            "total_cases": payload["total_cases"],
            "level_counts": payload["level_counts"],
            "status_counts": payload["status_counts"],
        },
    }
