"""接口契约（等同于 Java 的 interface）。

七个可替换的实现点，全部用 typing.Protocol 声明，实现类在各自模块里：

    Detector            边缘检测适配器      -> edge.SimulatedDetector / edge_onnx.HybridDetector(onnx+twin+http)
    Reviewer            智能层 VLM 二次研判 -> review.MockVlmReviewer / review.LlmReviewer / ecoscout_agent.EcoscoutAgentReviewer
    PushChannel         分级推送通道        -> ops.InAppChannel / ops.AppriseChannel
    DispositionVerifier 处置回执核销        -> ops.ReDetectVerifier / ecoscout_agent.ChainedVerifier
    Forecaster          满溢趋势预测        -> forecast.EmaForecaster
    RoutePlanner        清运路线规划        -> forecast.OrtoolsRoutePlanner
    FrameSource         感知层取帧          -> sim.StationSimulator / perception.rtsp.StreamWorker

替换真实模型只需实现 Detector.detect()，上层状态机、研判、工单、调度完全不用改。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


# --------------------------------------------------------------------------- #
# 领域对象（跨层传递的结构体）
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Station:
    id: str
    code: str
    name: str
    address: str
    lat: float
    lng: float
    camera: str
    edge_device: str
    online: bool
    fill_ratio: float
    phase: str = "day"
    cleaner: str = "保洁-张师傅"
    grid_member: str = "网格-李社区"
    property_owner: str = "物业-王主管"
    rtsp_url: str | None = None
    last_seen: datetime | None = None
    # 软停用：DELETE /stations/{id} 只置位不删行，保留工单/帧历史，可 PATCH 恢复
    disabled: bool = False


@dataclass(slots=True)
class Detection:
    """边缘模型输出的单条结构化检测结果。"""

    class_key: str
    confidence: float
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    model: str = "yolov8n-int8"
    latency_ms: float = 0.0
    # 跟踪 ID（由 app/tracker.py 复用 Ecoscout TrackEngine 分配）
    track_id: int | None = None
    # 桶体属性（仅 class_key="bin" 时有值）：由 ResNet18 颜色分类补全
    bin_color: str | None = None
    bin_type: str | None = None
    bin_type_name: str | None = None
    # 事件关联到的最近桶体（overflow/litter 用，对齐 Ecoscout detection_service 的 related_bin）
    related_bin_type: str | None = None
    related_bin_type_name: str | None = None


@dataclass(slots=True)
class FramePacket:
    """感知层送入边缘层的一帧画面及其站点上下文。"""

    station_id: str
    ts: datetime
    frame_id: str = ""
    width: int = 1280
    height: int = 720
    fill_ratio: float | None = None
    phase: str = "day"
    source: str = "camera"  # camera | upload | replay
    image_b64: str | None = None
    forced_events: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class EdgeResult:
    """边缘层一次推理的完整结果（检测 + 时延 + 帧号）。"""

    station_id: str
    frame_id: str
    ts: datetime
    detections: list[Detection]
    infer_ms: float
    model: str
    cached: bool = False

    @property
    def event_keys(self) -> list[str]:
        return sorted({d.class_key for d in self.detections})


@dataclass(slots=True)
class RuleDecision:
    """规则引擎对一帧的判定结果。"""

    action: str  # none | open | sustain | close
    event_type: str | None = None
    hits: int = 0
    avg_confidence: float = 0.0
    duration_seconds: float = 0.0
    reason: str = ""


@dataclass(slots=True)
class RuleContext:
    """规则引擎需要的站点级上下文。"""

    station_id: str
    station_name: str
    ts: datetime
    phase: str = "day"
    lat: float = 0.0
    lng: float = 0.0


# --------------------------------------------------------------------------- #
# 智能层：VLM 研判
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class ReviewRequest:
    case_id: str
    station_id: str
    station_name: str
    event_type: str
    level_hint: str
    started_at: datetime
    duration_seconds: float
    hit_frames: int
    avg_confidence: float
    recent_same_type_cases: int
    phase: str = "day"
    station_fill_ratio: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ReviewVerdict:
    decision: str  # confirm | suppress | merge
    level: str
    false_positive_risk: float
    suggestion: str
    workorder_title: str
    workorder_body: str
    reason: str
    model: str = "vlm-mock-1.0"
    latency_ms: float = 0.0
    merged_into: str | None = None
    # —— VLM 的三段业务价值（申报表：语义聚合 / 等级评定 / 面向角色的提示语）——
    incident_category: str = ""  # 语义归类，如「站点满溢外溢」
    summary: str = ""  # 一句话总结（进工单、日报、大屏）
    notifications: dict[str, str] = field(default_factory=dict)  # role -> 分角色推送文案


@runtime_checkable
class Reviewer(Protocol):
    name: str

    def review(self, request: ReviewRequest) -> ReviewVerdict: ...


# --------------------------------------------------------------------------- #
# 应用层：推送与核销
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class PushMessage:
    case_id: str
    station_name: str
    event_type: str
    event_name: str
    level: str
    role: str
    recipient: str
    title: str
    body: str
    channel: str = "inapp"
    urgent: bool = False


@dataclass(slots=True)
class PushReceipt:
    ok: bool
    channel: str
    detail: str = ""
    latency_ms: float = 0.0


@runtime_checkable
class PushChannel(Protocol):
    name: str

    def send(self, message: PushMessage) -> PushReceipt: ...


@dataclass(slots=True)
class VerifyRequest:
    case_id: str
    station_id: str
    event_type: str
    after_frame: FramePacket
    photo_b64: str | None = None
    note: str = ""
    station_name: str = ""


@dataclass(slots=True)
class VerifyOutcome:
    passed: bool
    score: float
    reason: str
    checker: str = "re-detect-v1"
    remaining: list[Detection] = field(default_factory=list)


@runtime_checkable
class DispositionVerifier(Protocol):
    name: str

    def verify(self, request: VerifyRequest) -> VerifyOutcome: ...


# --------------------------------------------------------------------------- #
# 调度层
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class FillSample:
    ts: datetime
    fill_ratio: float


@dataclass(slots=True)
class FillPrediction:
    station_id: str
    station_name: str
    current_fill: float
    slope_per_hour: float
    eta_minutes: float | None
    predicted_full_at: datetime | None
    confidence: float
    method: str = "ema+linear"


@dataclass(slots=True)
class RouteStop:
    order: int
    station_id: str
    station_name: str
    eta_minutes: float
    predicted_full_at: datetime | None
    distance_km: float
    urgency: float


@dataclass(slots=True)
class RoutePlan:
    created_at: datetime
    stops: list[RouteStop]
    total_distance_km: float
    estimated_minutes: float
    baseline_minutes: float
    saved_minutes: float
    note: str = ""


@runtime_checkable
class Forecaster(Protocol):
    name: str

    def predict(self, station: Station, samples: list[FillSample]) -> FillPrediction: ...


@runtime_checkable
class RoutePlanner(Protocol):
    name: str

    def plan(self, predictions: list[FillPrediction], stations: dict[str, Station]) -> RoutePlan: ...


# --------------------------------------------------------------------------- #
# 感知层
# --------------------------------------------------------------------------- #
@runtime_checkable
class FrameSource(Protocol):
    name: str

    def stations(self) -> list[Station]: ...

    def next_frame(self, station_id: str) -> FramePacket: ...


# --------------------------------------------------------------------------- #
# 边缘层
# --------------------------------------------------------------------------- #
@runtime_checkable
class Detector(Protocol):
    name: str

    def detect(self, frame: FramePacket) -> list[Detection]: ...
