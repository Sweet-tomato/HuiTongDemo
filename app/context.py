"""应用上下文: 进程内单例, 装配五层组件."""

from __future__ import annotations

from dataclasses import dataclass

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


def build_context() -> AppContext:
    store = Store(settings.db_path)
    pipeline = Pipeline(store)
    simulator = StationSimulator(store, pipeline)
    streams = StreamManager(store, pipeline)
    return AppContext(store=store, pipeline=pipeline, simulator=simulator, streams=streams)
