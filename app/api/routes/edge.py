"""边缘层：检测器自述、样例画面、帧入库、边缘链路、实时帧（原 api.py 319-470 行）。"""
from __future__ import annotations

import base64
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.api.auth import Actor, require_permission, require_station
from app.api.deps import MAX_IMAGE_B64, _audit, ctx_of
from app.api.schemas import FrameIngestRequest
from app.core.config import settings
from app.core.contracts import FramePacket
from app.core.utils import new_frame_id, now

router = APIRouter()


@router.get("/detector", tags=["边缘层"])
def detector_info(request: Request, actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    ctx = ctx_of(request)
    describe = getattr(ctx.pipeline.detector, "describe", None)
    return describe() if describe else {"engine": getattr(ctx.pipeline.detector, "name", "?")}


@router.get("/samples", tags=["边缘层"])
def list_samples() -> dict:
    folder = settings.samples_dir
    items = []
    if folder.exists():
        for path in sorted(folder.glob("*")):
            if path.suffix.lower() in {".jpg", ".jpeg", ".png"}:
                items.append({"name": path.name, "size": path.stat().st_size})
    return {"samples": items}


@router.get("/samples/{name}", tags=["边缘层"])
def get_sample(name: str) -> FileResponse:
    path = settings.samples_dir / Path(name).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="示例画面不存在")
    return FileResponse(path)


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
    return result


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
    image_b64 = None
    if file is not None:
        raw = await file.read()
        # MAX_IMAGE_B64 按 base64 字符数定义, 原始字节上限约为其 3/4;
        # 直接比字节数会放行 ~8M 文件, 编码后 ~10.7M 仍超限进库
        if len(raw) > MAX_IMAGE_B64 * 3 // 4:
            raise HTTPException(status_code=413, detail="画面文件过大，请压缩后重传")
        if raw:
            image_b64 = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
    frame = FramePacket(
        station_id=station_id,
        ts=now(),
        frame_id=new_frame_id(),
        fill_ratio=fill_ratio,
        phase=phase or "",  # 空值交给 ingest 按钟点回填, 不写死 "day"
        source="upload",
        image_b64=image_b64,
        forced_events=keys,
    )
    try:
        result = await run_in_threadpool(ctx.pipeline.ingest_frame, frame)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    result["image_received"] = bool(image_b64)
    result["note"] = (
        "已接收画面；边缘检测由可替换的 Detector 实现，demo 用站点负荷驱动的数字孪生检测器"
        if image_b64
        else result.get("note", "无画面，按站点实时状态推理")
    )
    return result


@router.post("/detections", tags=["边缘层"])
def detect_json(request: Request, payload: FrameIngestRequest, actor: Actor = Depends(require_permission("/detect", "write"))) -> dict:
    require_station(actor, payload.station_id)
    if payload.image_base64 and len(payload.image_base64) > MAX_IMAGE_B64:
        raise HTTPException(status_code=413, detail="图像过大，请压缩后重传")
    ctx = ctx_of(request)
    frame = FramePacket(
        station_id=payload.station_id,
        ts=now(),
        frame_id=new_frame_id(),
        fill_ratio=payload.fill_ratio,
        phase=payload.phase or "",
        source="upload",
        image_b64=payload.image_base64,
        forced_events=tuple(payload.forced_events),
        # 显式 is not None: `or` 会把合法的 0.0 置信度吞掉, 无法注入零置信误报场景
        meta={"forced_conf": payload.forced_confidence if payload.forced_confidence is not None else 0.86},
    )
    try:
        return ctx.pipeline.ingest_frame(frame)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/edge/status", tags=["边缘层"])
def edge_status(request: Request, actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    ctx = ctx_of(request)
    # 行级隔离: 只回报告前操作者可见站点的边缘状态
    stations = [s for s in ctx.store.list_stations() if s.id in actor.station_ids]
    status = ctx.pipeline.edge.status([s.id for s in stations])
    return {
        "target_fps": settings.infer_fps_target,
        "stations": [
            {"station_id": s.id, "station_name": s.name, **status[s.id]} for s in stations
        ],
        "backlog_total": sum(status[s.id]["backlog"] for s in stations),
    }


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


@router.get("/frames", tags=["边缘层"])
def recent_frames(request: Request, limit: int = Query(20, ge=1, le=100), actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    return {"frames": ctx_of(request).store.recent_frames(limit, station_ids=actor.station_ids)}
