"""API 数据契约 (Pydantic v2).

请求体全部强类型校验; 响应以 dict 返回但字段名与 README 中的接口表一致,
OpenAPI 文档在 /docs 可直接对照.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.core import taxonomy


class StationCreate(BaseModel):
    name: str = Field(..., max_length=40, description="站点名称")
    address: str = Field("", max_length=80)
    lat: float = 23.41
    lng: float = 113.73
    camera: str = Field("RTSP-IPC-NEW", description="摄像头编号/RTSP 地址")
    edge_device: str = Field("树莓派 4B", description="边缘计算设备")
    cleaner: str = "保洁-张师傅"
    grid_member: str = "网格-李社区"
    property_owner: str = "物业-王主管"
    fill_ratio: float = Field(0.2, ge=0.0, le=1.0)


class FillCalibrateRequest(BaseModel):
    """人工满溢度校准: 传感器/人工读数写回负荷率, 采样记 source='manual'."""
    fill_ratio: float = Field(..., ge=0.0, le=1.0)
    note: str = Field("", max_length=100)


class StationUpdate(BaseModel):
    """PATCH /stations/{id}: 只给 None 哨兵的字段不参与更新 (与 create 的全字段必填分开)."""

    name: str | None = Field(None, max_length=40)
    address: str | None = Field(None, max_length=80)
    lat: float | None = Field(None, ge=-90.0, le=90.0)
    lng: float | None = Field(None, ge=-180.0, le=180.0)
    camera: str | None = Field(None, max_length=80)
    edge_device: str | None = Field(None, max_length=80)
    cleaner: str | None = Field(None, max_length=40)
    grid_member: str | None = Field(None, max_length=40)
    property_owner: str | None = Field(None, max_length=40)
    rtsp_url: str | None = Field(None, description="拉流地址；传空字符串清除")
    disabled: bool | None = Field(None, description="停用/恢复站点（DELETE 的软删除也是置这个位）")


class FrameIngestRequest(BaseModel):
    station_id: str
    image_base64: str | None = Field(None, description="可选：Data URL 或裸 base64（演示不解析像素）")
    fill_ratio: float | None = Field(None, ge=0.0, le=1.0, description="覆盖站点负荷率")
    phase: Literal["day", "night", "rain"] | None = None
    forced_events: list[str] = Field(default_factory=list, description="剧本注入：强制命中的事件类型")
    forced_confidence: float | None = Field(None, ge=0.0, le=1.0)

    @field_validator("forced_events")
    @classmethod
    def _valid_events(cls, value: list[str]) -> list[str]:
        for key in value:
            if key not in taxonomy.EVENT_SPECS:
                raise ValueError(f"未知事件类型 {key}，可选：{sorted(taxonomy.EVENT_SPECS)}")
        return value


class HandleRequest(BaseModel):
    photo_base64: str | None = Field(None, description="处置回传照片（Data URL 或裸 base64）；与 photo_url 二选一")
    photo_url: str | None = Field(
        None,
        description="先经 POST /cases/{id}/photos 直传拿到的 URL（/uploads/cases/...）；传它则 photo_after 只存 URL，base64 不进库",
    )
    note: str = Field("", max_length=200, description="处置说明")
    operator: str | None = None
    simulate_unresolved: bool = Field(
        False, description="演示开关：模拟“到场但未整改”，用于展示复检不通过、回退整改分支"
    )


class AckRequest(BaseModel):
    operator: str | None = None


class EscalateRequest(BaseModel):
    reason: str = "人工升级"


class PushAckRequest(BaseModel):
    """外部通道回执: 企微/短信网关送达后回调 /push/ack 回写台账."""
    push_id: int
    status: Literal["delivered", "failed", "read"]
    detail: str = Field("", max_length=200)


class StationOut(BaseModel):
    id: str
    code: str
    name: str
    address: str
    lat: float = 0.0
    lng: float = 0.0
    camera: str
    edge_device: str
    online: bool
    fill_ratio: float
    phase: str
    cleaner: str
    grid_member: str
    property_owner: str
    eta_minutes: float | None = None
    rtsp_url: str | None = None
    open_cases: int = 0
    disabled: bool = False


class CaseOut(BaseModel):
    model_config = {"extra": "allow"}

    id: str
    station_id: str
    station_name: str
    event_type: str
    event_name: str
    level: str
    level_name: str
    status: str
    status_name: str
    title: str
    role: str | None = None
    role_name: str | None = None
    assignee: str | None = None
    hit_frames: int = 0
    avg_confidence: float = 0.0
    duplicate_count: int = 0
    created_at: str
    pushed_at: str | None = None
    verified_at: str | None = None
    escalation_due_at: str | None = None
    verdict: dict[str, Any] | None = None
    verify: dict[str, Any] | None = None


class CaseDetailOut(CaseOut):
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    pushes: list[dict[str, Any]] = Field(default_factory=list)


class ScenarioOut(BaseModel):
    scenario: str
    title: str
    steps: list[str]
    case_ids: list[str]
    detail: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# 账号管理 (/users, admin 专属): 密码哈希等内部字段永不进响应模型
# --------------------------------------------------------------------------- #
def _valid_role(role: str) -> str:
    if role not in taxonomy.ROLES:
        raise ValueError(f"未知角色 {role}，可选：{sorted(taxonomy.ROLES)}")
    return role


class UserCreateRequest(BaseModel):
    # 不用 EmailStr: email-validator 把.local 当保留域名拒收, 而演示账号约定就是 *@demo.local;
    # 这里只做结构 sanity check(非空 + 含 @), 语义校验交给 fastapi-users 的登录侧
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+$", max_length=120)
    password: str = Field(..., min_length=8, max_length=64)
    role: str = "cleaner"
    display_name: str = Field("", max_length=40)
    station_ids: list[str] = Field(default_factory=list, description="cleaner/grid 的行级数据范围；admin/property 为社区级，绑定无作用")

    _check_role = field_validator("role")(_valid_role)


class UserUpdateRequest(BaseModel):
    role: str | None = None
    display_name: str | None = Field(None, max_length=40)
    station_ids: list[str] | None = None
    is_active: bool | None = Field(None, description="停用账号：已签发 JWT 立即失效（active=True 依赖会拒收）")
    password: str | None = Field(None, min_length=8, max_length=64, description="管理员重置密码")

    _check_role = field_validator("role")(_valid_role)


class UserOut(BaseModel):
    id: str
    email: str
    role: str
    role_name: str
    community_id: str
    display_name: str
    is_active: bool
    is_superuser: bool
    station_ids: list[str] = Field(default_factory=list)
