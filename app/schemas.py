"""API 数据契约（Pydantic v2）。

请求体全部强类型校验；响应以 dict 返回但字段名与 README 中的接口表一致，
OpenAPI 文档在 /docs 可直接对照。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from . import taxonomy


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
    photo_base64: str | None = Field(None, description="处置回传照片（Data URL 或裸 base64），必填")
    note: str = Field("", max_length=200, description="处置说明")
    operator: str | None = None
    simulate_unresolved: bool = Field(
        False, description="演示开关：模拟“到场但未整改”，用于展示复检不通过、回退整改分支"
    )


class AckRequest(BaseModel):
    operator: str | None = None


class EscalateRequest(BaseModel):
    reason: str = "人工升级"


class StationOut(BaseModel):
    id: str
    code: str
    name: str
    address: str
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
