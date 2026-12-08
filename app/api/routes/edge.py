"""边缘层: 检测/样本/帧/事件."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.api.auth import (
    Actor,
    require_permission,
    require_station,
)
from app.api.routes import common as _common
from app.api.routes.common import (
    _decode_data_url,
    _decode_image_bytes,
    _visible_frame_result,
    ctx_of,
)
from app.api.schemas import (
    FrameIngestRequest,
)
from app.core.config import settings
from app.core.contracts import FramePacket
from app.core.utils import new_frame_id, now, ts
from app.pipeline import detection_payload, limit_image_size

router = APIRouter()

# /live/detect 入站图像体积上限 (bytes)
LIVE_MAX_BYTES = 4_000_000


@router.get("/detector", tags=["边缘层"])
def detector_info(request: Request, warm: bool = Query(False, description="预热并验证真实模型加载(部署冒烟用, 比默认调用慢)"),
                  actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    """检测引擎自述. 默认零成本只报告状态 (看板轮询); warm=1 时主动触发模型加载,
    供部署冒烟黑盒验证模型文件/依赖在容器内真实可用."""
    ctx = ctx_of(request)
    describe = getattr(ctx.pipeline.detector, "describe", None)
    if not describe:
        return {"engine": getattr(ctx.pipeline.detector, "name", "?")}
    if warm:
        try:
            return describe(initialize=True)
        except TypeError:
            pass  # twin 等简易实现不接受 initialize 参数, 回退默认自述
    return describe()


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


@router.post("/detections", tags=["边缘层"])
def detect_json(request: Request, payload: FrameIngestRequest, actor: Actor = Depends(require_permission("/detect", "write"))) -> dict:
    require_station(actor, payload.station_id)
    if payload.image_base64 and len(payload.image_base64) > _common.MAX_IMAGE_B64:
        raise HTTPException(status_code=413, detail="图像过大，请压缩后重传")
    ctx = ctx_of(request)
    image_b64 = payload.image_base64
    image = None
    if image_b64 and settings.detector_mode == "local":
        # 本地推理直接保留 ndarray: 省掉 OnnxDetector 里的 base64/解码,
        # 也让 pipeline 能把 4K 手机图先缩到 INGEST_MAX_DIM
        image = _decode_data_url(image_b64)
        if image is not None:
            image_b64 = None
    frame = FramePacket(
        station_id=payload.station_id,
        ts=now(),
        frame_id=new_frame_id(),
        fill_ratio=payload.fill_ratio,
        phase=payload.phase or "",
        source="upload",
        image=image,
        image_b64=image_b64,
        forced_events=tuple(payload.forced_events),
        # 显式 is not None: `or` 会把合法的 0.0 置信度吞掉, 无法注入零置信误报场景
        meta={"forced_conf": payload.forced_confidence if payload.forced_confidence is not None else 0.86},
    )
    try:
        return _visible_frame_result(request, actor, ctx.pipeline.ingest_frame(frame))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/live/detect", tags=["感知层"])
async def live_detect(
    request: Request,
    station_id: str = Query(..., min_length=1, description="站点 ID"),
    conf: float = Query(0.0, ge=0.0, le=1.0, description="置信度下限，仅过滤响应，不改模型阈值"),
    actor: Actor = Depends(require_permission("/detect", "write")),
) -> dict:
    """手机浏览器逐帧调用：请求体为 JPEG/PNG 原始字节，返回归一化检测框。

    与 `POST /detections` 的关键区别是**不进入业务流水线**：不写 frames 台账、
    不过规则引擎、不建单、不推送。移动端预览按 3~5 fps 连发，若走 /detections
    会在几秒内制造大量工单并触发 VLM 研判，因此单开一条只读推理通道。

    返回的 bbox 为 `[x1/W, y1/H, x2/W, y2/H]`，与前端画布尺寸无关，手机横竖屏
    切换后前端只需重算映射，不必重新请求。
    """
    require_station(actor, station_id)
    ctx = ctx_of(request)
    station = ctx.store.get_station(station_id)
    if station is None:
        raise HTTPException(status_code=404, detail=f"未知站点 {station_id}")

    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="请求体为空，请提交 JPEG/PNG 原始字节")
    if len(raw) > LIVE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="画面过大，请压缩到 4MB 以内再传")

    started = time.perf_counter()
    image = await run_in_threadpool(_decode_image_bytes, raw)
    if image is None:
        raise HTTPException(status_code=400, detail="无法解析画面，请使用 JPEG/PNG")
    # 手机原图常见 3~4K, 先按 INGEST_MAX_DIM 收敛长边: 模型侧本来就要 letterbox,
    # 缩小不改变归一化坐标, 但能省掉一半以上的解码与缩放内存带宽
    image = limit_image_size(image, settings.ingest_max_dim)
    height, width = image.shape[:2]
    frame = FramePacket(
        station_id=station_id,
        ts=now(),
        frame_id=new_frame_id(),
        width=int(width),
        height=int(height),
        # 数字孪生兜底检测器按负荷生成框; 真实模型路径不读这个字段
        fill_ratio=station.fill_ratio,
        source="camera",
        image=image,
    )
    detections = await run_in_threadpool(ctx.pipeline.detector.detect, frame)
    server_ms = round((time.perf_counter() - started) * 1000, 1)
    kept = [d for d in detections if d.confidence >= conf]
    engine = frame.meta.get("engine", "twin")
    return {
        "station_id": station_id,
        "station_name": station.name,
        "ts": ts(now()),
        "engine": engine,
        "detector": getattr(ctx.pipeline.detector, "name", "?"),
        "width": int(width),
        "height": int(height),
        "server_ms": server_ms,
        "count": len(kept),
        "detections": [detection_payload(d) for d in kept],
        # 明确告知调用方本接口不落库, 避免被误当成上报通道
        "committed": False,
    }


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


@router.get("/frames", tags=["边缘层"])
def recent_frames(request: Request, limit: int = Query(20, ge=1, le=100), actor: Actor = Depends(require_permission("/stations", "read"))) -> dict:
    return {"frames": ctx_of(request).store.recent_frames(limit, station_ids=actor.station_ids)}


@router.get("/events", tags=["智能层"])
def events(request: Request, actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    ctx = ctx_of(request)
    return {
        "active": [
            e for e in ctx.pipeline.engine.snapshot() if e["station_id"] in actor.station_ids
        ],
        "recent": ctx.store.recent_frames(15, station_ids=actor.station_ids),
    }
