"""应用上下文: 进程内单例, 装配五层组件."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .config import settings
from .db import Store
from .perception.rtsp import StreamManager
from .pipeline import Pipeline
from .sim import StationSimulator


@dataclass(slots=True)
class AppContext:
    store: Store
    pipeline: Pipeline
    simulator: StationSimulator
    streams: StreamManager
    # 后台调度器独立于模拟器持有: RTSP 模式下模拟器不跑,
    # 但超时升级扫描与时序表裁剪仍必须活着, 否则升级链断、表无限增长
    scheduler: Any


def build_context() -> AppContext:
    from apscheduler.schedulers.background import BackgroundScheduler

    store = Store(settings.db_path)
    pipeline = Pipeline(store)
    scheduler = BackgroundScheduler(timezone="Asia/Hong_Kong")
    # 无条件注册的常驻任务; 模拟器的 tick job 由 simulator.start() 按需挂载
    scheduler.add_job(
        pipeline.sweep_escalations,
        "interval",
        seconds=max(settings.sim_tick_seconds * 3, 3),
        id="escalation_sweep",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=10,
    )
    # 时序表保留窗口: edge_frames/fill_samples/audit_logs 按小时裁剪, 防止库无限膨胀
    if settings.retention_hours > 0:
        scheduler.add_job(
            store.prune_history,
            "interval",
            hours=1,
            args=(settings.retention_hours,),
            id="history_prune",
            max_instances=1,
            coalesce=True,
        )
    simulator = StationSimulator(store, pipeline, scheduler=scheduler)
    streams = StreamManager(store, pipeline)
    return AppContext(
        store=store, pipeline=pipeline, simulator=simulator,
        streams=streams, scheduler=scheduler,
    )
