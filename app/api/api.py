"""HTTP 接口层: 按“感知 / 边缘 / 智能 / 应用 / 调度”分组暴露 REST API."""

from __future__ import annotations

import base64
import csv
import io
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

from app.core import taxonomy
from app.core.config import settings
from app.pipeline import detection_payload, limit_image_size, taxonomy_payload
from app.api.schemas import (    AckRequest,
    CaseDetailOut,
    CaseOut,
    EscalateRequest,
    FrameIngestRequest,
    HandleRequest,
    FillCalibrateRequest,
    PushAckRequest,
    ScenarioOut,
    StationCreate,
    StationOut,
    StationUpdate,
    UserCreateRequest,
    UserOut,
    UserUpdateRequest,
)
from app.api.auth import (    Actor,
    User,
    create_community_user,
    current_user_optional,
    get_jwt_strategy,
    list_community_users,
    require_permission,
    require_station,
    update_community_user,
)
from app.core.contracts import FramePacket
from app.core.utils import new_frame_id, now, ts
from app.media.imageutil import probe_image_size
router = APIRouter()
photo_router = APIRouter()

# 入站图像体积上限 (base64 字符数): 与 /cases/{id}/handle 的照片上限保持一致,
MAX_IMAGE_B64 = 8_000_000


def ctx_of(request: Request):
    return request.app.state.ctx


def _decode_image_bytes(raw: bytes):
    """把上传的 JPEG/PNG 直接解码成 BGR ndarray, 避免 base64 编码再解码的往返.

    解码前先解析头部校验像素数: 字节数上限挡不住解压炸弹
    (几 MB 的 PNG 可解码成 GB 级位图), 必须在分配像素内存之前拦截.
    """
    import cv2
    import numpy as np

    size = probe_image_size(raw)
    if size is not None and size[0] * size[1] > settings.max_image_pixels:
        raise HTTPException(
            status_code=413,
            detail=f"图像分辨率过高（{size[0]}x{size[1]}），请压缩到 {settings.max_image_pixels // 1_000_000}MP 以内",
        )
    return cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)


def _decode_data_url(value: str | None):
    if not value:
        return None
    try:
        raw = base64.b64decode(value.split(",", 1)[-1])
    except Exception:  # noqa: BLE001 - 畸形 base64 按无画面处理
        return None
    return _decode_image_bytes(raw)


def _require_case_in_scope(request: Request, case_id: str, actor: Actor) -> dict:
    """越权时按 404 处理, 避免探测其他站点的工单是否存在."""
    case = ctx_of(request).store.get_case(case_id, station_ids=actor.station_ids, role=actor.case_role)
    if case is None:
        raise HTTPException(status_code=404, detail="工单不存在或无权限")
    return case


def _visible_frame_result(request: Request, actor: Actor, result: dict) -> dict:
    """一线人员可以送帧，但响应只能带出其有权访问的工单。"""
    if actor.case_role and result["cases"]:
        store = ctx_of(request).store

        def visible(case_id: str) -> bool:
            return store.case_station_id(case_id, station_ids=actor.station_ids, role=actor.case_role) is not None

        result["cases"] = [c for c in result["cases"] if visible(c["case_id"])]
        for case in result["cases"]:
            if case.get("merged_from") and not visible(case["merged_from"]):
                del case["merged_from"]
    return result


def _audit(request: Request, actor: Actor, action: str, target_type: str, target_id: str,
           station_id: str | None = None, detail: str = "") -> None:
    """操作审计埋点: 只在 mutating 接口成功路径上调用, 失败/越权不落审计."""
    ctx_of(request).store.add_audit(
        actor.id, actor.name, actor.role, action, target_type, target_id, station_id, detail,
        community_id=actor.community_id,
    )


_PHOTO_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_PHOTO_NAME = re.compile(r"[A-Za-z0-9._-]+")


