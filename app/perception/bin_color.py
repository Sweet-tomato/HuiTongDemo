"""桶体颜色分类: ResNet18 权重 + 本仓库自包含推理 (torch + torchvision).

作用: 给检测到的垃圾桶补 `bin_color` / `bin_type`,
让"混投错投"从纯行为猜测变成"颜色 + 类别"证据 (如蓝色可回收桶里检出厨余袋).

权重约定: torch.save 的 dict 检查点, 含
`state_dict`(ResNet18, fc 为 N 类线性层)/ `idx_to_class` / `img_size` /
`normalize_mean` / `normalize_std`.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings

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


@dataclass
class _ColorPrediction:
    label: str
    confidence: float


class _ResNet18Classifier:
    """自包含 ResNet18 分类器: 裁剪图 resize -> ImageNet 归一化 -> softmax 取 Top-1."""

    def __init__(self, checkpoint: str | Path) -> None:
        import torch
        import torchvision

        # 安全默认: 只允许 weights_only=True. checkpoint 是不可信输入时,
        # weights_only=False 的 pickle 反序列化可执行任意代码; 旧格式权重
        # 必须离线转换, 或显式设 BIN_COLOR_ALLOW_UNSAFE_CHECKPOINT=1 自担风险.
        try:
            payload = torch.load(str(checkpoint), map_location="cpu", weights_only=True)
        except Exception:
            if os.environ.get("BIN_COLOR_ALLOW_UNSAFE_CHECKPOINT") != "1":
                raise
            import logging

            logging.getLogger(__name__).warning(
                "BIN_COLOR_ALLOW_UNSAFE_CHECKPOINT=1: 以 weights_only=False 加载 %s, "
                "仅可信来源的 checkpoint 才能这样做", checkpoint,
            )
            payload = torch.load(str(checkpoint), map_location="cpu", weights_only=False)
        self.idx_to_class: dict[int, str] = {
            int(k): str(v) for k, v in dict(payload.get("idx_to_class", {})).items()
        }
        if not self.idx_to_class:
            raise ValueError("checkpoint 缺少 idx_to_class")
        self.img_size = int(payload.get("img_size", 128))
        self.mean = payload.get("normalize_mean", [0.485, 0.456, 0.406])
        self.std = payload.get("normalize_std", [0.229, 0.224, 0.225])

        model = torchvision.models.resnet18(weights=None)
        model.fc = torch.nn.Linear(model.fc.in_features, len(self.idx_to_class))
        model.load_state_dict(payload["state_dict"])
        model.eval()
        self.model = model

    def _prep(self, crop_bgr: Any) -> Any:
        """单张裁剪图 -> NCHW float32 张量(未扩 batch 维)."""
        import cv2
        import numpy as np

        img = cv2.resize(crop_bgr, (self.img_size, self.img_size), interpolation=cv2.INTER_LINEAR)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        img = (img - np.asarray(self.mean, dtype=np.float32)) / np.asarray(self.std, dtype=np.float32)
        return np.transpose(img, (2, 0, 1))

    def predict_batch(self, crops_bgr: list[Any]) -> list[_ColorPrediction]:
        """多张裁剪图堆成一个 batch 一次前向, 省掉逐张的 kernel 调度开销."""
        import numpy as np
        import torch

        if not crops_bgr:
            return []
        tensor = torch.from_numpy(np.stack([self._prep(c) for c in crops_bgr]))
        with torch.no_grad():
            probs = torch.softmax(self.model(tensor), dim=1)
        confs, idxs = probs.max(dim=1)
        return [
            _ColorPrediction(label=self.idx_to_class.get(int(i), "other"), confidence=float(c))
            for i, c in zip(idxs.tolist(), confs.tolist())
        ]

    def predict(self, crop_bgr: Any) -> _ColorPrediction | None:
        return self.predict_batch([crop_bgr])[0]


class BinColorService:
    name = "resnet18-bin-color"

    def __init__(self, checkpoint: str | Path | None = None) -> None:
        self.checkpoint = Path(checkpoint or settings.bin_color_model)
        self._loaded = False
        self.errors: list[str] = []
        self.labels: list[str] = []
        self.service: Any = None
        self._attempted = False
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        """首次真正需要桶体颜色分类时才导入 torch 并反序列化权重。"""
        if self._attempted:
            return
        with self._lock:
            if self._attempted:
                return
            self._attempted = True
            if not self.checkpoint.exists():
                self.errors.append(f"权重不存在：{self.checkpoint}")
                return
            try:
                self.service = _ResNet18Classifier(self.checkpoint)
                self._loaded = True
                self.labels = sorted(self.service.idx_to_class.values())
            except Exception as exc:  # noqa: BLE001 - torch 未安装或权重损坏时静默降级
                self.errors.append(f"{type(exc).__name__}: {exc}")

    @property
    def loaded(self) -> bool:
        self._ensure_loaded()
        return self._loaded

    def describe(self, *, initialize: bool = False) -> dict[str, Any]:
        """自述状态; 默认只报告是否已初始化, 不触发权重加载 (看板轮询零成本)."""
        if initialize:
            self._ensure_loaded()
        return {
            "engine": self.name,
            "loaded": self._loaded,
            "lazy": not self._attempted,
            "checkpoint": str(self.checkpoint),
            "labels": self.labels,
            "errors": self.errors,
        }

    def classify_crops(
        self, image_bgr: Any, bboxes: list[tuple[float, float, float, float]]
    ) -> list[dict[str, Any] | None]:
        """批量给多个归一化 bbox 分类; 返回与 bboxes 对齐的 list, 无效/失败槽位为 None."""
        results: list[dict[str, Any] | None] = [None] * len(bboxes)
        self._ensure_loaded()
        if not self._loaded or image_bgr is None or not bboxes:
            return results
        height, width = image_bgr.shape[:2]
        crops: list[Any] = []
        slots: list[int] = []
        for i, bbox in enumerate(bboxes):
            x1 = max(0, int(bbox[0] * width))
            y1 = max(0, int(bbox[1] * height))
            x2 = min(width, int(bbox[2] * width))
            y2 = min(height, int(bbox[3] * height))
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            slots.append(i)
            crops.append(image_bgr[y1:y2, x1:x2])
        # 分类失败直接抛给检测主链路: 桶色证据是派单/核销的判据,
        # 静默降级等于产出缺证据工单还假装正常, 宁可本帧报错
        predictions = self.service.predict_batch(crops)
        for slot, prediction in zip(slots, predictions):
            label = str(prediction.label).lower()
            bin_key, bin_name = BIN_TYPES.get(label, ("other", f"未知({label})"))
            results[slot] = {
                "label": label,
                "label_name": COLOR_NAMES.get(label, label),
                "confidence": round(float(prediction.confidence), 3),
                "bin_type": bin_key,
                "bin_type_name": bin_name,
            }
        return results

    def classify_crop(self, image_bgr: Any, bbox: tuple[float, float, float, float]) -> dict[str, Any] | None:
        """按归一化 bbox 裁剪后分类, 返回 {label, confidence, bin_type, bin_type_name}."""
        return self.classify_crops(image_bgr, [bbox])[0]
