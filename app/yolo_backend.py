"""YOLOv8 ONNX 推理后端 (本仓库自包含实现).

替代原外部工程提供的 OnnxYoloBackend, 职责一致:
- letterbox 预处理到模型输入尺寸 (保持长宽比, 边缘补 114 灰)
- 解码 Ultralytics YOLOv8 输出 (cxcywh + 各类别分数, 无 objectness)
- 按类别做 NMS, 返回原图像素坐标框

权重约定: Ultralytics 导出的 ONNX, 输入 [1,3,S,S], 输出 [1,4+C,N] 或 [1,N,4+C].
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np


@dataclass
class Prediction:
    """单条检测预测. bbox 为原图像素坐标 (x1, y1, x2, y2)."""

    class_id: int
    confidence: float
    bbox: tuple[float, float, float, float]


class YoloOnnxBackend:
    """加载单个 ONNX 权重并执行推理; 构造失败时 loaded=False."""

    def __init__(self, model_path: str | Path) -> None:
        self.path = Path(model_path)
        self.loaded = False
        try:
            import onnxruntime as ort

            self.session = ort.InferenceSession(str(self.path), providers=["CPUExecutionProvider"])
            inp = self.session.get_inputs()[0]
            self.input_name = inp.name
            # 动态维度(字符串/None)时回退 640, Ultralytics 默认导出尺寸
            self.imgsz = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 640
            self.loaded = True
        except Exception:  # noqa: BLE001 - 单模型加载失败不阻断其余模型
            self.session = None
            self.input_name = ""
            self.imgsz = 640

    def predict(self, image_bgr: Any, conf: float, iou: float) -> list[Prediction]:
        """BGR 图 -> 预测列表. conf 过滤低分, iou 控制 NMS 重叠."""
        if not self.loaded or image_bgr is None:
            return []
        blob, scale, pad_x, pad_y = _letterbox(image_bgr, self.imgsz)
        blob = cv2.cvtColor(blob, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = np.transpose(blob, (2, 0, 1))[np.newaxis, ...]

        raw = self.session.run(None, {self.input_name: blob})[0]
        raw = np.squeeze(raw, axis=0)
        # Ultralytics 输出 (4+C, N); 若维度颠倒则转置为 (N, 4+C)
        if raw.ndim == 2 and raw.shape[0] < raw.shape[1]:
            raw = raw.T
        if raw.ndim != 2 or raw.shape[1] <= 4:
            return []

        scores = raw[:, 4:]
        class_ids = np.argmax(scores, axis=1)
        confidences = scores[np.arange(len(scores)), class_ids]
        keep = confidences >= conf
        if not np.any(keep):
            return []

        boxes = _cxcywh_to_xyxy(raw[keep, :4])
        # letterbox 坐标 -> 原图坐标
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / scale
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / scale
        h, w = image_bgr.shape[:2]
        boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, w)
        boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, h)
        class_ids = class_ids[keep]
        confidences = confidences[keep]

        predictions: list[Prediction] = []
        for cid in np.unique(class_ids):
            mask = class_ids == cid
            cls_boxes = boxes[mask]
            cls_confs = confidences[mask]
            # cv2.dnn.NMSBoxes 需要 xywh 格式
            xywh = np.column_stack(
                [cls_boxes[:, 0], cls_boxes[:, 1], cls_boxes[:, 2] - cls_boxes[:, 0], cls_boxes[:, 3] - cls_boxes[:, 1]]
            )
            indices = cv2.dnn.NMSBoxes(xywh.tolist(), cls_confs.tolist(), conf, iou)
            for idx in np.array(indices).flatten():
                predictions.append(
                    Prediction(
                        class_id=int(cid),
                        confidence=float(cls_confs[idx]),
                        bbox=tuple(float(v) for v in cls_boxes[idx]),
                    )
                )
        return predictions


def _letterbox(image: Any, size: int) -> tuple[Any, float, float, float]:
    """等比缩放并补灰边到 size x size. 返回 (画布, 缩放比, x 补边, y 补边)."""
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    new_w, new_h = max(1, round(w * scale)), max(1, round(h * scale))
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    pad_x, pad_y = (size - new_w) // 2, (size - new_h) // 2
    canvas[pad_y : pad_y + new_h, pad_x : pad_x + new_w] = resized
    return canvas, scale, float(pad_x), float(pad_y)


def _cxcywh_to_xyxy(boxes: np.ndarray) -> np.ndarray:
    """(cx, cy, w, h) -> (x1, y1, x2, y2), 输入输出均为 float 数组."""
    out = np.empty_like(boxes, dtype=np.float32)
    out[:, 0] = boxes[:, 0] - boxes[:, 2] / 2
    out[:, 1] = boxes[:, 1] - boxes[:, 3] / 2
    out[:, 2] = boxes[:, 0] + boxes[:, 2] / 2
    out[:, 3] = boxes[:, 1] + boxes[:, 3] / 2
    return out
