"""感知层与演示剧本: 站点模拟器 (感知层取帧)+ 一键剧本.

模拟器每 SIM_TICK_SECONDS 为每个在线站点产生一帧:
负荷率随时间上升 -> 超过 0.80 边缘层稳定检出满溢 -> 规则引擎连续 N 帧立案
-> 研判/推送 -> 等你在后台点“处置回传”. 真实部署时把 tick() 换成 RTSP 取帧即可.
"""

from __future__ import annotations

import threading
from typing import Any

from .config import settings
from .contracts import FramePacket
from .db import Store
from .pipeline import Pipeline
from .utils import current_phase, now


class StationSimulator:
    name = "station-simulator"

    def __init__(self, store: Store, pipeline: Pipeline, scheduler: Any = None) -> None:
        self.store = store
        self.pipeline = pipeline
        # 共享调度器由 AppContext 装配 (升级扫描/历史裁剪已在其上注册);
        # 传 None 时自建私有调度器, 兼容脱离 context 的单测用法
        self._scheduler = scheduler
        self._owns_scheduler = scheduler is None
        # 用本地标志而非 scheduler.get_job 判重: 共享调度器启动前 job 只在
        # pending 列表里, get_job 查不到, 重复 add_job 会 ConflictingIdError
        self._tick_registered = False
        self._lock = threading.RLock()
        self._injections: dict[str, dict[str, object]] = {}
        self._tick_count = 0
        self.last_tick_at: str | None = None

    # ------------------------------------------------------------------ #
    # 生命周期: tick job 挂到共享调度器, 启动/停止由 lifespan 统一控制
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._scheduler is None:
            from apscheduler.schedulers.background import BackgroundScheduler

            self._scheduler = BackgroundScheduler(timezone="Asia/Hong_Kong")
            self._owns_scheduler = True
        if self._tick_registered:
            return
        self._scheduler.add_job(
            self.tick,
            "interval",
            seconds=settings.sim_tick_seconds,
            id="station_tick",
            # tick 内部持锁串行, 多实例只会在锁前排队, 1 个足够 (与架构文档一致)
            max_instances=1,
            coalesce=True,
            misfire_grace_time=10,
        )
        self._tick_registered = True
        if self._owns_scheduler and not self._scheduler.running:
            self._scheduler.start()

    def stop(self) -> None:
        """撤下 tick job; 共享调度器的关停由 lifespan 负责, 这里不越权 shutdown."""
        if self._scheduler is None:
            return
        if self._tick_registered:
            try:
                self._scheduler.remove_job("station_tick")
            except Exception:  # noqa: BLE001 - 未启动时 job 只在 pending 列表, remove_job 落空属预期
                pass
            self._tick_registered = False
        if self._owns_scheduler:
            if self._scheduler.running:
                self._scheduler.shutdown(wait=False)
            self._scheduler = None

    # ------------------------------------------------------------------ #
    # 取帧 / 上云
    # ------------------------------------------------------------------ #
    def tick(self, ticks: int = 1) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        with self._lock:
            for _ in range(max(ticks, 1)):
                self._tick_count += 1
                self.last_tick_at = now().isoformat(timespec="seconds")
                for station in self.store.list_stations():
                    # 停用站点不再产生模拟帧; offline 的是设备断线 (仍可能是临时状态)
                    if not station.online or station.disabled:
                        continue
                    phase = current_phase()
                    if settings.fill_source == "vision":
                        # 视觉反推模式下负荷率由检测结果驱动, 模拟器只负责产生帧;
                        # 但 phase 仍要按钟点写回, 否则站点永远是种子值 "day",
                        # 夜间违规投放类事件永远不会触发
                        fill = station.fill_ratio
                        self.store.update_station(station.id, phase=phase)
                    else:
                        rate = settings.sim_fill_rate_per_min * settings.sim_tick_seconds / 60.0
                        fill = min(0.99, station.fill_ratio + rate)
                        self.store.update_station(station.id, fill_ratio=fill, phase=phase)
                        self.store.add_fill_sample(station.id, fill)

                    forced, forced_conf = self._consume_injection(station.id)
                    frame = FramePacket(
                        station_id=station.id,
                        ts=now(),
                        fill_ratio=fill,
                        phase=phase,
                        source="camera",
                        forced_events=forced,
                        meta={"forced_conf": forced_conf, "tick": self._tick_count},
                    )
                    results.append(self.pipeline.ingest_frame(frame))
        return results

    def reset(self) -> dict[str, object]:
        """重置演示数据: 拿同一把锁, 确保不会和后台 tick 交叉 (否则会读到大半删除的站点)."""
        with self._lock:
            self._injections.clear()
            self.store.reset()
            # reset_runtime 一并清空事件状态机, 边缘运行时与站点桶体缓存
            self.pipeline.reset_runtime()
            return {"reset": True, "stations": len(self.store.list_stations())}

    def _consume_injection(self, station_id: str) -> tuple[tuple[str, ...], float]:
        item = self._injections.get(station_id)
        if not item or int(item["frames"]) <= 0:  # type: ignore[arg-type]
            return (), 0.0
        item["frames"] = int(item["frames"]) - 1  # type: ignore[arg-type]
        return tuple(item["keys"]), float(item.get("conf", 0.86))  # type: ignore[arg-type]

    def inject(self, station_id: str, keys: tuple[str, ...], frames: int = 4, confidence: float = 0.86) -> None:
        self._injections[station_id] = {"keys": keys, "frames": frames, "conf": confidence}

    # ------------------------------------------------------------------ #
    # 一键剧本 (答辩演示用)
    # ------------------------------------------------------------------ #
    def scenario(self, name: str) -> dict[str, object]:
        handler = {
            "closed_loop": self._scenario_closed_loop,
            "fire_alert": self._scenario_fire,
            "false_positive": self._scenario_false_positive,
            "mixed_waste": self._scenario_mixed,
            "unresolved": self._scenario_unresolved,
            "dispatch": self._scenario_dispatch,
        }.get(name)
        if handler is None:
            raise KeyError(f"未知剧本 {name}")
        return handler()

    def _ensure_online(self, station_id: str) -> None:
        """剧本执行前确保站点在线: 把 DB 与边缘运行时都置为在线."""
        self.store.update_station(station_id, online=1)
        self.pipeline.edge.set_online(station_id, True)

    def _drive(self, station_id: str, event_type: str, max_ticks: int = 8) -> dict[str, object] | None:
        """持续送帧直到事件立案 (或出现误报抑制), 避免与后台 tick 抢帧导致漏判."""
        self._ensure_online(station_id)
        for _ in range(max_ticks):
            self.tick()
            case = self.store.open_case_for(station_id, event_type)
            if case:
                return case
            suppressed = self.store.list_cases(
                status="suppressed", station_id=station_id, event_type=event_type, limit=1
            )
            if suppressed:
                return suppressed[0]
        return None

    def _scenario_closed_loop(self) -> dict[str, object]:
        station = self.store.get_station("ST-A") or self.store.list_stations()[0]
        self.pipeline.engine.reset_track(station.id, "overflow")
        self.pipeline.engine.reset_track(station.id, "litter")
        self.store.update_station(station.id, fill_ratio=0.9)
        case = self._drive(station.id, "overflow")
        cases: list[str] = [case["id"]] if case else []
        return {
            "scenario": "closed_loop",
            "title": "满溢告警 → 分级推送 → 处置回传 → 自动核销",
            "steps": [
                f"站点 {station.name} 负荷率抬升到 0.90，边缘层连续 3 帧检出满溢",
                "规则引擎立案，VLM 研判确认 P1 级，推送给责任保洁员",
                "在“工单处置”页点击“拍照回传并核销”，系统复检后自动闭环",
            ],
            "case_ids": cases,
        }

    def _scenario_fire(self) -> dict[str, object]:
        station = self.store.get_station("ST-B") or self.store.list_stations()[0]
        self.pipeline.engine.reset_track(station.id, "fire")
        self.inject(station.id, ("fire",), frames=6, confidence=0.93)
        case = self._drive(station.id, "fire")
        cases: list[str] = [case["id"]] if case else []
        return {
            "scenario": "fire_alert",
            "title": "烟火高危事件 → P0 双通道推送",
            "steps": [
                f"{station.name} 连续 2 帧检出明火，规则引擎立即立案",
                "VLM 研判判为 P0，物业 + 网格员同时收到站内消息；配置 APPRISE_URLS 后自动加发外部通道（短信/企微/邮件）",
                "端到端推送时延计入指标，SLA 目标 5 秒",
            ],
            "case_ids": cases,
        }

    def _scenario_false_positive(self) -> dict[str, object]:
        station = self.store.get_station("ST-C") or self.store.list_stations()[0]
        self.pipeline.engine.reset_track(station.id, "smoke")
        self.inject(station.id, ("smoke",), frames=4, confidence=0.44)
        case = self._drive(station.id, "smoke")
        cases: list[str] = [case["id"]] if case else []
        return {
            "scenario": "false_positive",
            "title": "低置信烟雾 → VLM 误报抑制",
            "steps": [
                f"{station.name} 出现 2 帧低置信（0.44）烟雾，边缘层按 N 帧策略立案",
                "VLM 研判：置信度低于阈值且持续时间不足，判定为蒸汽/反光干扰",
                "工单标记“误报抑制”，不向保洁员推送，计入误报抑制率",
            ],
            "case_ids": cases,
        }

    def _scenario_mixed(self) -> dict[str, object]:
        station = self.store.get_station("ST-D") or self.store.list_stations()[0]
        self.pipeline.engine.reset_track(station.id, "mixed_waste")
        self.inject(station.id, ("mixed_waste",), frames=5, confidence=0.74)
        case = self._drive(station.id, "mixed_waste")
        cases: list[str] = [case["id"]] if case else []
        return {
            "scenario": "mixed_waste",
            "title": "混投错投 → 派单社区网格员",
            "steps": [
                f"{station.name} 检出混投行为，规则引擎连续 2 帧确认",
                "VLM 研判为 P2，路由给社区网格员而非保洁员",
                "网格员到场引导，拍照回传后自动核销",
            ],
            "case_ids": cases,
        }

    def _scenario_unresolved(self) -> dict[str, object]:
        base = self._scenario_closed_loop()
        case_ids = list(base["case_ids"])
        if case_ids:
            self.pipeline.handle_case(
                case_ids[0],
                photo_b64="data:image/png;base64,DEMO",
                note="到场但垃圾桶仍未清运（演示回退分支）",
                simulate_unresolved=True,
            )
        return {
            "scenario": "unresolved",
            "title": "处置未整改 → 复检不通过 → 回退整改",
            "steps": [
                "满溢工单推送给保洁员",
                "保洁员回传照片，但系统复检仍检出满溢",
                "核销不通过，工单回到“回退整改”并再次提醒，可继续升级",
            ],
            "case_ids": case_ids,
        }

    def _scenario_dispatch(self) -> dict[str, object]:
        plan = self.pipeline.build_plan()
        return {
            "scenario": "dispatch",
            "title": "满溢趋势预测 + 清运路线优化",
            "steps": [
                "用近 30 个满溢时序样本做指数平滑 + 线性外推，预测各站点满溢时间",
                "以预测满溢时间为最迟到达时间窗，用 OR-Tools CVRPTW 求解清运顺序",
                f"本次规划 {len(plan['stops'])} 个站点，较定时定点基线节省 {plan['saved_minutes']} 分钟",
            ],
            "case_ids": [],
            "detail": plan,
        }
