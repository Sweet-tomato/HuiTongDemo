"""桶体颜色分类: 复用 Ecoscout 的 ResNet18 权重与预处理代码 (torch + torchvision).

作用: 给检测到的垃圾桶补 `bin_color` / `bin_type`,
让"混投错投"从纯行为猜测变成"颜色 + 类别"证据 (如蓝色可回收桶里检出厨余袋).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from .config import settings

# 颜色 -> (垃圾大类 key, 中文名)
BIN_TYPES: dict[str, tuple[str, str]] = {
    "blue": ("recyclable", "可回收物"),
    "green": ("kitchen", "厨余垃圾"),
    "red": ("hazardous", "有害垃圾"),
    "gray": ("other", "其他垃圾"),
    "grey": ("other", "其他垃圾"),
    "black": ("other", "其他垃圾"),
    "other": ("other", "其他垃圾"),
    "yellow": ("medical", "医疗废物"),
}
COLOR_NAMES: dict[str, str] = {
    "blue": "蓝色",
    "green": "绿色",
    "red": "红色",
    "gray": "灰色",
    "grey": "灰色",
    "black": "黑色",
    "other": "其他",
    "yellow": "黄色",
}


def _load_ecoscout_bin_service() -> Any:
    """按文件路径导入 Ecoscout 的 ResNet18BinColorService(避免引入其包级依赖)."""
    path = Path(settings.ecoscout_root) / "app" / "services" / "bin_color_service.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("ecoscout_bin_color", path)
        if not spec or not spec.loader:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["ecoscout_bin_color"] = module
        spec.loader.exec_module(module)
        return module.ResNet18BinColorService
    except Exception:  # noqa: BLE001 - 外部工程依赖 (torch) 缺失时静默降级
        return None


class BinColorService:
    name = "resnet18-bin-color"

    def __init__(self, checkpoint: str | Path | None = None) -> None:
        self.checkpoint = Path(checkpoint or settings.bin_color_model)
        self.loaded = False
        self.errors: list[str] = []
        self.labels: list[str] = []
        self.service: Any = None

        service_cls = _load_ecoscout_bin_service()
        if service_cls is None:
            self.errors.append("未找到 Ecoscout 的 bin_color_service（或 torch 未安装）")
            return
        if not self.checkpoint.exists():
            self.errors.append(f"权重不存在：{self.checkpoint}")
            return
        try:
            self.service = service_cls(self.checkpoint, use_cpu=True)
            self.loaded = bool(getattr(self.service, "loaded", False))
            self.labels = sorted(getattr(self.service, "idx_to_class", {}).values())
            if not self.loaded:
                self.errors.append("权重加载失败（class_to_idx/state_dict 不匹配）")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "loaded": self.loaded,
            "checkpoint": str(self.checkpoint),
            "labels": self.labels,
            "errors": self.errors,
        }

    def classify_crop(self, image_bgr: Any, bbox: tuple[float, float, float, float]) -> dict[str, Any] | None:
        """按归一化 bbox 裁剪后分类, 返回 {label, confidence, bin_type, bin_type_name}."""
        if not self.loaded or image_bgr is None:
            return None
        try:
            height, width = image_bgr.shape[:2]
            x1 = max(0, int(bbox[0] * width))
            y1 = max(0, int(bbox[1] * height))
            x2 = min(width, int(bbox[2] * width))
            y2 = min(height, int(bbox[3] * height))
            if x2 - x1 < 8 or y2 - y1 < 8:
                return None
            crop = image_bgr[y1:y2, x1:x2]
            prediction = self.service.predict(crop)
            if prediction is None:
                return None
            label = str(prediction.label).lower()
            bin_key, bin_name = BIN_TYPES.get(label, ("other", f"未知({label})"))
            return {
                "label": label,
                "label_name": COLOR_NAMES.get(label, label),
                "confidence": round(float(prediction.confidence), 3),
                "bin_type": bin_key,
                "bin_type_name": bin_name,
            }
        except Exception:  # noqa: BLE001 - 单框分类失败不影响整帧检测
            return None
