"""总览 / 指标 / 演示：控制台首页与演示控制（原 api.py 862-895 行）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.auth import Actor, require_permission
from app.api.deps import ctx_of
from app.api.schemas import ScenarioOut

router = APIRouter()


@router.get("/overview", tags=["总览"])
def overview(request: Request, actor: Actor = Depends(require_permission("/dashboard", "read"))) -> dict:
    return ctx_of(request).pipeline.overview(station_ids=actor.station_ids)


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


@router.post("/demo/scenario/{name}", response_model=ScenarioOut, tags=["演示"])
def run_scenario(request: Request, name: str, actor: Actor = Depends(require_permission("/demo", "write"))) -> dict:
    ctx = ctx_of(request)
    try:
        return ctx.simulator.scenario(name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/demo/tick", tags=["演示"])
def manual_tick(request: Request, ticks: int = Query(1, ge=1, le=20), actor: Actor = Depends(require_permission("/demo", "write"))) -> dict:
    ctx = ctx_of(request)
    results = ctx.simulator.tick(ticks)
    opened = [
        c for r in results for c in r.get("cases") or [] if c.get("action") in ("pushed", "suppressed")
    ]
    return {"ticks": ticks, "frames": len(results), "cases": opened}


@router.post("/demo/reset", tags=["演示"])
def reset_demo(request: Request, actor: Actor = Depends(require_permission("/demo", "write"))) -> dict:
    ctx = ctx_of(request)
    ctx.streams.stop_all()
    return ctx.simulator.reset()
