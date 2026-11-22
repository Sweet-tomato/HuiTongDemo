"""冷却策略: 直接复用 Ecoscout 的分级冷却表 (`app/alert_cooldown.py`).

Ecoscout 按类别给冷却: 垃圾类 15 分钟, 烟火 90 秒. 这里把类别映射到本系统事件键,
再乘 `COOLDOWN_SCALE` 适配演示节奏 (默认 0.05 → 垃圾 45s, 烟火 4.5s).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from .config import settings

# 本系统事件键 -> Ecoscout 冷却表里的类别
_CATEGORY_MAP: dict[str, str] = {
    "fire": "fire",
    "smoke": "smoke",
    "overflow": "default_garbage",
    "litter": "default_garbage",
    "mixed_waste": "default_garbage",
    "dumping": "default_garbage",
}


class CooldownPolicy:
    name = "ecoscout-alert-cooldown"

    def __init__(self) -> None:
        self.source = "builtin"
        self.table: dict[str, float] = {
            "default_garbage": 900.0,
            "recyclable": 900.0,
            "kitchen_waste": 900.0,
            "hazardous": 900.0,
            "other": 900.0,
            "fire": 90.0,
            "smoke": 90.0,
        }
        if settings.cooldown_mode == "ecoscout":
            loaded = self._load_ecoscout_table()
            if loaded:
                self.table.update(loaded)
                self.source = "ecoscout"
        self.scale = max(settings.cooldown_scale, 0.0)

    @staticmethod
    def _load_ecoscout_table() -> dict[str, float] | None:
        path = Path(settings.ecoscout_root) / "app" / "alert_cooldown.py"
        if not path.exists():
            return None
        try:
            spec = importlib.util.spec_from_file_location("ecoscout_alert_cooldown", path)
            if not spec or not spec.loader:
                return None
            module = importlib.util.module_from_spec(spec)
            sys.modules["ecoscout_alert_cooldown"] = module
            spec.loader.exec_module(module)
            table = getattr(getattr(module, "AlertCooldown", None), "COOLDOWN_CONFIG", None)
            if isinstance(table, dict):
                return {str(k): float(v) for k, v in table.items()}
        except Exception:  # noqa: BLE001
            return None
        return None

    def seconds_for(self, event_type: str) -> float:
        category = _CATEGORY_MAP.get(event_type, "default_garbage")
        base = self.table.get(category, settings.edge_cooldown_seconds)
        if self.scale <= 0:
            return 0.0
        return round(base * self.scale, 2)

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "source": self.source,
            "scale": self.scale,
            "table": {key: self.seconds_for(key) for key in _CATEGORY_MAP},
            "raw_table": self.table,
        }
