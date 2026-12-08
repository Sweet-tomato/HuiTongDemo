"""演示域."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.auth import (
    Actor,
    require_permission,
)
from app.api.routes.common import (
    ctx_of,
)
from app.api.schemas import (
    ScenarioOut,
)

router = APIRouter()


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
    # 手动推进是演示调试动作: 等后台研判落地并还原最终结局, 让返回体能回答"这几 tick 开出了什么单"
    ctx.pipeline.wait_reviews()
    opened = []
    for r in results:
        for c in r.get("cases") or []:
            outcome = ctx.pipeline.review_outcome(c.get("case_id", "")) if c.get("action") == "pending_review" else None
            final = outcome or c
            if final.get("action") in ("pushed", "suppressed"):
                opened.append(final)
    return {"ticks": ticks, "frames": len(results), "cases": opened}


@router.post("/demo/reset", tags=["演示"])
def reset_demo(request: Request, actor: Actor = Depends(require_permission("/demo", "write"))) -> dict:
    ctx = ctx_of(request)
    ctx.streams.stop_all()
    return ctx.simulator.reset()
