"""路由共享助手: 上下文/解码/权限收窄/审计/照片路径等."""
from __future__ import annotations
import base64
import re
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from app.core.config import settings
from app.api.auth import (    Actor,
)
from app.media.imageutil import probe_image_size

photo_router = APIRouter()

MAX_IMAGE_B64 = 8_000_000
_PHOTO_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_PHOTO_NAME = re.compile(r"[A-Za-z0-9._-]+")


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


def _station_in_scope(request: Request, station_id: str, actor: Actor) -> bool:
    """行级范围检查: 不存在或不在可见站点内都判 False(路由层 404, 不泄露存在性)."""
    station = ctx_of(request).store.get_station(station_id)
    return station is not None and station.id in actor.station_ids


def _station_payload(request: Request, station_id: str, case_role: str | None = None) -> dict:
    rows = ctx_of(request).pipeline.stations_payload(station_ids=[station_id], case_role=case_role)
    if not rows:
        raise HTTPException(status_code=404, detail="站点不存在或无权限")
    return rows[0]


def _csv_safe(value: object) -> object:
    """防 CSV 公式注入: 以 = + - @ 制表符开头的单元格前置单引号 (Excel 口径)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t"):
        return "'" + value
    return value


def _ledger_scope(actor: Actor, role: str | None) -> tuple[list[str], str | None]:
    if actor.case_role and role and role != actor.case_role:
        return [], actor.case_role
    return actor.station_ids, actor.case_role or role
