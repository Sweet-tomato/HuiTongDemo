"""调度层：负荷预测、清运计划、历史计划、负荷时序（原 api.py 741-786 行）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.auth import Actor, require_permission
from app.api.deps import ctx_of
from app.core.config import settings

router = APIRouter()


@router.get("/dispatch/predictions", tags=["调度层"])
def predictions(request: Request, actor: Actor = Depends(require_permission("/dispatch", "read"))) -> dict:
    ctx = ctx_of(request)
    return {
        "threshold": settings.fill_forecast_threshold,
        "method": "EMA(alpha=%.2f) + 最小二乘斜率" % settings.forecast_ema_alpha,
        "predictions": ctx.pipeline.predictions(station_ids=actor.station_ids),
    }


@router.post("/dispatch/plan", tags=["调度层"])
def build_plan(request: Request, actor: Actor = Depends(require_permission("/dispatch", "write"))) -> dict:
    return ctx_of(request).pipeline.build_plan(station_ids=actor.station_ids)


@router.get("/dispatch/plans", tags=["调度层"])
def list_plans(request: Request, limit: int = Query(5, ge=1, le=20), actor: Actor = Depends(require_permission("/dispatch", "read"))) -> dict:
    """历史清运计划; 计划是站点级路线, 站点范围外的 stops 一律剔除."""
    scope = set(actor.station_ids)
    plans = []
    for plan in ctx_of(request).store.list_plans(limit):
        payload = dict(plan["payload"])
        payload["stops"] = [s for s in payload.get("stops") or [] if s.get("station_id") in scope]
        plans.append({"id": plan["id"], "created_at": plan["created_at"], "payload": payload})
    return {"plans": plans}


@router.get("/dispatch/series", tags=["调度层"])
def fill_series(request: Request, limit: int = Query(40, ge=5, le=200), actor: Actor = Depends(require_permission("/dispatch", "read"))) -> dict:
    """各站点最近 N 个负荷率采样, 用于控制台画趋势图."""
    ctx = ctx_of(request)
    series = []
    for station in ctx.store.list_stations():
        if station.disabled or station.id not in actor.station_ids:
            continue
        samples = ctx.store.fill_samples(station.id, limit=limit)
        series.append(
            {
                "station_id": station.id,
                "station_name": station.name,
                "samples": [
                    {"t": t.strftime("%H:%M:%S"), "v": round(v, 3)} for t, v in samples
                ],
            }
        )
    return {"series": series}
