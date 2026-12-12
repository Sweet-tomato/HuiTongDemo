"""应用上下文: 进程内单例, 装配五层组件."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.config import settings
from app.perception.rtsp import StreamManager
from app.pipeline import Pipeline
from app.simulation.sim import StationSimulator
from app.storage.db import Store


@dataclass(slots=True)
class AppContext:
    store: Store
    pipeline: Pipeline
    simulator: StationSimulator
    streams: StreamManager
    # 后台调度器独立于模拟器持有: RTSP 模式下模拟器不跑,
    scheduler: Any


def build_context() -> AppContext:
    from apscheduler.schedulers.background import BackgroundScheduler

    from app.core.runtime import apply_runtime_settings

    # 必须在任何 cv2 调用之前限制 OpenCV 线程数, 否则端侧会与 ONNX 抢核
    apply_runtime_settings()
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
