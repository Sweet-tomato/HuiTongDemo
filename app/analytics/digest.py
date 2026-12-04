"""VLM 运营总结: 把当日事件统计压成一段人话总结 + 主要问题 + 处置建议.

这是申报表里"自动生成处置建议与工单文案"的延伸: 不只单条告警, 而是当日整体研判.
没有配置 LLM 时走规则化总结, 保证日报始终有内容.
"""

from __future__ import annotations

import json
import time
from typing import Any

from app.core import taxonomy
from app.core.config import settings
DIGEST_PROMPT = (
    "你是社区垃圾分类站点的运营分析助手。根据当日结构化事件统计，写一份面向物业与社区管理者的日报。"
    "要求：①3~4 句中文总结，点出总量、最严重的等级、最集中的站点与事件类型；"
    "②列出 3 条主要问题（每条不超过 40 字）；③给出 3 条可执行建议（每条不超过 40 字，指明角色与时限）。"
    "只输出 JSON：{\"summary\":\"...\",\"top_issues\":[\"...\"],\"suggestions\":[\"...\"]}"
)


class DailyDigest:
    name = "vlm-digest"

    def __init__(self, client: Any = None) -> None:
        self._client = client
        self.errors: list[str] = []

    @property
    def available(self) -> bool:
        return bool(settings.llm_base_url and settings.llm_api_key and settings.llm_model)

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                timeout=settings.llm_timeout,
                max_retries=settings.llm_max_retries,
            )
        return self._client

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "available": self.available,
            "model": settings.llm_model or None,
            "errors": self.errors,
        }

    # ------------------------------------------------------------------ #
    def build(self, payload: dict[str, Any]) -> dict[str, Any]:
        """payload 为当日统计 (见 api.report_digest), 返回 summary/top_issues/suggestions."""
        rule = self._rule_digest(payload)
        if not self.available:
            return rule | {"source": "rule", "model": self.name}
        started = time.perf_counter()
        try:
            resp = self._get_client().chat.completions.create(
                model=settings.llm_model,
                temperature=0.3,
                messages=[
                    {"role": "system", "content": DIGEST_PROMPT},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
            )
            content = (resp.choices[0].message.content or "").strip()
            content = content.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            data = json.loads(content)
            return {
                "summary": str(data.get("summary") or rule["summary"]),
                "top_issues": [str(x)[:80] for x in (data.get("top_issues") or rule["top_issues"])][:5],
                "suggestions": [str(x)[:80] for x in (data.get("suggestions") or rule["suggestions"])][:5],
                "source": "vlm",
                "model": settings.llm_model,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            }
        except Exception as exc:  # noqa: BLE001 - 日报不能因大模型故障而缺失
            self.errors.append(f"{type(exc).__name__}: {exc}")
            return rule | {"source": "rule", "model": self.name, "error": type(exc).__name__}

    # ------------------------------------------------------------------ #
    @staticmethod
    def _rule_digest(payload: dict[str, Any]) -> dict[str, Any]:
        total = int(payload.get("total_cases") or 0)
        if total == 0:
            return {
                "summary": f"{payload.get('date')} 暂无事件告警，站点运行平稳。",
                "top_issues": ["无"],
                "suggestions": ["保持日常巡检频次即可"],
            }
        levels = payload.get("level_counts") or {}
        classes = payload.get("class_stats") or []
        stations = payload.get("station_stats") or []
        top_class = classes[0] if classes else {}
        top_station = stations[0] if stations else {}
        p0 = int(levels.get("P0") or 0)
        summary = (
            f"{payload.get('date')} 共产生 {total} 起事件告警（P0 {p0} 起、P1 {int(levels.get('P1') or 0)} 起、"
            f"P2 {int(levels.get('P2') or 0)} 起）。"
            f"事件类型以{top_class.get('event_name', '—')}为主（{top_class.get('count', 0)} 起），"
            f"站点集中在{top_station.get('station_name', '—')}（{top_station.get('count', 0)} 起）。"
            + ("存在高危事件，需当日复核处置闭环。" if p0 else "无高危事件，重点跟踪满溢清运时效。")
        )
        issues = []
        if top_class:
            issues.append(f"{top_class.get('event_name')}占比较高，需检查桶位容量与清运频次")
        if top_station:
            issues.append(f"{top_station.get('station_name')}告警最集中，建议现场核查")
        if payload.get("suppressed"):
            issues.append(f"误报抑制 {payload['suppressed']} 起，建议优化该场景阈值")
        if payload.get("rejected"):
            issues.append(f"回退整改 {payload['rejected']} 起，处置质量需跟进")
        suggestions = [
            "保洁员：满溢站点按预测时间窗提前 30 分钟清运",
            "物业：高危事件 5 分钟内到场确认并回传照片",
            "社区网格员：高峰时段在混投站点开展桶边引导",
        ]
        return {"summary": summary, "top_issues": issues[:3] or ["无"], "suggestions": suggestions}


def build_digest(payload: dict[str, Any]) -> dict[str, Any]:
    return DailyDigest().build(payload)


def taxonomy_hint() -> str:
    return "、".join(spec.name for spec in (taxonomy.EVENT_SPECS[k] for k in taxonomy.EVENT_ORDER))
