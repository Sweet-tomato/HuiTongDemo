"""感知层：站点 CRUD、负荷校准（原 api.py 235-316 行）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.auth import Actor, require_permission
from app.api.deps import _audit, _station_in_scope, _station_payload, ctx_of
from app.api.schemas import FillCalibrateRequest, StationCreate, StationOut, StationUpdate

router = APIRouter()


@router.get("/stations", response_model=list[StationOut], tags=["感知层"])
def list_stations(request: Request, actor: Actor = Depends(require_permission("/stations", "read"))) -> list[dict]:
    # 走轻量载荷而非完整 overview(): 站点列表不需要 stats/工单/帧/推送;
    # 范围下推给 payload, 越界站点连预测/工单聚合都不必计算
    return ctx_of(request).pipeline.stations_payload(station_ids=actor.station_ids)


@router.post("/stations", response_model=StationOut, tags=["感知层"])
def create_station(request: Request, payload: StationCreate, actor: Actor = Depends(require_permission("/stations", "write"))) -> dict:
    ctx = ctx_of(request)
    station = ctx.store.add_station(
        name=payload.name,
        address=payload.address,
        lat=payload.lat,
        lng=payload.lng,
        camera=payload.camera,
        edge_device=payload.edge_device,
        cleaner=payload.cleaner,
        grid_member=payload.grid_member,
        property_owner=payload.property_owner,
        fill_ratio=payload.fill_ratio,
    )
    _audit(request, actor, "station.create", "station", station.id, station.id, station.name)
    return next(s for s in ctx.pipeline.stations_payload() if s["id"] == station.id)


@router.get("/stations/{station_id}", response_model=StationOut, tags=["感知层"])
def get_station(request: Request, station_id: str, actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    if not _station_in_scope(request, station_id, actor):
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    return _station_payload(request, station_id)


@router.patch("/stations/{station_id}", response_model=StationOut, tags=["感知层"])
def update_station(request: Request, station_id: str, payload: StationUpdate, actor: Actor = Depends(require_permission("/stations", "write"))) -> dict:
    if not _station_in_scope(request, station_id, actor):
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    fields = payload.model_dump(exclude_unset=True)
    if fields.get("rtsp_url") == "":
        fields["rtsp_url"] = None  # 空字符串语义 = 清除拉流地址
    ctx_of(request).store.update_station(station_id, **fields)
    _audit(request, actor, "station.update", "station", station_id, station_id, ",".join(sorted(fields)))
    return _station_payload(request, station_id)


@router.delete("/stations/{station_id}", response_model=StationOut, tags=["感知层"])
def disable_station(request: Request, station_id: str, actor: Actor = Depends(require_permission("/stations", "write"))) -> dict:
    """停用站点 (软删除): 置 disabled 标志而非删行 -- 工单/帧/时序历史全部保留,
 预测与调度不再纳入, 模拟 tick 不再驱动; PATCH {"disabled": false} 可恢复."""
    if not _station_in_scope(request, station_id, actor):
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    ctx_of(request).store.update_station(station_id, disabled=True)
    _audit(request, actor, "station.disable", "station", station_id, station_id)
    return _station_payload(request, station_id)


@router.post("/stations/{station_id}/fill", response_model=StationOut, tags=["感知层"])
def calibrate_fill(request: Request, station_id: str, payload: FillCalibrateRequest, actor: Actor = Depends(require_permission("/stations", "write"))) -> dict:
    """人工满溢度校准: 视觉估计之外的人工/传感器读数写回负荷率.

    同时写站点当前值与一条 source='manual' 的采样 -- 预测曲线把人工点当作
    真实观测参与拟合, 与 sim/vision 来源的采样同权.
    """
    if not _station_in_scope(request, station_id, actor):
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    store = ctx_of(request).store
    store.update_station(station_id, fill_ratio=payload.fill_ratio)
    store.add_fill_sample(station_id, payload.fill_ratio, source="manual")
    _audit(request, actor, "station.fill_calibrate", "station", station_id, station_id,
           f"{payload.fill_ratio:.2f} {payload.note}".strip())
    return _station_payload(request, station_id)