def _case_photo_path(case_id: str, url: str) -> Path | None:
    """/uploads/cases/{id}/{name} 反解为磁盘路径; 任何越界形态都返回 None."""
    prefix = f"/uploads/cases/{case_id}/"
    if not url.startswith(prefix):
        return None
    name = url[len(prefix):]
    if "/" in name or ".." in name or not _PHOTO_NAME.fullmatch(name):
        return None
    root = (settings.upload_dir / "cases").resolve()
    folder = root / case_id
    path = (folder / name).resolve()
    if folder.parent != root or path.parent != folder or path.suffix.lower() not in _PHOTO_TYPES or not path.is_file():
        return None
    return path


@photo_router.api_route("/uploads/cases/{case_id}/{name}", methods=["GET", "HEAD"], include_in_schema=False)
def download_case_photo(request: Request, case_id: str, name: str, actor: Actor = Depends(require_permission("/cases", "read"))) -> FileResponse:
    _require_case_in_scope(request, case_id, actor)
    path = _case_photo_path(case_id, f"/uploads/cases/{case_id}/{name}")
    if path is None:
        raise HTTPException(status_code=404, detail="照片不存在")
    return FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# --------------------------------------------------------------------------- #
# 元信息 / 健康检查
# --------------------------------------------------------------------------- #
@router.get("/health", tags=["系统"])
def health(request: Request) -> dict[str, object]:
    ctx = ctx_of(request)
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.version,
        "stations": len(ctx.store.list_stations()),
        "sim_enabled": settings.sim_enabled,
        "reviewer": getattr(ctx.pipeline.reviewer, "name", "?"),
    }


@router.get("/auth/config", tags=["系统"])
def auth_config() -> dict:
    """前端启动时探测是否需要登录, 以及可用的演示账号 (仅邮箱)."""
    return {
        "auth_enabled": settings.auth_enabled,
        "roles": {key: value["name"] for key, value in taxonomy.ROLES.items()},
        "demo_accounts": [
            {"email": "admin@demo.local", "role": "admin", "stations": "全部"},
            {"email": "property@demo.local", "role": "property", "stations": "全部"},
            {"email": "cleaner@demo.local", "role": "cleaner", "stations": "ST-A / ST-B"},
            {"email": "grid@demo.local", "role": "grid", "stations": "ST-C / ST-D"},
        ] if settings.auth_enabled else [],
    }


