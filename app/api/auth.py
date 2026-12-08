"""认证与授权: fastapi-users(JWT 登录/用户管理)+ Casbin(角色-资源-动作策略).

分工:
- **fastapi-users** 管"你是谁": 用户表, 密码哈希 (argon2), JWT 签发与校验, `/auth/jwt/login`.
- **Casbin** 管"你能调哪个接口": `app/security/model.conf` + `policy.csv`, 按 角色 × 社区 × 资源 × 动作 判定.
- **user_stations** 管"你能看哪些数据行": SQL 里强制 `station_id IN (...)`, 不靠前端传参.

`AUTH_ENABLED=0`(默认) 时进入开发态: 所有请求按 admin 放行, 方便本地演示;
`AUTH_ENABLED=1` 时打开真实隔离, 未登录 401, 越权 403, 跨站/跨社区数据查不到.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin, schemas
from fastapi_users.authentication import (
    AuthenticationBackend,
    BearerTransport,
    JWTStrategy,
)
from fastapi_users.db import SQLAlchemyBaseUserTableUUID, SQLAlchemyUserDatabase
from sqlalchemy import ForeignKey, String, delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core import taxonomy
from app.core.config import settings

SECURITY_DIR = Path(__file__).resolve().parent.parent / "security"
MODEL_PATH = SECURITY_DIR / "model.conf"
POLICY_PATH = SECURITY_DIR / "policy.csv"

# 站点资源目前只归属一个默认社区 (stations 表没有 community 字段),
DEFAULT_COMMUNITY = "C-001"


# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
class Base(DeclarativeBase):
    pass


class User(SQLAlchemyBaseUserTableUUID, Base):
    __tablename__ = "users"

    role: Mapped[str] = mapped_column(String(20), default="cleaner")
    community_id: Mapped[str] = mapped_column(String(20), default="C-001")
    display_name: Mapped[str] = mapped_column(String(40), default="")


class UserStation(Base):
    __tablename__ = "user_stations"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    station_id: Mapped[str] = mapped_column(String(20), primary_key=True)


_engine: Any = None
_SessionLocal: async_sessionmaker[AsyncSession] | None = None
_enforcer: Any = None
_password_helper: Any = None
_auth_ready = False
_auth_init_lock: Any = None


def _get_password_helper() -> Any:
    global _password_helper
    if _password_helper is None:
        from fastapi_users.password import PasswordHelper

        _password_helper = PasswordHelper()
    return _password_helper


def _ensure_engine() -> async_sessionmaker[AsyncSession]:
    global _engine, _SessionLocal
    if _SessionLocal is None:
        settings.auth_db_path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_async_engine(
            f"sqlite+aiosqlite:///{settings.auth_db_path.as_posix()}",
            future=True,
        )
        _SessionLocal = async_sessionmaker(_engine, expire_on_commit=False)
    return _SessionLocal


async def create_tables() -> None:
    _ensure_engine()
    assert _engine is not None
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_session():
    if settings.auth_enabled:
        await init_auth()
    session_factory = _ensure_engine()
    async with session_factory() as session:
        yield session


async def get_user_db(session: AsyncSession = Depends(get_session)):
    yield SQLAlchemyUserDatabase(session, User)


# --------------------------------------------------------------------------- #
# 用户管理 + JWT
# --------------------------------------------------------------------------- #
class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    reset_password_token_secret = settings.jwt_secret
    verification_token_secret = settings.jwt_secret

    async def on_after_register(self, user: User, request: Any = None) -> None:  # pragma: no cover
        return None


async def get_user_manager(user_db: SQLAlchemyUserDatabase = Depends(get_user_db)):
    yield UserManager(user_db)


class UserRead(schemas.BaseUser[uuid.UUID]):
    role: str = "cleaner"
    community_id: str = "C-001"
    display_name: str = ""


class UserUpdate(schemas.BaseUserUpdate):
    role: str | None = None
    display_name: str | None = None


UserPublic = UserRead

bearer_transport = BearerTransport(tokenUrl="/api/v1/auth/jwt/login")


def get_jwt_strategy() -> JWTStrategy:
    return JWTStrategy(secret=settings.jwt_secret, lifetime_seconds=settings.jwt_lifetime_seconds)


auth_backend = AuthenticationBackend(
    name="jwt",
    transport=bearer_transport,
    get_strategy=get_jwt_strategy,
)

fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [auth_backend])
current_user_optional = fastapi_users.current_user(optional=True, active=True)


# --------------------------------------------------------------------------- #
# Casbin
# --------------------------------------------------------------------------- #
def get_enforcer() -> Any:
    global _enforcer
    if _enforcer is None:
        import casbin

        _enforcer = casbin.Enforcer(str(MODEL_PATH), str(POLICY_PATH))
    return _enforcer


def reload_policy() -> None:
    global _enforcer
    _enforcer = None
    get_enforcer()


# --------------------------------------------------------------------------- #
# 当前操作者与数据范围
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Actor:
    id: str
    name: str
    role: str
    community_id: str
    station_ids: list[str]
    is_dev: bool = False

    @property
    def case_role(self) -> str | None:
        """一线角色只能访问派给本角色的工单；社区级角色仅按站点收窄。"""
        return self.role if not self.is_dev and self.role in ("cleaner", "grid") else None


def _dev_actor(request: Request | None = None) -> Actor:
    stations: list[str] = []
    if request is not None:
        ctx = getattr(request.app.state, "ctx", None)
        if ctx is not None:
            stations = [s.id for s in ctx.store.list_stations()]
    return Actor(id="dev", name="开发态", role="admin", community_id="C-001", station_ids=stations, is_dev=True)


async def _stations_of(user: User, request: Request) -> list[str]:
    """行级数据范围:

 - admin / property 是社区级角色, 可见本社区全部站点 (物业要统筹整个社区);
 - cleaner / grid 按 user_stations 绑定收窄;
 - 站点只归属默认社区, 其他社区账号一律看不到 (跨社区隔离).
 """
    ctx = getattr(request.app.state, "ctx", None)
    community_stations: list[str] = [s.id for s in ctx.store.list_stations()] if ctx is not None else []
    if user.community_id != DEFAULT_COMMUNITY:
        return []
    if user.role in ("admin", "property"):
        return community_stations
    session_factory = _ensure_engine()
    async with session_factory() as session:
        rows = await session.execute(
            select(UserStation.station_id).where(UserStation.user_id == user.id)
        )
    bound = {row[0] for row in rows}
    return [sid for sid in community_stations if sid in bound]


async def _actor_of(user: User, request: Request) -> Actor:
    return Actor(
        id=str(user.id),
        name=user.display_name or user.email,
        role=user.role,
        community_id=user.community_id,
        station_ids=await _stations_of(user, request),
    )


def require_permission(obj: str, act: str):
    """路由依赖: 未登录 401 / 越权 403, 并返回带数据范围的操作者.

 鉴权交给 fastapi-users 的 `current_user` 依赖 (JWT 解析, 过期, 禁用用户都由它处理),
 这里只做 Casbin 过滤与数据范围装载.
 """

    async def dependency(request: Request, user: User | None = Depends(current_user_optional)) -> Actor:
        if not settings.auth_enabled:
            return _dev_actor(request)
        await init_auth()
        if user is None:
            raise HTTPException(status_code=401, detail="未登录或登录态已失效")
        actor = await _actor_of(user, request)
        if not get_enforcer().enforce(actor.role, actor.community_id, obj, act):
            raise HTTPException(
                status_code=403,
                detail=f"当前角色 {actor.role} 无权访问 {obj}:{act}",
            )
        return actor

    return dependency


def station_in_scope(actor: Actor, station_id: str) -> bool:
    return station_id in actor.station_ids


def require_station(actor: Actor, station_id: str) -> None:
    if not station_in_scope(actor, station_id):
        raise HTTPException(status_code=404, detail="站点不存在或无权限")


# --------------------------------------------------------------------------- #
# 初始化与种子账号
# --------------------------------------------------------------------------- #
SEED_USERS: tuple[dict[str, Any], ...] = (
    {
        "email": "admin@demo.local", "password": "Admin@12345", "role": "admin",
        "display_name": "管理员", "stations": [], "superuser": True,
    },
    {
        "email": "property@demo.local", "password": "Property@123", "role": "property",
        "display_name": "物业-王主管", "stations": [], "superuser": False,
    },
    {
        "email": "cleaner@demo.local", "password": "Cleaner@123", "role": "cleaner",
        "display_name": "保洁-张师傅", "stations": ["ST-A", "ST-B"], "superuser": False,
    },
    {
        "email": "grid@demo.local", "password": "Grid@123", "role": "grid",
        "display_name": "网格-李社区", "stations": ["ST-C", "ST-D"], "superuser": False,
    },
    {
        "email": "other-community@demo.local", "password": "Other@123", "role": "property",
        "display_name": "B 社区物业", "stations": [], "superuser": False, "community": "C-002",
    },
)


async def seed_users() -> None:
    session_factory = _ensure_engine()
    async with session_factory() as session:
        existing = {row[0] for row in await session.execute(select(User.email))}
        for spec in SEED_USERS:
            if spec["email"] in existing:
                continue
            user = User(
                email=spec["email"],
                hashed_password=_get_password_helper().hash(spec["password"]),
                is_active=True,
                is_verified=True,
                is_superuser=bool(spec.get("superuser")),
                role=spec["role"],
                community_id=spec.get("community", "C-001"),
                display_name=spec["display_name"],
            )
            session.add(user)
            await session.flush()
            for station_id in spec["stations"]:
                session.add(UserStation(user_id=user.id, station_id=station_id))
        await session.commit()


async def init_auth() -> None:
    """幂等初始化: 认证默认关闭时跳过启动成本; 首次真正需要鉴权时补做。"""
    global _auth_ready, _auth_init_lock
    if _auth_ready:
        return
    if _auth_init_lock is None:
        import asyncio

        _auth_init_lock = asyncio.Lock()
    async with _auth_init_lock:
        if _auth_ready:
            return
        await create_tables()
        get_enforcer()
        await seed_users()
        _auth_ready = True
        if settings.auth_enabled and settings.jwt_secret == "huitong-dev-secret-change-me-in-prod":
            # 默认密钥意味着任何人都能伪造 JWT, 认证形同虚设; 启用认证时大声提醒
            logging.getLogger(__name__).warning(
                "AUTH_ENABLED=1 但 JWT_SECRET 仍是开发默认值, 请通过环境变量更换后再上线"
            )


# --------------------------------------------------------------------------- #
# 账号管理 (/users 接口): 查询与写入一律按操作者社区收窄,
# --------------------------------------------------------------------------- #
def user_public(user: User, station_ids: list[str]) -> dict[str, Any]:
    """对外用户对象: 只放安全字段, hashed_password 等内部列永远不出这个函数."""
    return {
        "id": str(user.id),
        "email": user.email,
        "role": user.role,
        "role_name": taxonomy.ROLES.get(user.role, {}).get("name", user.role),
        "community_id": user.community_id,
        "display_name": user.display_name,
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
        "station_ids": station_ids,
    }


async def _user_station_ids(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    rows = await session.execute(
        select(UserStation.station_id).where(UserStation.user_id == user_id).order_by(UserStation.station_id)
    )
    return [row[0] for row in rows]


async def list_community_users(community_id: str) -> list[dict[str, Any]]:
    session_factory = _ensure_engine()
    async with session_factory() as session:
        users = (
            await session.execute(
                select(User).where(User.community_id == community_id).order_by(User.email)
            )
        ).scalars().all()
        bindings: dict[uuid.UUID, list[str]] = {u.id: [] for u in users}
        if users:
            rows = await session.execute(
                select(UserStation.user_id, UserStation.station_id).where(
                    UserStation.user_id.in_([u.id for u in users])
                )
            )
            for uid, sid in rows:
                bindings[uid].append(sid)
    return [user_public(u, sorted(bindings[u.id])) for u in users]


async def create_community_user(
    *, email: str, password: str, role: str, display_name: str,
    community_id: str, station_ids: list[str],
) -> dict[str, Any]:
    """创建账号; 邮箱重复抛 ValueError(路由层映射 409).

 community_id 由路由层强制传操作者的社区 -- 接口层不接受跨社区开户请求体字段.
 """
    session_factory = _ensure_engine()
    async with session_factory() as session:
        exists = await session.execute(select(User.id).where(User.email == email))
        if exists.first() is not None:
            raise ValueError("该邮箱已被注册")
        user = User(
            email=email,
            hashed_password=_get_password_helper().hash(password),
            is_active=True,
            is_verified=True,
            is_superuser=False,
            role=role,
            community_id=community_id,
            display_name=display_name,
        )
        session.add(user)
        await session.flush()
        for sid in station_ids:
            session.add(UserStation(user_id=user.id, station_id=sid))
        await session.commit()
        return user_public(user, sorted(station_ids))


async def update_community_user(
    user_id: str,
    community_id: str,
    *,
    role: str | None = None,
    display_name: str | None = None,
    station_ids: list[str] | None = None,
    is_active: bool | None = None,
    password: str | None = None,
) -> dict[str, Any] | None:
    """更新账号; 用户不存在或属于其他社区返回 None(路由层按 404, 不泄露存在性)."""
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        return None
    session_factory = _ensure_engine()
    async with session_factory() as session:
        user = await session.get(User, uid)
        if user is None or user.community_id != community_id:
            return None
        if role is not None:
            user.role = role
        if display_name is not None:
            user.display_name = display_name
        if is_active is not None:
            user.is_active = is_active
        if password:
            user.hashed_password = _get_password_helper().hash(password)
        if station_ids is not None:
            # 绑定是整组替换而非增量合并: PATCH 语义里给什么就是什么,
            await session.execute(delete(UserStation).where(UserStation.user_id == uid))
            for sid in station_ids:
                session.add(UserStation(user_id=uid, station_id=sid))
        await session.commit()
        return user_public(user, await _user_station_ids(session, uid))
