"""研判智能体 provider (本仓库自包含实现).

`get_judgment_provider()` 按 `AGENT_PROVIDER` 与 LLM 配置选路:
- `stub`(默认): 规则化 provider, 无外部依赖, 输出稳定可复现
- `openai`/`local`: OpenAI 兼容接口 (DeepSeek/Qwen/vLLM),
  review 走 JSON 结构化输出, verify_disposal 走 VLM 图文核验;
  任一路径异常都回落规则实现, 主链路不中断

provider 契约:
- `review(payload)` -> dict: severity/false_positive/assigned_role/summary/
  suggestion/incident_category/merge_with_previous/confidence/
  cleaner_message/property_message/grid_message
- `verify_disposal(payload)` -> dict: passed/reason/degraded(可选)
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from app.core.config import settings
logger = logging.getLogger(__name__)


class LlmBreaker:
    """轻量熔断器: 连续失败到阈值后直接走规则, 冷却期结束再放行一次试探.

    openai SDK 自带重试与 8s timeout, 模型不可用时每次研判都要等满才算失败;
    没有熔断就会出现"每帧都重试一遍再回落", 把规则研判的微秒级延迟拖成秒级.
    """

    def __init__(self, threshold: int, cooldown: float) -> None:
        self.threshold = max(1, threshold)
        self.cooldown = max(0.0, cooldown)
        self._lock = threading.Lock()
        self.failures = 0
        self.trips = 0
        self._opened_at = 0.0
        self.last_error: str | None = None

    @property
    def open(self) -> bool:
        return self.failures >= self.threshold

    @property
    def fused(self) -> bool:
        """熔断生效中: 请求会被直接跳过 (冷却期结束前)."""
        with self._lock:
            return self.open and (time.monotonic() - self._opened_at) < self.cooldown

    def allow(self) -> bool:
        """open 且未到冷却 => 拒绝; 冷却到期 => 放行一次试探 (失败会重新计时)."""
        with self._lock:
            if not self.open:
                return True
            return (time.monotonic() - self._opened_at) >= self.cooldown

    def ok(self) -> None:
        with self._lock:
            self.failures = 0
            self._opened_at = 0.0

    def fail(self, exc: BaseException) -> None:
        with self._lock:
            self.failures += 1
            self._opened_at = time.monotonic()
            self.last_error = f"{type(exc).__name__}: {exc}"
            if self.failures == self.threshold:
                self.trips += 1
                logger.warning(
                    "LLM 连续失败 %d 次, 熔断 %.0fs: %s",
                    self.failures, self.cooldown, self.last_error,
                )

    def note_failure(self, reason: str) -> None:
        """不抛异常但明确降级时记一次失败 (例如 VLM 返回 degraded)."""
        self.fail(RuntimeError(reason))

    def describe(self) -> dict[str, Any]:
        with self._lock:
            return {
                "failures": self.failures,
                "threshold": self.threshold,
                "open": self.failures >= self.threshold,
                "fused": self.failures >= self.threshold
                and (time.monotonic() - self._opened_at) < self.cooldown,
                "cooldown_seconds": self.cooldown,
                "trips": self.trips,
                "last_error": self.last_error,
            }


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

# 事件类型 -> 严重度 (critical/warning/info), 与 _LEVEL_TO_SEVERITY 配套使用
ALERT_SEVERITY_MAP: dict[str, str] = {
    "fire": "critical",
    "smoke": "critical",
    "overflow": "warning",
    "garbage": "warning",
    "litter": "warning",
    "mixed_waste": "warning",
    "dumping": "warning",
}
SEVERITY_ROLE_MAP: dict[str, str] = {
    "info": "cleaner",
    "warning": "cleaner",
    "critical": "grid",
}
_EVENT_CATEGORY: dict[str, str] = {
    "fire": "烟火隐患",
    "smoke": "烟火隐患",
    "overflow": "站点满溢外溢",
    "litter": "站点满溢外溢",
    "mixed_waste": "分类投放违规",
    "dumping": "违规投放行为",
}
_EVENT_FAMILY: dict[str, str] = {
    "overflow": "spill",
    "litter": "spill",
    "fire": "hazard",
    "smoke": "hazard",
    "mixed_waste": "conduct",
    "dumping": "conduct",
}
_OPEN_STATUSES = {"new", "pushed", "acked", "escalated", "rejected"}

_REVIEW_PROMPT = (
    "你是社区垃圾站点的告警研判智能体。输入是边缘检测器产生的结构化告警与该站点近期告警列表。"
    "请输出 JSON 研判：{\"severity\":\"critical|warning|info\",\"false_positive\":bool,"
    "\"assigned_role\":\"cleaner|property|grid\",\"incident_category\":\"...\","
    "\"summary\":\"一句话总结\",\"suggestion\":\"处置建议\",\"confidence\":0.0-1.0,"
    "\"merge_with_previous\":bool,"
    "\"cleaner_message\":\"...\",\"property_message\":\"...\",\"grid_message\":\"...\"}。"
    "规则：火/烟为 critical；满溢/落地垃圾为 warning；误报特征（低置信度、单帧闪现、桶面反光）"
    "置 false_positive=true；与同站点 5 分钟内未闭环的同族告警判 merge_with_previous=true；"
    "三条 *_message 分别面向保洁员/物业/网格员写差异化提示语。只输出 JSON。"
)

_VERIFY_PROMPT = (
    "你是垃圾站点工单核销的图文核验员。输入是处置照片与工单信息。"
    "请判断照片能否证明目标事件已被处置（现场已清理/无明火烟雾/桶位正常）。"
    "输出 JSON：{\"passed\":bool,\"reason\":\"一句话依据\"}。只输出 JSON。"
)


def _parse_json(content: str) -> dict[str, Any]:
    content = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(content)


class RuleProvider:
    """规则化研判: severity 映射 + 误报启发式 + 同族合并判定.

    name 保持 "stub": `Pipeline._build_reviewer` 的 auto 模式会据此跳过它,
    落回 LlmReviewer/MockVlmReviewer 那条独立研判链.
    """

    name = "stub"

    def review(self, payload: dict[str, Any]) -> dict[str, Any]:
        alerts = payload.get("alerts") or [{}]
        alert = alerts[0]
        event = str(alert.get("en") or "")
        confidence = _to_float(alert.get("confidence"), 0.5)
        severity = ALERT_SEVERITY_MAP.get(event, "info")

        # payload 不含 station_fill_ratio, 满溢的"低负荷矛盾"分支无法复刻, 只取置信度项;
        # 行为类事件 (litter/mixed_waste/dumping) Mock 不按置信度抑制, 保持一致
        false_positive = False
        if event in ("fire", "smoke"):
            false_positive = confidence < 0.62 or (
                _to_float(alert.get("hit_frames"), 0.0) <= settings.suppress_fire_min_hits
                and confidence < 0.75
                and _to_float(alert.get("duration_seconds"), 0.0) < 3
            )
        elif event == "overflow":
            false_positive = confidence < settings.suppress_min_confidence

        family = _EVENT_FAMILY.get(event)
        merge = any(
            str(a.get("status")) in _OPEN_STATUSES
            and _to_float(a.get("age_seconds")) <= 300
            and _EVENT_FAMILY.get(str(a.get("event_type") or "")) == family
            for a in (payload.get("recent_alerts") or [])
        )

        category = _EVENT_CATEGORY.get(event, "其他异常")
        station = str(alert.get("station_name") or payload.get("site_id") or "")
        summary = (
            f"{station}检测到{alert.get('class_name') or event}（{category}），"
            f"连续 {alert.get('hit_frames') or 0} 帧、置信度 {confidence:.2f}"
        )
        role = SEVERITY_ROLE_MAP.get(severity, "cleaner")
        return {
            "severity": severity,
            "false_positive": false_positive,
            "assigned_role": role,
            "incident_category": category,
            "summary": summary,
            "suggestion": "到场核实并按规范处置，完成后拍照回传核销",
            "confidence": confidence,
            "merge_with_previous": merge,
            "cleaner_message": f"【{category}】{station} 需到场处置并拍照回传。",
            "property_message": f"【{category}】{station} 告警，请核查现场并协调资源。",
            "grid_message": f"【{category}】{station} 告警，请结合投放时段开展引导与留证。",
        }

    def verify_disposal(self, payload: dict[str, Any]) -> dict[str, Any]:
        # 规则 provider 没有看图能力, 声明降级让上层回退复检检测
        return {"passed": False, "degraded": True, "reason": "stub 无 VLM 核验能力"}

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "vlm": False}


class OpenAIProvider:
    """OpenAI 兼容接口的研判 provider: review 结构化 JSON, verify 走 VLM."""

    name = "openai"

    def __init__(self) -> None:
        self._rule = RuleProvider()
        self._breaker = LlmBreaker(settings.llm_breaker_threshold, settings.llm_breaker_cooldown)
        self._client: Any = None
        self._client_lock = threading.Lock()

    @property
    def client(self) -> Any:
        """首次调用 LLM 时才创建 SDK client, 避免启动期加载 openai 依赖。"""
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    from openai import OpenAI

                    self._client = OpenAI(
                        base_url=settings.llm_base_url or "https://api.openai.com/v1",
                        api_key=settings.llm_api_key,
                        timeout=settings.llm_timeout,
                        max_retries=settings.llm_max_retries,
                    )
        return self._client

    def _chat(self, model: str, messages: list[dict[str, Any]]) -> str:
        # 熔断期间直接抛给上层的规则兜底, 不再付一次 timeout 的代价
        if not self._breaker.allow():
            raise RuntimeError("LLM 熔断中，跳过本次调用")
        try:
            resp = self.client.chat.completions.create(
                model=model,
                temperature=settings.llm_temperature,
                max_tokens=settings.llm_max_tokens,
                messages=messages,
            )
        except Exception as exc:
            self._breaker.fail(exc)
            raise
        self._breaker.ok()
        return resp.choices[0].message.content or ""

    def describe(self) -> dict[str, Any]:
        """/reviewer 与 /overview 用它暴露在线 LLM 的运行时健康度."""
        return {
            "name": self.name,
            "model": settings.llm_model,
            "vlm_model": settings.llm_vlm_model or settings.llm_model,
            "timeout_seconds": settings.llm_timeout,
            "max_retries": settings.llm_max_retries,
            "breaker": self._breaker.describe(),
        }

    def review(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            content = self._chat(
                settings.llm_model,
                [
                    {"role": "system", "content": _REVIEW_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
            )
            data = _parse_json(content)
            result = self._rule.review(payload)
            # 白名单钳制 + 以规则结果为兜底字段
            for key, allowed in (
                ("severity", {"critical", "warning", "info"}),
                ("assigned_role", {"cleaner", "property", "grid"}),
            ):
                value = str(data.get(key) or "").lower()
                if value in allowed:
                    result[key] = value
            for key in ("summary", "suggestion", "incident_category",
                        "cleaner_message", "property_message", "grid_message"):
                if str(data.get(key) or "").strip():
                    result[key] = str(data[key])
            for key in ("false_positive", "merge_with_previous"):
                if isinstance(data.get(key), bool):
                    result[key] = data[key]
            try:
                result["confidence"] = max(0.0, min(1.0, float(data.get("confidence"))))
            except (TypeError, ValueError):
                pass
            return result
        except Exception as exc:  # noqa: BLE001 - LLM 异常回落规则, 保证主链路不断
            logger.warning("LLM 研判失败, 回退规则实现: %s: %s", type(exc).__name__, exc, exc_info=True)
            return self._rule.review(payload)

    def verify_disposal(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            image = str(payload.get("proof_image") or "")
            if not image:
                return {"passed": False, "degraded": True, "reason": "无处置照片"}
            data_url = image if image.startswith("data:") else f"data:image/jpeg;base64,{image}"
            content = self._chat(
                settings.llm_vlm_model or settings.llm_model,
                [
                    {"role": "system", "content": _VERIFY_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "event": payload.get("event_name") or payload.get("event_type"),
                                        "station": payload.get("station_name") or payload.get("site_id"),
                                        "note": payload.get("note") or "",
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    },
                ],
            )
            data = _parse_json(content)
            return {"passed": bool(data.get("passed")), "reason": str(data.get("reason") or "VLM 核验完成")}
        except Exception as exc:  # noqa: BLE001
            return {"passed": False, "degraded": True, "reason": f"VLM 调用失败({type(exc).__name__})"}


def get_judgment_provider() -> Any:
    """按 AGENT_PROVIDER 与 LLM 配置选 provider; 配置不全时回落规则实现."""
    provider = settings.agent_provider
    has_llm = bool(settings.llm_api_key and (settings.llm_base_url or provider == "openai"))
    if provider in ("openai", "local") and has_llm and settings.llm_model:
        try:
            return OpenAIProvider()
        except Exception:  # noqa: BLE001 - SDK 初始化失败回落规则
            return RuleProvider()
    return RuleProvider()
