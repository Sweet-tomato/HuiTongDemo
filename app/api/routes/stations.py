"""感知层: 站点与视频流管理."""
from __future__ import annotations

import base64
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool

from app.api.auth import (
    Actor,
    require_permission,
    require_station,
)
from app.api.routes.common import (
    MAX_IMAGE_B64,
    _audit,
    _decode_image_bytes,
    _station_in_scope,
    _station_payload,
    _visible_frame_result,
    ctx_of,
)
from app.api.schemas import (
    FillCalibrateRequest,
    StationCreate,
    StationOut,
    StationUpdate,
)
from app.core.config import settings
from app.core.contracts import FramePacket
from app.core.utils import new_frame_id, now

router = APIRouter()


@router.get("/stations", response_model=list[StationOut], tags=["感知层"])
def list_stations(request: Request, actor: Actor = Depends(require_permission("/stations", "read"))) -> list[dict]:
    # 走轻量载荷而非完整 overview(): 站点列表不需要 stats/工单/帧/推送;
    # 范围下推给 payload, 越界站点连预测/工单聚合都不必计算
    return ctx_of(request).pipeline.stations_payload(station_ids=actor.station_ids, case_role=actor.case_role)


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
    return _station_payload(request, station.id)


@router.get("/stations/{station_id}", response_model=StationOut, tags=["感知层"])
def get_station(request: Request, station_id: str, actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    require_station(actor, station_id)
    return _station_payload(request, station_id, actor.case_role)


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


@router.post("/stations/{station_id}/samples/{name}", tags=["边缘层"])
def detect_sample(request: Request, station_id: str, name: str, actor: Actor = Depends(require_permission("/detect", "write"))) -> dict:
    """用示例画面跑一次真实 ONNX 推理 (控制台“示例画面检测”按钮)."""
    require_station(actor, station_id)
    ctx = ctx_of(request)
    path = settings.samples_dir / Path(name).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="示例画面不存在")
    image_b64 = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()
    frame = FramePacket(
        station_id=station_id,
        ts=now(),
        frame_id=new_frame_id(),
        source="upload",
        image_b64=image_b64,
    )
    try:
        result = ctx.pipeline.ingest_frame(frame)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    result["sample"] = path.name
    result["image_received"] = True
    return _visible_frame_result(request, actor, result)


@router.post("/stations/{station_id}/frames", tags=["感知层"])
async def ingest_frame(
    request: Request,
    station_id: str,
    file: UploadFile | None = File(None),
    forced_events: str = Form(""),
    fill_ratio: float | None = Form(None),
    phase: str | None = Form(None),
    actor: Actor = Depends(require_permission("/detect", "write")),
) -> dict:
    require_station(actor, station_id)
    ctx = ctx_of(request)
    keys = tuple(k.strip() for k in forced_events.split(",") if k.strip())
    image = None
    image_b64 = None
    if file is not None:
        raw = await file.read()
        # MAX_IMAGE_B64 按 base64 字符数定义, 原始字节上限约为其 3/4;
        # 直接比字节数会放行 ~8M 文件, 编码后 ~10.7M 仍超限进库
        if len(raw) > MAX_IMAGE_B64 * 3 // 4:
            raise HTTPException(status_code=413, detail="画面文件过大，请压缩后重传")
        if raw:
            if settings.detector_mode == "http":
                # HTTP 检测器只接受 base64, 保留原字节编码, 避免解码后重新编码
                image_b64 = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
            else:
                image = await run_in_threadpool(_decode_image_bytes, raw)
                if image is None:
                    raise HTTPException(status_code=400, detail="无法解析画面文件，请上传 JPEG/PNG")
    frame = FramePacket(
        station_id=station_id,
        ts=now(),
        frame_id=new_frame_id(),
        fill_ratio=fill_ratio,
        phase=phase or "",  # 空值交给 ingest 按钟点回填, 不写死 "day"
        source="upload",
        image=image,
        image_b64=image_b64,
        forced_events=keys,
    )
    try:
        result = await run_in_threadpool(ctx.pipeline.ingest_frame, frame)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    result["image_received"] = image is not None or bool(image_b64)
    result["note"] = (
        "已接收画面；边缘检测由可替换的 Detector 实现，demo 用站点负荷驱动的数字孪生检测器"
        if result["image_received"]
        else result.get("note", "无画面，按站点实时状态推理")
    )
    return _visible_frame_result(request, actor, result)


@router.post("/stations/{station_id}/edge/{action}", tags=["边缘层"])
def edge_link(request: Request, station_id: str, action: str, actor: Actor = Depends(require_permission("/detect", "write"))) -> dict:
    require_station(actor, station_id)
    ctx = ctx_of(request)
    if action not in ("offline", "online", "flush"):
        raise HTTPException(status_code=400, detail="action 只支持 offline/online/flush")
    if action == "flush":
        out = ctx.pipeline.flush_station(station_id)
    else:
        out = ctx.pipeline.set_edge_online(station_id, action == "online")
    _audit(request, actor, f"edge.{action}", "station", station_id, station_id)
    return out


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
