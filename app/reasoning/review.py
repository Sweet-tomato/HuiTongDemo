"""智能层 B: VLM 二次研判 (语义聚合 / 误报抑制 / 等级评定 / 处置建议).

默认用规则化的 MockVlmReviewer(答辩现场无网也能跑, 结果可复现);
配置 LLM_BASE_URL + LLM_API_KEY + LLM_MODEL 后自动切换到真实大模型,
调用失败会回落到 Mock, 保证链路不中断.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from app.core import taxonomy
from app.core.config import settings
from app.core.contracts import ReviewRequest, ReviewVerdict
SYSTEM_PROMPT = (
    "你是社区垃圾站点的告警研判助手（VLM），输入是边缘 YOLO 模型产生的结构化告警以及该站点近期告警列表。"
    "请完成四件事：①语义聚合——若与近期某条告警属于同一起事件（同站点、短时间、因果相关），"
    "decision 置为 merge 并在 merged_into 填该 case_id；②误报抑制——判为误报则 decision=suppress；"
    "③等级评定——P0 紧急 / P1 高 / P2 中；④生成一句总结与面向保洁员/物业/网格员的差异化提示语。"
    "只输出 JSON：{\"decision\":\"confirm|suppress|merge\",\"merged_into\":null,"
    "\"level\":\"P0|P1|P2\",\"false_positive_risk\":0.0,\"incident_category\":\"...\","
    "\"summary\":\"...\",\"reason\":\"...\",\"suggestion\":\"...\",\"workorder_title\":\"...\","
    "\"workorder_body\":\"...\",\"notifications\":{\"cleaner\":\"...\",\"property\":\"...\",\"grid\":\"...\"}}"
)


class MockVlmReviewer:
    """规则化研判: 把文档里“误报抑制, 等级评定, 工单文案”落成可测的启发式."""

    name = "vlm-mock-1.0"

    def review(self, request: ReviewRequest) -> ReviewVerdict:
        started = time.perf_counter()
        spec = taxonomy.spec(request.event_type)
        level = request.level_hint or spec.level
        risk = 0.15
        decision = "confirm"
        reasons: list[str] = []

        # 0) 桶体颜色证据 (来自 ResNet18 颜色分类, 见 app/bin_color.py)
        bins = [b for b in (request.extra.get("bins") or []) if b.get("bin_type_name")]
        bin_text = ""
        if bins:
            unique_types = sorted({str(b["bin_type_name"]) for b in bins})
            bin_text = "、".join(unique_types)
            reasons.append(f"桶体识别为 {bin_text}")

        # 1) 高危类的低置信度: 路灯反光, 蒸汽, 烟头雾气都可能骗过单帧检测
        if request.event_type in ("fire", "smoke"):
            if request.avg_confidence < 0.62:
                decision = "suppress"
                risk = 0.78
                reasons.append(f"高危目标平均置信度仅 {request.avg_confidence:.2f}，疑似反光/蒸汽干扰")
            elif (
                request.hit_frames <= settings.suppress_fire_min_hits
                and request.avg_confidence < 0.75
                and request.duration_seconds < 3
            ):
                decision = "suppress"
                risk = 0.58
                reasons.append(
                    f"仅 {request.hit_frames} 帧短暂出现、置信度不足且持续不足 3 秒，按单帧反光抑制"
                )
            else:
                level = "P0"
                reasons.append("连续多帧确认明火/烟雾，按高危事件优先推送")
        # 2) 满溢类: 视觉满溢与站点负荷互相印证
        elif request.event_type == "overflow":
            if request.avg_confidence < settings.suppress_min_confidence:
                decision = "suppress"
                risk = 0.66
                reasons.append(f"满溢置信度 {request.avg_confidence:.2f} 低于阈值，疑似桶面反光")
            elif request.station_fill_ratio < 0.6:
                decision = "suppress"
                risk = 0.55
                reasons.append("视觉判定满溢但站点负荷率偏低，两者矛盾，转人工复核")
            else:
                level = "P1"
                if request.duration_seconds >= 600 or request.recent_same_type_cases >= 2:
                    level = "P0"
                    reasons.append("满溢持续超过 10 分钟/短时重复告警，提级为紧急")
                else:
                    reasons.append("满溢与负荷率一致，判定为有效告警")
        # 3) 混投/违规投放: 行为类事件依赖时序, 重复出现才提级; 有桶体颜色则形成证据链
        else:
            level = "P2"
            if request.event_type == "mixed_waste" and bin_text:
                risk = 0.2
                reasons.append(f"检出目标与桶体类别（{bin_text}）不符，构成混投证据链")
            if request.recent_same_type_cases >= 2:
                level = "P1"
                reasons.append(f"近窗口内同类告警 {request.recent_same_type_cases} 次，提级为高")
            else:
                reasons.append("行为类事件，按中等优先级派单现场引导")

        # 4) 语义聚合: 同一站点短时多次告警 -- 同类已由服务层合并, 这里做"跨类型"聚合
        recent_alerts = request.extra.get("recent_alerts") or []
        merge_target = self._pick_merge_target(recent_alerts, request.event_type)
        if merge_target:
            decision = "merge"
            reasons.append(
                f"与 {merge_target['case_id']}（{merge_target.get('event_name') or merge_target.get('event_type')}）"
                f"同站点、间隔 {int(merge_target.get('age_seconds') or 0)}s，判为同一起事件，合并为「{self._category(request.event_type)}」"
            )
        elif request.recent_same_type_cases >= 1:
            reasons.append(f"窗口内同类告警 {request.recent_same_type_cases} 次，已聚合到同一工单")

        category = self._category(request.event_type)
        summary = self._summary(request, category, merge_target, bin_text)
        notifications = self._notifications(request, category, bin_text)
        title = f"{request.station_name}·{spec.name}"
        body = (
            f"站点：{request.station_name}（{request.station_id}）\n"
            f"事件：{spec.name}（{spec.description}）\n"
            f"归类：{category}\n"
            f"总结：{summary}\n"
            f"证据：连续命中 {request.hit_frames} 帧，平均置信度 {request.avg_confidence:.2f}，"
            f"持续 {request.duration_seconds:.0f} 秒"
            + (f"；现场桶体：{bin_text}" if bin_text else "")
            + "\n"
            f"研判：{ '；'.join(reasons) }\n"
            f"处置要求：{spec.suggestion}\n"
            f"核销方式：处置后拍照回传，系统复检同视角画面是否仍有目标事件"
        )
        # +90ms 是演示妆饰: 让台账里的"研判耗时"接近真实 VLM 量级. 它是合成值而非测量值,
        # 性能测试/压测时用 SIM_REVIEW_OVERHEAD_MS=0 关掉, 避免污染延迟指标.
        latency = round((time.perf_counter() - started) * 1000 + settings.sim_review_overhead_ms, 1)
        return ReviewVerdict(
            decision=decision,
            level=level,
            false_positive_risk=round(risk, 2),
            suggestion=spec.suggestion,
            workorder_title=title,
            workorder_body=body,
            reason="；".join(reasons) or "未发现误报特征",
            model=self.name,
            latency_ms=latency,
            merged_into=merge_target["case_id"] if merge_target else None,
            incident_category=category,
            summary=summary,
            notifications=notifications,
        )

    # ------------------------------------------------------------------ #
    # VLM 的三段业务价值: 语义归类 / 总结 / 面向角色的提示语
    # ------------------------------------------------------------------ #
    @staticmethod
    def _category(event_type: str) -> str:
        return {
            "fire": "烟火隐患",
            "smoke": "烟火隐患",
            "overflow": "站点满溢外溢",
            "litter": "站点满溢外溢",
            "mixed_waste": "分类投放违规",
            "dumping": "违规投放行为",
        }.get(event_type, "其他异常")

    @staticmethod
    def _pick_merge_target(recent_alerts: list[dict], event_type: str) -> dict | None:
        """跨类型语义聚合的约束 (避免"把严重事件并进轻微事件"):

 - 同站点, 300s 内, 仍未闭环;
 - 同一事件族 (满溢外溢 / 烟火隐患 / 投放违规), 不跨族合并;
 - 新事件等级不高于目标 (litter P2 可并入 overflow P1; overflow 不会并入 litter).
 """
        families = {
            "overflow": "spill", "litter": "spill",
            "fire": "hazard", "smoke": "hazard",
            "mixed_waste": "conduct", "dumping": "conduct",
        }
        rank = {"P0": 0, "P1": 1, "P2": 2}
        new_rank = rank.get(taxonomy.spec(event_type).level, 2)
        family = families.get(event_type)
        candidates = [
            alert
            for alert in recent_alerts
            if alert.get("status") in ("new", "pushed", "acked", "escalated", "rejected")
            and (alert.get("age_seconds") or 0) <= 300
            and families.get(alert.get("event_type", "")) == family
            and rank.get(alert.get("level", "P2"), 2) <= new_rank
        ]
        # recent_alerts 按创建时间倒序, [0] 是最近一条候选; [-1] 会并入最旧工单
        return candidates[0] if candidates else None

    def _summary(
        self,
        request: ReviewRequest,
        category: str,
        merge_target: dict | None,
        bin_text: str,
    ) -> str:
        spec = taxonomy.spec(request.event_type)
        parts = [
            f"{request.station_name}检测到{spec.name}（{category}），连续 {request.hit_frames} 帧、"
            f"平均置信度 {request.avg_confidence:.2f}、持续约 {request.duration_seconds:.0f} 秒"
        ]
        if request.station_fill_ratio:
            parts.append(f"站点负荷率 {request.station_fill_ratio:.0%}")
        if bin_text:
            parts.append(f"桶体为{bin_text}")
        if merge_target:
            parts.append(f"与 {merge_target['case_id']} 判为同一起事件，已合并处置")
        if request.recent_same_type_cases:
            parts.append(f"窗口内同类告警累计 {request.recent_same_type_cases} 次")
        parts.append(f"建议：{spec.suggestion}")
        return "；".join(parts) + "。"

    def _notifications(self, request: ReviewRequest, category: str, bin_text: str) -> dict[str, str]:
        """面向保洁员 / 物业 / 网格员三类的差异化提示语 (申报表原文要求)."""
        spec = taxonomy.spec(request.event_type)
        where = f"{request.station_name}（{request.station_id}）"
        bin_hint = f"，重点检查{bin_text}" if bin_text else ""
        base = {
            "cleaner": (
                f"【{category}】{where} 出现{spec.name}{bin_hint}。"
                f"请按时到场处置：{spec.suggestion}；处置后拍照回传，系统自动核销。"
            ),
            "property": (
                f"【{category}】{where} 报{spec.name}（等级 {request.level_hint or spec.level}）。"
                f"请核查现场并协调清运/安保资源{ '，涉及火情立即携灭火器到场' if request.event_type in ('fire','smoke') else ''}。"
            ),
            "grid": (
                f"【{category}】{where} 报{spec.name}。"
                "请结合投放时段开展桶边引导，必要时调取录像留证；重复违规纳入社区公示。"
            ),
        }
        return base


class LlmReviewer:
    """真实 VLM 研判: 用 openai 官方 SDK 调 OpenAI 兼容接口 (DeepSeek/Qwen/vLLM 均可)."""

    name = "vlm-llm"

    def __init__(self, fallback: MockVlmReviewer | None = None) -> None:
        self.fallback = fallback or MockVlmReviewer()
        self._client: Any = None
        self._client_lock = threading.Lock()

    @property
    def client(self) -> Any:
        """首次研判时才创建 SDK client, 避免启动期加载 openai 依赖。"""
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    from openai import OpenAI

                    self._client = OpenAI(
                        base_url=settings.llm_base_url,
                        api_key=settings.llm_api_key,
                        timeout=settings.llm_timeout,
                        max_retries=settings.llm_max_retries,
                    )
        return self._client

    def review(self, request: ReviewRequest) -> ReviewVerdict:
        started = time.perf_counter()
        spec = taxonomy.spec(request.event_type)
        try:
            resp = self.client.chat.completions.create(
                model=settings.llm_model,
                temperature=settings.llm_temperature,
                max_tokens=settings.llm_max_tokens,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(self._brief(request), ensure_ascii=False)},
                ],
            )
            content = (resp.choices[0].message.content or "").strip()
            content = content.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            data = json.loads(content)
            notifications = {
                str(role): str(text)
                for role, text in (data.get("notifications") or {}).items()
                if role in ("cleaner", "property", "grid", "admin") and text
            }
            # 白名单钳制: LLM 可能返回 "high"/"P3" 等非法值,
            # 下游 taxonomy.LEVELS[level] 索引会 KeyError 直接 500
            decision = str(data.get("decision") or "confirm").lower()
            if decision not in ("confirm", "suppress", "merge"):
                decision = "confirm"
            level = str(data.get("level") or spec.level).upper()
            if level not in taxonomy.LEVELS:
                level = spec.level
            risk = float(data.get("false_positive_risk", 0.2))
            return ReviewVerdict(
                decision=decision,
                level=level,
                false_positive_risk=round(min(max(risk, 0.0), 1.0), 4),
                suggestion=str(data.get("suggestion", spec.suggestion)),
                workorder_title=str(data.get("workorder_title", f"{request.station_name}·{spec.name}")),
                workorder_body=str(data.get("workorder_body", "")),
                reason=str(data.get("reason", "LLM 研判")),
                model=settings.llm_model or self.name,
                latency_ms=round((time.perf_counter() - started) * 1000, 1),
                merged_into=(str(data["merged_into"]) if data.get("merged_into") else None),
                incident_category=str(data.get("incident_category", "")),
                summary=str(data.get("summary", "")),
                notifications=notifications,
            )
        except Exception as exc:  # noqa: BLE001 - 大模型不可用不影响研判链路
            verdict = self.fallback.review(request)
            verdict.reason = f"LLM 调用失败({type(exc).__name__})，回退规则研判：{verdict.reason}"
            return verdict

    @staticmethod
    def _brief(request: ReviewRequest) -> dict[str, object]:
        spec = taxonomy.spec(request.event_type)
        return {
            "event_type": request.event_type,
            "event_name": spec.name,
            "station": request.station_name,
            "phase": request.phase,
            "hit_frames": request.hit_frames,
            "duration_seconds": round(request.duration_seconds, 1),
            "avg_confidence": request.avg_confidence,
            "station_fill_ratio": round(request.station_fill_ratio, 2),
            "recent_same_type_cases": request.recent_same_type_cases,
            "bins": request.extra.get("bins") or [],
            "recent_alerts": request.extra.get("recent_alerts") or [],
        }


def build_reviewer() -> MockVlmReviewer | LlmReviewer:
    if settings.llm_base_url and settings.llm_api_key and settings.llm_model:
        return LlmReviewer()
    return MockVlmReviewer()
