"""智能层：事件流、实时拉流状态、研判器自述（原 api.py 473-519、792-810 行）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.auth import Actor, require_permission, require_station
from app.api.deps import _audit, ctx_of

router = APIRouter()


@router.get("/events", tags=["智能层"])
def events(request: Request, actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    ctx = ctx_of(request)
    return {
        "active": [
            e for e in ctx.pipeline.engine.snapshot() if e["station_id"] in actor.station_ids
        ],
        "recent": ctx.store.recent_frames(15, station_ids=actor.station_ids),
    }


@router.get("/streams", tags=["感知层"])
def stream_status(
    request: Request,
    actor: Actor = Depends(require_permission("/stations", "read")),
) -> dict:
    """各站点实时拉流状态: state / frames / reader_fps / reconnects / queue_wait_ms / last_frame_age_seconds / stalled / last_error."""
    data = ctx_of(request).streams.status()
    data["stations"] = [s for s in data["stations"] if s["station_id"] in actor.station_ids]
    return data


@router.post("/stations/{station_id}/stream/{action}", tags=["感知层"])
def stream_control(
    request: Request,
    station_id: str,
    action: str,
    url: str | None = Query(None, description="临时指定流地址（rtsp://... 或本地视频文件路径）"),
    actor: Actor = Depends(require_permission("/detect", "write")),
) -> dict:
    """启动/停止某个站点的实时拉流; 未配置 rtsp_url 时可用 url 参数临时指定."""
    require_station(actor, station_id)
    ctx = ctx_of(request)
    if action == "start":
        try:
            out = ctx.streams.start(station_id, url=url)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif action == "stop":
        out = ctx.streams.stop(station_id)
    else:
        raise HTTPException(status_code=400, detail="action 只支持 start/stop")
    _audit(request, actor, f"stream.{action}", "station", station_id, station_id, url or "")
    return out


@router.get("/reviewer", tags=["智能层"])
def reviewer_info(request: Request, actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    """当前研判 / 核销 / 跟踪 / 冷却策略自述 (判断用的是真模型还是规则兜底)."""
    ctx = ctx_of(request)
    pipeline = ctx.pipeline
    return {
        "reviewer": (
            pipeline.reviewer.describe()
            if hasattr(pipeline.reviewer, "describe")
            else {"engine": getattr(pipeline.reviewer, "name", "?")}
        ),
        "verifier": (
            pipeline.verifier.describe()
            if hasattr(pipeline.verifier, "describe")
            else {"engine": getattr(pipeline.verifier, "name", "?")}
        ),
        "tracker": pipeline.tracker.describe(),
        "cooldown": pipeline.engine.cooldown.describe(),
    }
