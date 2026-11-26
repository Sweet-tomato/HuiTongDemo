"""API 层共享 helper：从原 api.py 抽出，供各 routes 模块复用。

只放跨模块共用的上下文/权限/审计/校验函数，避免各路由模块互相 import。
"""
from __future__ import annotations

import base64
import re
from pathlib import Path

from fastapi import HTTPException, Request

from app.api.auth import Actor
from app.core.config import settings

# 入站图像体积上限 (base64 字符数): 与 /cases/{id}/handle 的照片上限保持一致
MAX_IMAGE_B64 = 8_000_000

_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_PHOTO_NAME = re.compile(r"[A-Za-z0-9._-]+")


def ctx_of(request: Request):
    return request.app.state.ctx


def _decode_image_bytes(raw: bytes):
    """把上传的 JPEG/PNG 直接解码成 BGR ndarray, 避免 base64 编码再解码的往返."""
    import cv2
    import numpy as np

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
    case = ctx_of(request).store.get_case(case_id)
    if case is None or case["station_id"] not in actor.station_ids:
        raise HTTPException(status_code=404, detail="工单不存在或无权限")
    return case


def _audit(request: Request, actor: Actor, action: str, target_type: str, target_id: str,
           station_id: str | None = None, detail: str = "") -> None:
    """操作审计埋点: 只在 mutating 接口成功路径上调用, 失败/越权不落审计."""
    ctx_of(request).store.add_audit(
        actor.id, actor.name, actor.role, action, target_type, target_id, station_id, detail,
        community_id=actor.community_id,
    )


def _station_in_scope(request: Request, station_id: str, actor: Actor) -> bool:
    """行级范围检查: 不存在或不在可见站点内都判 False(路由层 404, 不泄露存在性)."""
    station = ctx_of(request).store.get_station(station_id)
    return station is not None and station.id in actor.station_ids


def _station_payload(request: Request, station_id: str) -> dict | None:
    # stations_payload 内含预测+工单聚合, 调用方应先用 _station_in_scope 判过再取
    return next((s for s in ctx_of(request).pipeline.stations_payload() if s["id"] == station_id), None)


def _case_photo_path(case_id: str, url: str) -> Path | None:
    """/uploads/cases/{id}/{name} 反解为磁盘路径; 任何越界形态都返回 None."""
    prefix = f"/uploads/cases/{case_id}/"
    if not url.startswith(prefix):
        return None
    name = url[len(prefix):]
    if "/" in name or ".." in name or not _PHOTO_NAME.fullmatch(name):
        return None
    path = (settings.upload_dir / "cases" / case_id / name).resolve()
    base = (settings.upload_dir / "cases" / case_id).resolve()
    if path.parent != base or not path.is_file():
        return None
    return path


def _csv_safe(value: object) -> object:
    """防 CSV 公式注入: 以 = + - @ 制表符开头的单元格前置单引号 (Excel 口径)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t"):
        return "'" + value
    return value
