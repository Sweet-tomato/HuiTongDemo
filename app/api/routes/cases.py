"""应用层：工单台账、任务、推送回执、审计日志（原 api.py 522-735 行）。"""
from __future__ import annotations

import base64
import csv
import io
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response

from app.api.auth import Actor, require_permission
from app.api.deps import (
    MAX_IMAGE_B64,
    _PHOTO_EXTS,
    _audit,
    _case_photo_path,
    _csv_safe,
    _require_case_in_scope,
    ctx_of,
)
from app.api.schemas import AckRequest, CaseDetailOut, CaseOut, EscalateRequest, HandleRequest, PushAckRequest
from app.core import taxonomy
from app.core.config import settings

router = APIRouter()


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
    # 非管理员只能看"派给自己角色"的工单; 数据行范围由 station_ids 强制收窄
    scoped_role = role
    if not actor.is_dev and actor.role in ("cleaner", "grid"):
        scoped_role = actor.role
    rows = ctx.store.list_cases(
        status=None if status in (None, "", "all") else status,
        station_id=station_id,
        event_type=event_type,
        role=scoped_role,
        limit=limit,
        station_ids=actor.station_ids,
    )
    return {"total": len(rows), "cases": rows}


@router.get("/cases/export", tags=["应用层"])
def export_cases(request: Request, limit: int = Query(2000, ge=1, le=10000), actor: Actor = Depends(require_permission("/cases", "read"))) -> Response:
    """台账导出 CSV (物业月度考核用): UTF-8 BOM 头让 Excel 直接识别中文;
    行级范围与 /cases 列表同口径, 照片等大字段不进导出."""
    rows = ctx_of(request).store.list_cases(limit=limit, station_ids=actor.station_ids)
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
    _require_case_in_scope(request, case_id, actor)
    ctx = ctx_of(request)
    case = ctx.store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="工单不存在")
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
    if suffix not in _PHOTO_EXTS or not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="仅接受 jpg/jpeg/png/webp 图片")
    raw = await file.read()
    if len(raw) > MAX_IMAGE_B64 * 3 // 4:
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
    case = _require_case_in_scope(request, case_id, actor)
    ctx = ctx_of(request)
    try:
        out = ctx.pipeline.ack_case(case_id, (payload.operator if payload else None))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(request, actor, "case.ack", "case", case_id, case["station_id"], (payload.operator if payload else "") or "")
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
        photo_b64 = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()
    if not photo_b64:
        raise HTTPException(status_code=400, detail="处置回传必须携带现场照片（photo_base64 或 photo_url）")
    if len(photo_b64) > MAX_IMAGE_B64:
        raise HTTPException(status_code=413, detail="照片过大，请压缩后重传")
    try:
        out = ctx.pipeline.handle_case(
            case_id,
            photo_b64=photo_b64,
            note=payload.note,
            operator=payload.operator,
            simulate_unresolved=payload.simulate_unresolved,
            photo_url=payload.photo_url,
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
    case = _require_case_in_scope(request, case_id, actor)
    ctx = ctx_of(request)
    try:
        out = ctx.pipeline.manual_escalate(case_id, payload.reason if payload else "人工升级")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        # 终态/已到最高等级: 与 ack/handle 一致用 409 表达状态冲突
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(request, actor, "case.escalate", "case", case_id, case["station_id"],
           payload.reason if payload else "人工升级")
    return out


@router.get("/tasks", tags=["应用层（小程序）"])
def role_tasks(request: Request, role: str = Query("cleaner"), actor: Actor = Depends(require_permission("/cases", "read"))) -> dict:
    if role not in taxonomy.ROLES:
        raise HTTPException(status_code=400, detail=f"未知角色 {role}，可选 {sorted(taxonomy.ROLES)}")
    # 保洁员/网格员只能看自己的待办; 管理员与物业可指定角色
    if not actor.is_dev and actor.role in ("cleaner", "grid"):
        role = actor.role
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
            limit=limit, case_id=case_id, station_ids=None if case_id else actor.station_ids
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
    if push["acked_at"]:
        raise HTTPException(status_code=409, detail="该推送已有回执，不允许重复回写")
    store.ack_push(payload.push_id, payload.status, payload.detail)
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
