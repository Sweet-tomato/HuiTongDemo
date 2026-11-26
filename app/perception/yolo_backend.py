"""YOLOv8 ONNX 推理后端 (本仓库自包含实现).

替代原外部工程提供的 OnnxYoloBackend, 职责一致:
- letterbox 预处理到模型输入尺寸 (保持长宽比, 边缘补 114 灰)
- 解码 Ultralytics YOLOv8 输出 (cxcywh + 各类别分数, 无 objectness)
- 按类别做 NMS, 返回原图像素坐标框

权重约定: Ultralytics 导出的 ONNX, 输入 [1,3,S,S], 输出 [1,4+C,N] 或 [1,N,4+C].
"""

from __future__ import annotations

import ast
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass
class Prediction:
    """单条检测预测. bbox 为原图像素坐标 (x1, y1, x2, y2)."""

    class_id: int
    confidence: float
    bbox: tuple[float, float, float, float]


class YoloOnnxBackend:
    """加载单个 ONNX 权重并执行推理; 构造失败时 loaded=False.

    `names` 直接取自推理 session 的元数据 (Ultralytics 把类别表写在
    `custom_metadata_map["names"]`, 形如 {0: 'fire', 1: 'smoke'}),
    避免为读元数据再开第二个 InferenceSession.
    """

    def __init__(
        self,
        model_path: str | Path,
        *,
        intra_op_threads: int = 0,
        inter_op_threads: int = 1,
    ) -> None:
        self.path = Path(model_path)
        self.loaded = False
        self.intra_op_threads = intra_op_threads
        self.inter_op_threads = inter_op_threads
        self.names: dict[int, str] = {}
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            if intra_op_threads > 0:
                options.intra_op_num_threads = intra_op_threads
            if inter_op_threads > 0:
                options.inter_op_num_threads = inter_op_threads
            # 单模型内部按顺序执行, 模型间并行由 OnnxDetector 的共享线程池负责
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            # 端侧与解码进程共存时, 自旋等待会持续烧核; 设 0 让空闲线程让出 CPU
            if int(getattr(settings, "ort_allow_spinning", 1) or 0) == 0:
                for key in ("session.intra_op.allow_spinning", "session.inter_op.allow_spinning"):
                    try:
                        options.add_session_config_entry(key, "0")
                    except Exception:
                        logger.debug("ORT 不支持配置 %s, 忽略", key)
            self.session = ort.InferenceSession(
                str(self.path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            inp = self.session.get_inputs()[0]
            self.input_name = inp.name
            # 动态维度 (字符串/None) 记 None, 推理时按实图尺寸定边长;
            # 固定维度直接取导出值
            self.imgsz = int(inp.shape[2]) if isinstance(inp.shape[2], int) else None
            self.names = self._read_names()
            self.loaded = True
        except Exception as exc:  # noqa: BLE001 - 单模型加载失败不阻断其余模型
            logger.warning("ONNX 加载失败 %s: %s", self.path, exc, exc_info=True)
            self.session = None
            self.input_name = ""
            self.imgsz = 640

    def input_size_for(self, image_bgr: Any) -> int:
        """推理输入边长: 固定输入模型用 ONNX 导出尺寸;
        动态输入按实图长边取 32 倍数并封顶 1280 -- 手机回传照片通常 3-4k 像素,
        若一律压到 640, 小目标 (散落垃圾/烟点) 的细节全部丢失."""
        if self.imgsz:
            return self.imgsz
        import math

        h, w = image_bgr.shape[:2]
        return min(1280, max(32, math.ceil(max(h, w) / 32) * 32))

    def _read_names(self) -> dict[int, str]:
        """从已建立的 session 读 names 元数据; 元数据缺失/畸形时返回空表."""
        try:
            meta = self.session.get_modelmeta()
            raw = meta.custom_metadata_map.get("names", "{}")
            data = ast.literal_eval(raw) if raw.strip().startswith("{") else {}
            return {int(k): str(v) for k, v in data.items()}
        except (ValueError, SyntaxError, TypeError) as exc:
            logger.warning("读取 ONNX names 元数据失败 %s: %s", self.path, exc)
            return {}

    def preprocess(self, image_bgr: Any) -> tuple[Any, float, float, float]:
        """letterbox + BGR->RGB + 归一化 + NCHW, 返回 (blob, scale, pad_x, pad_y).

        输入尺寸相同的多个模型可共享同一份 blob, 避免每模型重复预处理.
        """
        size = self.input_size_for(image_bgr)
        canvas, scale, pad_x, pad_y = _letterbox(image_bgr, size)
        # 一次 C 调用完成 BGR→RGB、/255 与 HWC→CHW: 比 numpy 分离三步少两份全图临时数组,
        # 且输出天然连续, 省掉 ORT 入参的隐式拷贝.
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / 255.0, (size, size), swapRB=True, crop=False)
        return blob, scale, pad_x, pad_y

    def predict(self, image_bgr: Any, conf: float, iou: float) -> list[Prediction]:
        """BGR 图 -> 预测列表. conf 过滤低分, iou 控制 NMS 重叠."""
        if not self.loaded or image_bgr is None:
            return []
        blob, scale, pad_x, pad_y = self.preprocess(image_bgr)
        return self.infer_blob(blob, conf, iou, scale, pad_x, pad_y, image_bgr.shape[:2])

    def infer_blob(
        self,
        blob: Any,
        conf: float,
        iou: float,
        scale: float,
        pad_x: float,
        pad_y: float,
        orig_hw: tuple[int, int],
    ) -> list[Prediction]:
        """对已预处理 blob 执行推理并解码回原图坐标.

        session.run 线程安全 (ONNX Runtime 官方保证), 上层可对多个 backend
        并行调用本方法共享同一 blob.
        """
        try:
            raw = self.session.run(None, {self.input_name: blob})[0]
        except Exception as exc:  # noqa: BLE001 - 单模型推理失败不应拖垮整帧
            logger.warning("ONNX 推理失败 %s: %s", self.path.name, exc, exc_info=True)
            return []

        # 原 axis=0 写法遇到无 batch 维的输出会直接 ValueError
        raw = np.atleast_2d(np.squeeze(raw))
        if raw.ndim == 2:
            expected = 4 + len(self.names) if self.names else 0
            if expected:
                if raw.shape[0] == expected and raw.shape[1] != expected:
                    raw = raw.T  # (4+C, N) -> (N, 4+C)
                elif raw.shape[1] != expected and raw.shape[0] != expected:
                    logger.warning(
                        "YOLO 输出 shape=%s 与类别数 %d 不符 (模型 %s)",
                        raw.shape, len(self.names), self.path.name,
                    )
            elif raw.shape[0] < raw.shape[1]:
                # 无 names 元数据时回退维度启发式
                raw = raw.T
        if raw.ndim != 2 or raw.shape[1] <= 4:
            # 非标准输出静默返回空会让"启动正常但永远检不出"难以排查, 记警告
            logger.warning("YOLO 输出维度异常 shape=%s (模型 %s), 期望 (4+C,N)", raw.shape, self.path.name)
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
        h, w = orig_hw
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
