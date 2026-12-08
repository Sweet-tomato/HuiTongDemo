"""总览域: 看板/指标."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.auth import (
    Actor,
    require_permission,
)
from app.api.routes.common import (
    ctx_of,
)

router = APIRouter()


@router.get("/overview", tags=["总览"])
def overview(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    return ctx_of(request).pipeline.overview(station_ids=actor.station_ids)


@router.get("/overview/dashboard", tags=["总览"])
def dashboard(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    """Web 首页：可见站点、状态总数、小时分布、活动事件和最近待处理工单。"""
    return ctx_of(request).pipeline.dashboard(actor.station_ids)


@router.get("/metrics", tags=["总览"])
def metrics(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    ctx = ctx_of(request)
    data = ctx.pipeline.metrics(station_ids=actor.station_ids)
    sensing = ctx.streams.status()
    rows = [s for s in sensing["stations"] if s["station_id"] in actor.station_ids]
    waits = [float(s["queue_wait_ms"]) for s in rows if s.get("queue_wait_ms") is not None]
    data["sensing"] = {
        "active_streams": sum(1 for s in rows if s.get("state") == "running" and not s.get("stalled")),
        "max_streams": sensing["max_streams"],
        "stalled_count": sum(1 for s in rows if s.get("stalled")),
        "dropped_frames": sum(int(s.get("dropped_frames", 0) or 0) for s in rows),
        "reconnects": sum(int(s.get("reconnects", 0) or 0) for s in rows),
        "avg_queue_wait_ms": round(sum(waits) / len(waits), 1) if waits else 0.0,
    }
    return data
