"""智能层 A: 事件规则引擎 (去抖 + 状态机 + 冷却).

文档原文: “构建事件状态机 (如‘连续 N 帧满溢→触发满溢事件→30 分钟未处置→升级’)”.
本模块只负责“这一帧该不该开/续/关一个事件”, 研判与推送交给上层.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import taxonomy
from .config import settings
from .contracts import Detection, RuleContext, RuleDecision
from .cooldown import CooldownPolicy


@dataclass(slots=True)
class _Track:
    state: str = "candidate"  # candidate | active | closed
    hits: int = 0
    misses: int = 0
    confs: list[float] = field(default_factory=list)
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    confirmed_at: datetime | None = None
    closed_at: datetime | None = None

    @property
    def avg_conf(self) -> float:
        return round(sum(self.confs) / len(self.confs), 3) if self.confs else 0.0


class EventRuleEngine:
    """按 (站点, 事件类型) 维护状态机. 线程安全, 供模拟器与 API 共用."""

    def __init__(self, cooldown: CooldownPolicy | None = None) -> None:
        self._tracks: dict[tuple[str, str], _Track] = {}
        self._closed_at: dict[tuple[str, str], datetime] = {}
        self._lock = threading.RLock()
        self.cooldown = cooldown or CooldownPolicy()

    # ------------------------------------------------------------------ #
    def feed(self, ctx: RuleContext, detections: list[Detection]) -> list[RuleDecision]:
        with self._lock:
            best: dict[str, float] = {}
            for det in detections:
                if det.class_key not in taxonomy.EVENT_SPECS:
                    continue
                best[det.class_key] = max(best.get(det.class_key, 0.0), det.confidence)

            decisions: list[RuleDecision] = []
            for key in taxonomy.EVENT_ORDER:
                track = self._tracks.setdefault((ctx.station_id, key), _Track())
                decision = self._step(ctx, key, track, best.get(key))
                if decision is not None:
                    decisions.append(decision)
            return decisions

    def _step(
        self, ctx: RuleContext, key: str, track: _Track, confidence: float | None
    ) -> RuleDecision | None:
        confirm_frames = settings.edge_confirm_frames.get(key, 3)
        cooldown = timedelta(seconds=self.cooldown.seconds_for(key))

        if confidence is not None and confidence > 0:
            track.misses = 0
            track.hits += 1
            track.confs.append(confidence)
            if len(track.confs) > 30:
                track.confs.pop(0)
            track.first_seen = track.first_seen or ctx.ts
            track.last_seen = ctx.ts

            if track.state != "active":
                # 冷却期内同类事件需要更多连续帧才重新立案, 避免抖动刷单
                last_closed = self._closed_at.get((ctx.station_id, key))
                need = confirm_frames
                if last_closed and ctx.ts - last_closed < cooldown:
                    need = confirm_frames + 2
                if track.hits >= need:
                    track.state = "active"
                    track.confirmed_at = ctx.ts
                    duration = (ctx.ts - (track.first_seen or ctx.ts)).total_seconds()
                    return RuleDecision(
                        action="open",
                        event_type=key,
                        hits=track.hits,
                        avg_confidence=track.avg_conf,
                        duration_seconds=duration,
                        reason=f"连续 {track.hits} 帧确认（阈值 {need} 帧），触发{taxonomy.spec(key).name}事件",
                    )
                return None

            duration = (ctx.ts - (track.confirmed_at or ctx.ts)).total_seconds()
            return RuleDecision(
                action="sustain",
                event_type=key,
                hits=track.hits,
                avg_confidence=track.avg_conf,
                duration_seconds=duration,
                reason=f"{taxonomy.spec(key).name}事件持续中",
            )

        # 本帧没有该类目标
        if track.state == "active":
            track.misses += 1
            if track.misses >= settings.edge_close_misses:
                track.state = "closed"
                track.closed_at = ctx.ts
                self._closed_at[(ctx.station_id, key)] = ctx.ts
                duration = (ctx.ts - (track.confirmed_at or ctx.ts)).total_seconds()
                snapshot = RuleDecision(
                    action="close",
                    event_type=key,
                    hits=track.hits,
                    avg_confidence=track.avg_conf,
                    duration_seconds=duration,
                    reason=f"连续 {track.misses} 帧未复检到目标，事件自动关闭",
                )
                track.hits = 0
                track.misses = 0
                track.confs.clear()
                track.first_seen = None
                track.confirmed_at = None
                return snapshot
        elif track.state == "candidate" and track.hits:
            track.hits = 0
            track.confs.clear()
            track.first_seen = None
        return None

    # ------------------------------------------------------------------ #
    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            out = []
            for (station_id, key), track in self._tracks.items():
                if track.state != "active":
                    continue
                out.append(
                    {
                        "station_id": station_id,
                        "event_type": key,
                        "event_name": taxonomy.spec(key).name,
                        "hits": track.hits,
                        "avg_confidence": track.avg_conf,
                        "since": track.confirmed_at.isoformat(timespec="seconds") if track.confirmed_at else None,
                    }
                )
            return out

    def reset(self) -> None:
        with self._lock:
            self._tracks.clear()
            self._closed_at.clear()

    def resolve(self, station_id: str, event_type: str) -> None:
        """工单核销后由应用层回调: 关闭该事件的状态机并进入冷却, 避免立刻重复立案."""
        with self._lock:
            key = (station_id, event_type)
            track = self._tracks.get(key)
            if track:
                track.state = "closed"
                track.hits = 0
                track.misses = 0
                track.confs.clear()
                track.first_seen = None
                track.confirmed_at = None
            self._closed_at[key] = datetime.now()

    def reset_track(self, station_id: str, event_type: str) -> None:
        """演示剧本重跑时清掉该事件的冷却, 让剧本可重复执行."""
        with self._lock:
            self._tracks.pop((station_id, event_type), None)
            self._closed_at.pop((station_id, event_type), None)
