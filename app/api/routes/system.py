"""系统域: 健康/认证/用户/元信息."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.auth import (
    Actor,
    User,
    create_community_user,
    current_user_optional,
    get_jwt_strategy,
    list_community_users,
    require_permission,
    update_community_user,
)
from app.api.routes.common import (
    _audit,
    ctx_of,
)
from app.api.schemas import (
    UserCreateRequest,
    UserOut,
    UserUpdateRequest,
)
from app.core import taxonomy
from app.core.config import settings
from app.pipeline import taxonomy_payload

router = APIRouter()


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