@router.get("/auth/me", tags=["系统"])
def auth_me(actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    """当前登录者: 角色, 社区, 可见站点范围 (控制台用它显示"我是谁")."""
    return {
        "id": actor.id,
        "name": actor.name,
        "role": actor.role,
        "role_name": taxonomy.ROLES.get(actor.role, {}).get("name", actor.role),
        "community_id": actor.community_id,
        "station_ids": actor.station_ids,
        "is_dev": actor.is_dev,
    }


@router.post("/auth/refresh", tags=["系统"])
async def auth_refresh(user: User | None = Depends(current_user_optional)) -> dict:
    """刷新 JWT: 旧 token 仍在有效期内时换发新 token.

 采用"有效 token 换新"的轮换制而非独立 refresh token 表 --
 演示规模下不维护吊销状态; token 已过期则 401, 前端重新走 /auth/jwt/login.
 """
    if not settings.auth_enabled:
        return {"access_token": None, "token_type": "bearer", "detail": "开发态未启用认证，无需令牌"}
    if user is None:
        raise HTTPException(status_code=401, detail="未登录或登录态已失效")
    return {"access_token": await get_jwt_strategy().write_token(user), "token_type": "bearer"}


# --------------------------------------------------------------------------- #
# 账号管理 (admin 专属, 社区内收窄): /users 走 Casbin '*' 通配, 非 admin 一律 403
# --------------------------------------------------------------------------- #
@router.get("/users", response_model=list[UserOut], tags=["系统"])
async def list_users(actor: Actor = Depends(require_permission("/users", "read"))) -> list[dict]:
    return await list_community_users(actor.community_id)


@router.post("/users", response_model=UserOut, status_code=201, tags=["系统"])
async def create_user(request: Request, payload: UserCreateRequest, actor: Actor = Depends(require_permission("/users", "write"))) -> dict:
    bad = [sid for sid in payload.station_ids if ctx_of(request).store.get_station(sid) is None]
    if bad:
        raise HTTPException(status_code=400, detail=f"未知站点：{bad}")
    try:
        created = await create_community_user(
            email=payload.email,
            password=payload.password,
            role=payload.role,
            display_name=payload.display_name,
            community_id=actor.community_id,
            station_ids=payload.station_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    _audit(request, actor, "user.create", "user", created["id"], None, f"{payload.email}/{payload.role}")
    return created


@router.patch("/users/{user_id}", response_model=UserOut, tags=["系统"])
async def update_user(request: Request, user_id: str, payload: UserUpdateRequest, actor: Actor = Depends(require_permission("/users", "write"))) -> dict:
    if user_id == actor.id and (payload.is_active is False or (payload.role is not None and payload.role != actor.role)):
        raise HTTPException(status_code=400, detail="不能停用或降级自己的账号")
    if payload.station_ids is not None:
        bad = [sid for sid in payload.station_ids if ctx_of(request).store.get_station(sid) is None]
        if bad:
            raise HTTPException(status_code=400, detail=f"未知站点：{bad}")
    user = await update_community_user(
        user_id,
        actor.community_id,
        role=payload.role,
        display_name=payload.display_name,
        station_ids=payload.station_ids,
        is_active=payload.is_active,
        password=payload.password,
    )
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在或无权限")
    changed = ",".join(sorted(k for k, v in payload.model_dump(exclude_unset=True).items() if v is not None))
    _audit(request, actor, "user.update", "user", user_id, None, changed)
    return user


@router.get("/meta", tags=["系统"])
def meta() -> dict[str, object]:
    return {
        "app": settings.app_name,
        "version": settings.version,
        "taxonomy": taxonomy_payload(),
        "sla_targets": {
            "满溢识别准确率": ">=90%",
            "落地垃圾识别准确率": ">=85%",
            "混投行为识别准确率": ">=80%",
            "边缘单路推理帧率": f">={settings.infer_fps_target:.0f} FPS",
            "端侧事件响应时延": "<=3 秒",
            "烟火告警推送时延": "<=5 秒",
            "二次研判后误报率": "<=10%",
            "单站点硬件成本": "<=1500 元",
            "并发接入站点": ">=8 个",
        },
        "demo_config": {
            "escalation_seconds": settings.escalation_seconds,
            "aggregate_window_seconds": settings.aggregate_window_seconds,
            "sim_tick_seconds": settings.sim_tick_seconds,
            "confirm_frames": settings.edge_confirm_frames,
        },
        "doc_note": "演示环境把文档中的 30 分钟升级阈值压缩为 ESCALATION_SECONDS 秒，便于现场观察。",
    }


# --------------------------------------------------------------------------- #
# 感知层 + 边缘层
# --------------------------------------------------------------------------- #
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


def _station_in_scope(request: Request, station_id: str, actor: Actor) -> bool:
    """行级范围检查: 不存在或不在可见站点内都判 False(路由层 404, 不泄露存在性)."""
    station = ctx_of(request).store.get_station(station_id)
    return station is not None and station.id in actor.station_ids


def _station_payload(request: Request, station_id: str, case_role: str | None = None) -> dict:
    rows = ctx_of(request).pipeline.stations_payload(station_ids=[station_id], case_role=case_role)
    if not rows:
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    return rows[0]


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


@router.post("/detections", tags=["边缘层"])
def detect_json(request: Request, payload: FrameIngestRequest, actor: Actor = Depends(require_permission("/detect", "write"))) -> dict:
    require_station(actor, payload.station_id)
    if payload.image_base64 and len(payload.image_base64) > MAX_IMAGE_B64:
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


# --------------------------------------------------------------------------- #
# 手机端实时识别: 只做推理, 不进业务流水线
# --------------------------------------------------------------------------- #
# 预览帧是逐帧连发的临时数据, 4MB 足够 1280 长边的 JPEG; 再大只会拖慢解码
LIVE_MAX_BYTES = 4_000_000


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


@router.get("/events", tags=["智能层"])
def events(request: Request, actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    ctx = ctx_of(request)
    return {
        "active": [
            e for e in ctx.pipeline.engine.snapshot() if e["station_id"] in actor.station_ids
        ],
        "recent": ctx.store.recent_frames(15, station_ids=actor.station_ids),
    }


# --------------------------------------------------------------------------- #
# 智能层 + 应用层: 工单
# --------------------------------------------------------------------------- #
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


@router.get("/cases", tags=["应用层"])
def list_cases(
    request: Request,
    status: str | None = Query(None, description="new/pushed/acked/verified/rejected/suppressed/open"),
    station_id: str | None = None,
    event_type: str | None = None,
    role: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    actor: Actor = Depends(require_permission("/cases", "read")),
) -> dict:
    ctx = ctx_of(request)
    rows = ctx.store.list_cases(
        status=None if status in (None, "", "all") else status,
        station_id=station_id,
        event_type=event_type,
        role=actor.case_role or role,
        limit=limit,
        station_ids=actor.station_ids,
    )
    return {"total": len(rows), "cases": rows}


def _csv_safe(value: object) -> object:
    """防 CSV 公式注入: 以 = + - @ 制表符开头的单元格前置单引号 (Excel 口径)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t"):
        return "'" + value
    return value


def _ledger_scope(actor: Actor, role: str | None) -> tuple[list[str], str | None]:
    if actor.case_role and role and role != actor.case_role:
        return [], actor.case_role
    return actor.station_ids, actor.case_role or role


@router.get("/cases/ledger", tags=["应用层"])
def case_ledger(request: Request, status: str = "open", station_id: str | None = None,
                event_type: str | None = None, role: str | None = None, q: str = Query("", max_length=160),
                cursor: str | None = Query(None, max_length=128), limit: int = Query(40, ge=1, le=200),
                case_id: str | None = None, include_stations: bool = False,
                actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    """工单台账：按筛选范围统计标签，按游标翻页；case_id 可用于单行刷新，不截断标签计数。"""
    position = None
    if cursor is not None:
        try:
            stamp, key = cursor.split("|")
            datetime.fromisoformat(stamp)
            rowid = int(key)
            if not 0 < rowid < 2**63:
                raise ValueError
            position = stamp, rowid
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="无效的翻页游标") from exc
    store = ctx_of(request).store
    station_ids, effective_role = _ledger_scope(actor, role)
    result = store.case_ledger(station_ids=station_ids, role=effective_role, station_id=station_id,
                               event_type=event_type, q=q, status=status, limit=limit, cursor=position, case_id=case_id)
    if include_stations:
        result["stations"] = [{"id": s.id, "name": s.name} for s in store.list_stations(actor.station_ids)]
    return result


@router.get("/cases/export", tags=["应用层"])
def export_cases(request: Request, limit: int = Query(2000, ge=1, le=10000), status: str = "all",
                 station_id: str | None = None, event_type: str | None = None, role: str | None = None,
                 q: str = Query("", max_length=160), actor: Actor = Depends(require_permission("/cases", "read"))) -> Response:
    """台账导出 CSV (物业月度考核用): UTF-8 BOM 头让 Excel 直接识别中文;
    行级范围与 /cases 列表同口径, 照片等大字段不进导出."""
    station_ids, effective_role = _ledger_scope(actor, role)
    rows = ctx_of(request).store.list_cases(status=status, station_id=station_id, event_type=event_type,
                                            limit=limit, station_ids=station_ids, role=effective_role, q=q)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["工单号", "站点", "站点名称", "事件类型", "事件名称", "等级", "状态", "状态名称",
                     "标题", "责任角色", "责任人", "命中帧数", "平均置信度", "重复次数",
                     "立案时间", "推送时间", "核销时间"])
    for c in rows:
        writer.writerow([_csv_safe(v) for v in (
            c["id"], c["station_id"], c["station_name"], c["event_type"], c["event_name"],
            c["level"], c["status"], c["status_name"], c["title"], c.get("role"),
            c.get("assignee"), c["hit_frames"], c["avg_confidence"], c["duplicate_count"],
            c["created_at"], c.get("pushed_at"), c.get("verified_at"),
        )])
    return Response(
        content="﻿" + buf.getvalue(),  # BOM: 否则 Excel 按 ANSI 解码中文全乱码
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="cases.csv"'},
    )


@router.get("/cases/{case_id}", response_model=CaseDetailOut, tags=["应用层"])
def case_detail(request: Request, case_id: str, actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    case = _require_case_in_scope(request, case_id, actor)
    ctx = ctx_of(request)
    case["timeline"] = ctx.store.timeline(case_id)
    case["pushes"] = ctx.store.list_pushes(case_id=case_id, limit=30)
    return case


@router.post("/cases/{case_id}/photos", tags=["应用层"])
async def upload_case_photo(request: Request, case_id: str, file: UploadFile = File(...), kind: str = Query("after", pattern="^(before|after)$"), actor: Actor = Depends(require_permission("/cases", "write"))) -> dict:
    """处置照片直传 (对象存储替身): multipart 落盘到 /uploads/cases/{id}/, 返回 URL.

    前端先调本接口拿 url, 再在 /cases/{id}/handle 里传 photo_url --
    工单表只存 URL, 避免把 MB 级 base64 塞进每行记录.
    """
    case = _require_case_in_scope(request, case_id, actor)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in _PHOTO_TYPES or not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="仅接受 jpg/jpeg/png/webp 图片")
    max_bytes = MAX_IMAGE_B64 * 3 // 4
    raw = await file.read(max_bytes + 1)
    if not raw:
        raise HTTPException(status_code=400, detail="照片不能为空")
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail="照片过大，请压缩后重传")
    folder = settings.upload_dir / "cases" / case_id
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{kind}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}{suffix}"
    (folder / name).write_bytes(raw)
    url = f"/uploads/cases/{case_id}/{name}"
    _audit(request, actor, "case.photo_upload", "case", case_id, case["station_id"], url)
    return {"case_id": case_id, "kind": kind, "url": url, "photo_url": url, "bytes": len(raw)}


@router.post("/cases/{case_id}/ack", response_model=CaseOut, tags=["应用层"])
def ack_case(request: Request, case_id: str, payload: AckRequest | None = None, actor: Actor = Depends(require_permission("/cases", "write"))) -> dict:
    ctx = ctx_of(request)
    try:
        out = ctx.pipeline.ack_case(case_id, payload.operator if payload else None,
                                    station_ids=actor.station_ids, role=actor.case_role)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(request, actor, "case.ack", "case", case_id, out["station_id"], (payload.operator if payload else "") or "")
    return out


@router.post("/cases/{case_id}/handle", tags=["应用层"])
def handle_case(request: Request, case_id: str, payload: HandleRequest, actor: Actor = Depends(require_permission("/cases", "write"))) -> dict:
    case = _require_case_in_scope(request, case_id, actor)
    ctx = ctx_of(request)
    photo_b64 = payload.photo_base64
    if payload.photo_url:
        # 直传链路: 只允许本工单目录下的文件, 防跨单贴图与路径遍历;
        # 字节读回给复检用 (VLM/再检测照旧吃 data-url), 但落库的 photo_after 只是 URL
        path = _case_photo_path(case_id, payload.photo_url)
        if path is None:
            raise HTTPException(status_code=400, detail="photo_url 无效：必须是本工单经 /photos 直传返回的地址")
        if path.stat().st_size > MAX_IMAGE_B64 * 3 // 4:
            raise HTTPException(status_code=413, detail="照片过大，请压缩后重传")
        mime = _PHOTO_TYPES[path.suffix.lower()]
        photo_b64 = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    elif not photo_b64:
        raise HTTPException(status_code=400, detail="处置回传必须携带现场照片（photo_base64 或 photo_url）")
    elif len(photo_b64) > MAX_IMAGE_B64:
        raise HTTPException(status_code=413, detail="照片过大，请压缩后重传")
    try:
        out = ctx.pipeline.handle_case(
            case_id,
            photo_b64=photo_b64,
            note=payload.note,
            operator=payload.operator,
            simulate_unresolved=payload.simulate_unresolved,
            photo_url=payload.photo_url,
            station_ids=actor.station_ids, role=actor.case_role,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(request, actor, "case.handle", "case", case_id, case["station_id"],
           payload.photo_url or "base64")
    return out


@router.post("/cases/{case_id}/escalate", response_model=CaseOut, tags=["应用层"])
def escalate_case(request: Request, case_id: str, payload: EscalateRequest | None = None, actor: Actor = Depends(require_permission("/cases", "write"))) -> dict:
    ctx = ctx_of(request)
    try:
        out = ctx.pipeline.manual_escalate(case_id, payload.reason if payload else "人工升级",
                                           station_ids=actor.station_ids, role=actor.case_role)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        # 终态/已到最高等级: 与 ack/handle 一致用 409 表达状态冲突
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(request, actor, "case.escalate", "case", case_id, out["station_id"],
           payload.reason if payload else "人工升级")
    return out


@router.get("/tasks", tags=["应用层（小程序）"])
def role_tasks(request: Request, role: str = Query("cleaner"), actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    if role not in taxonomy.ROLES:
        raise HTTPException(status_code=400, detail=f"未知角色 {role}，可选 {sorted(taxonomy.ROLES)}")
    # 保洁员/网格员只能看自己的待办; 管理员与物业可指定角色
    role = actor.case_role or role
    ctx = ctx_of(request)
    rows = ctx.store.list_cases(
        status="open", role=role, limit=50, station_ids=actor.station_ids
    )
    return {
        "role": role,
        "role_name": taxonomy.ROLES[role]["name"],
        "count": len(rows),
        "tasks": rows,
    }


@router.get("/pushes", tags=["应用层"])
def pushes(request: Request, limit: int = Query(50, ge=1, le=200), case_id: str | None = None, actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    if case_id:
        _require_case_in_scope(request, case_id, actor)
    return {
        "pushes": ctx_of(request).store.list_pushes(
            limit=limit, case_id=case_id, station_ids=actor.station_ids, case_role=actor.case_role
        )
    }


@router.post("/push/ack", tags=["应用层"])
def push_ack(request: Request, payload: PushAckRequest, actor: Actor = Depends(require_permission("/pushes", "write"))) -> dict:
    """外部通道回执: 企微/短信网关送达后回调, 回写 status/detail/acked_at.

    权限走 /pushes write -- 生产环境应给通道系统配专用服务账号 (admin 角色策略).
    """
    store = ctx_of(request).store
    push = store.get_push(payload.push_id)
    if push is None:
        raise HTTPException(status_code=404, detail="推送记录不存在")
    case = store.get_case(push["case_id"])
    if case is None or case["station_id"] not in actor.station_ids:
        raise HTTPException(status_code=404, detail="推送记录不存在或无权限")
    if not store.ack_push(payload.push_id, payload.status, payload.detail):
        raise HTTPException(status_code=409, detail="该推送已有回执，不允许重复回写")
    _audit(request, actor, "push.ack", "push", str(payload.push_id), case["station_id"], payload.status)
    return store.get_push(payload.push_id)


@router.get("/audit/logs", tags=["应用层"])
def audit_logs(request: Request, limit: int = Query(100, ge=1, le=500), actor: Actor = Depends(require_permission("/audit", "read"))) -> dict:
    """操作审计: 谁, 何时, 对哪个对象, 做了什么 (站点写操作/工单流转/账号管理)."""
    return {
        "logs": ctx_of(request).store.list_audit(
            limit=limit, station_ids=actor.station_ids, community_id=actor.community_id
        )
    }


# --------------------------------------------------------------------------- #
# 调度层
# --------------------------------------------------------------------------- #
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
    stations = [s for s in ctx.store.list_stations(actor.station_ids) if not s.disabled]
    history = ctx.store.fill_samples_by_station([s.id for s in stations], limit)
    for station in stations:
        series.append(
            {
                "station_id": station.id,
                "station_name": station.name,
                "samples": [
                    {"t": t.strftime("%H:%M:%S"), "v": round(v, 3)} for t, v in history[station.id]
                ],
            }
        )
    return {"series": series}


# --------------------------------------------------------------------------- #
# 总览 / 指标 / 演示
# --------------------------------------------------------------------------- #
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
