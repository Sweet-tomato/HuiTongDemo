"""冷却策略: 本仓库自包含的分级冷却表.

按事件类别给不同冷却: 垃圾类 15 分钟, 烟火 90 秒, 再乘 `COOLDOWN_SCALE`
适配演示节奏 (默认 0.05 → 垃圾 45s, 烟火 4.5s).

`COOLDOWN_MODE`:
- `graded`/`ecoscout`(兼容别名): 分级冷却表
- `builtin`: 所有事件统一 `edge_cooldown_seconds`
"""

from __future__ import annotations

from typing import Any

from .config import settings

# 本系统事件键 -> 冷却表里的类别
_CATEGORY_MAP: dict[str, str] = {
    "fire": "fire",
    "smoke": "smoke",
    "overflow": "default_garbage",
    "litter": "default_garbage",
    "mixed_waste": "default_garbage",
    "dumping": "default_garbage",
}

# 分级冷却表 (秒): 垃圾类容忍重复告警, 烟火必须快速复读
_GRADED_TABLE: dict[str, float] = {
    "default_garbage": 900.0,
    "recyclable": 900.0,
    "kitchen_waste": 900.0,
    "hazardous": 900.0,
    "other": 900.0,
    "fire": 90.0,
    "smoke": 90.0,
}


class CooldownPolicy:
    name = "graded-alert-cooldown"

    def __init__(self) -> None:
        # builtin = 扁平统一冷却; 其余取值 (含 ecoscout 兼容别名) 走本地分级表
        self.source = "builtin" if settings.cooldown_mode == "builtin" else "graded"
        self.table: dict[str, float] = dict(_GRADED_TABLE)
        self.scale = max(settings.cooldown_scale, 0.0)

    def seconds_for(self, event_type: str) -> float:
        if self.scale <= 0:
            return 0.0
        if self.source == "builtin":
            # builtin 语义是"统一 EDGE_COOLDOWN_SECONDS", 不乘分级缩放
            # (否则 45s 会被 COOLDOWN_SCALE=0.05 缩成 2.25s, 冷却形同虚设)
            return float(settings.edge_cooldown_seconds)
        category = _CATEGORY_MAP.get(event_type, "default_garbage")
        return round(self.table.get(category, settings.edge_cooldown_seconds) * self.scale, 2)

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "source": self.source,
            "scale": self.scale,
            "table": {key: self.seconds_for(key) for key in _CATEGORY_MAP},
            "raw_table": self.table,
        }
