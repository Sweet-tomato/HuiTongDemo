"""真实边缘检测: YOLOv8 ONNX 权重 + 本仓库自包含解码后端.

- 权重: `model/*.onnx`(Ultralytics 导出, 元数据带 `names`)
- 解码: `app/yolo_backend.py:YoloOnnxBackend`
 (letterbox 预处理, YOLOv8 输出解码, 按类 NMS)
- 后端: onnxruntime(CPU)+ opencv-python

导入或加载失败时 `loaded=False`, 主链路自动只走数字孪生检测器, 不会阻断启动.
"""

from __future__ import annotations

import base64
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.contracts import Detection, FramePacket
from app.perception.yolo_backend import YoloOnnxBackend
logger = logging.getLogger(__name__)

# Ultralytics 类别名 -> 本系统事件键 (bin 表示桶体, 只做颜色/类型标注, 不单独告警)
_NAME_TO_KEY: dict[str, str | None] = {
    "fire": "fire",
    "flame": "fire",
    "smoke": "smoke",
    "overflow": "overflow",
    "garbage": "litter",
    "litter": "litter",
    "trash": "litter",
    "waste": "litter",
    "mixed": "mixed_waste",
    "mixedwaste": "mixed_waste",
    "person": "dumping",
    "garbagebin": "bin",
    "bin": "bin",
    "trashbin": "bin",
}


def _normalize(name: str) -> str:
    # 部分导出工具会把 BOM 以字面 "\ufeff" 文本写进 ONNX names,
    return re.sub(r"[^a-z]", "", name.replace("\\ufeff", "").lower())


def resolve_ort_threads(cpu_count: int, model_count: int, override: int = 0) -> int:
    """给每个 ONNX session 分配 intra-op 线程数.

    端侧常见 4~8 核, 同时跑 2~3 个模型; 若每个 session 都默认吃满所有核,
    并发帧会互相抢线程, 墙钟反而变慢. 默认按 CPU/模型数均分, 上限 4.
    """
    if override > 0:
        return override
    return max(1, min(4, max(1, cpu_count) // max(1, model_count)))


class OnnxDetector:
    """多模型集成: 垃圾检测模型 + 烟火模型, 桶体再补颜色分类."""

    name = "onnx-yolov8"

    def __init__(self, model_dir: str | Path | None = None, bin_color: Any = None) -> None:
        self.model_dir = Path(model_dir or settings.model_dir)
        self.conf = settings.model_conf_threshold
        self.iou = settings.model_iou_threshold
        self.bin_color = bin_color
        self.models: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.backend_name = "app.yolo_backend.YoloOnnxBackend"
        self.intra_op_threads = resolve_ort_threads(
            os.cpu_count() or 2,
            len(settings.model_files),
            settings.ort_intra_op_threads,
        )
        self._pool: ThreadPoolExecutor | None = None
        for filename in settings.model_files:
            path = self.model_dir / filename
            if not path.exists():
                self.errors.append(f"{filename}: 文件不存在")
                continue
            try:
                backend = YoloOnnxBackend(
                    path,
                    intra_op_threads=self.intra_op_threads,
                    inter_op_threads=settings.ort_inter_op_threads,
                )
                names = backend.names
                class_map = {
                    cid: _NAME_TO_KEY.get(_normalize(name)) for cid, name in names.items()
                }
                class_map = {cid: key for cid, key in class_map.items() if key}
                if not backend.loaded or not class_map:
                    self.errors.append(f"{filename}: 加载失败或类别无法映射")
                    continue
                self.models.append(
                    {"file": filename, "backend": backend, "classes": class_map, "names": names}
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("加载检测模型 %s 失败: %s", path, exc, exc_info=True)
                self.errors.append(f"{filename}: {type(exc).__name__}: {exc}")
        # 池大小按"模型数 × 并发站点容量"计算: 原先仅用模型数做上限, 多路 RTSP
        # 站点并发时推理会被串行化; 站点数取配置, 为 0(不限)时按 4 路估算, 上限 32
        streams = int(getattr(settings, "rtsp_max_streams", 0) or 0)
        capacity = max(1, min(streams or 4, 16))
        self.pool_workers = max(1, min(32, len(self.models) * capacity))
        if len(self.models) > 1:
            # 每帧复用一个池: 避免 10fps 下每秒创建/销毁多线程池
            self._pool = ThreadPoolExecutor(
                max_workers=self.pool_workers, thread_name_prefix="onnx-model"
            )

    @property
    def loaded(self) -> bool:
        return bool(self.models)

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "loaded": self.loaded,
            "models": [
                {"file": m["file"], "names": m["names"], "mapped": {str(k): v for k, v in m["classes"].items()}}
                for m in self.models
            ],
            "bin_color": self.bin_color.describe() if self.bin_color else None,
            "errors": self.errors,
            "conf_threshold": self.conf,
            "iou_threshold": self.iou,
            "ort_intra_threads": self.intra_op_threads,
            "model_pool_workers": self.pool_workers if self._pool else 0,
        }

    def detect(self, frame: FramePacket) -> list[Detection]:
        image = self._image(frame)
        if image is None:
            return []
        height, width = image.shape[:2]

        # 每帧只做一次预处理而不是每模型一次. 预处理串行做在并行推理之前,
        # 动态输入模型按实图长边定边长, 同帧内解析结果一致所以仍能共享
        blobs: dict[int, tuple[Any, float, float, float]] = {}
        orig_hw = image.shape[:2]
        for model in self.models:
            backend = model["backend"]
            size = backend.input_size_for(image)
            if size not in blobs:
                blobs[size] = backend.preprocess(image)

        def run_model(model: dict[str, Any]) -> list[Any]:
            backend = model["backend"]
            blob, scale, pad_x, pad_y = blobs[backend.input_size_for(image)]
            try:
                return backend.infer_blob(blob, self.conf, self.iou, scale, pad_x, pad_y, orig_hw)
            except Exception as exc:  # noqa: BLE001 - 单模型推理异常不丢整帧
                logger.warning("模型 %s 推理异常: %s", model["file"], exc, exc_info=True)
                return []

        if self._pool is not None:
            # 复用池: 各 session.run 相互独立且线程安全, 模型间并行缩短墙钟;
            # 池大小按模型数与并发站点容量计算, 上限 32 防止线程无限膨胀
            per_model = list(self._pool.map(run_model, self.models))
        else:
            per_model = [run_model(model) for model in self.models]

        found: list[Detection] = []
        bins: list[Detection] = []
        for model, predictions in zip(self.models, per_model):
            for pred in predictions:
                key = model["classes"].get(int(pred.class_id))
                if key is None:
                    continue
                x1, y1, x2, y2 = [float(v) for v in pred.bbox]
                detection = Detection(
                    class_key=key,
                    confidence=round(float(pred.confidence), 3),
                    bbox=(
                        round(x1 / width, 4),
                        round(y1 / height, 4),
                        round(x2 / width, 4),
                        round(y2 / height, 4),
                    ),
                    model=model["file"],
                )
                if key == "bin":
                    bins.append(detection)
                else:
                    found.append(detection)

        # 先按置信度截断再分类: 与 _merge 的"桶体最多留 6 个"保持一致,
        # 避免给注定被丢弃的桶再做一次前向 (多桶画面下省 20~40% 分类耗时)
        bins.sort(key=lambda d: d.confidence, reverse=True)
        bins = bins[:6]
        # 桶体颜色分类: 蓝色可回收 / 绿色厨余 / 红色有害 / 灰色其他.
        # 全部裁剪一次前向, 比每桶单独 forward 快 ~5-6 倍
        infos = (
            self.bin_color.classify_crops(image, [d.bbox for d in bins])
            if self.bin_color and getattr(self.bin_color, "loaded", False)
            else [None] * len(bins)
        )
        for detection, info in zip(bins, infos):
            if info:
                detection.bin_color = info["label"]
                detection.bin_type = info["bin_type"]
                detection.bin_type_name = f"{info['bin_type_name']}（{info['label_name']}桶）"
            found.append(detection)
        return self._merge(found)

    @staticmethod
    def _image(frame: FramePacket) -> Any:
        """优先使用感知层直通的原始帧，避免 JPEG/base64 往返损耗。"""
        image = getattr(frame, "image", None)
        if image is not None:
            return image
        return OnnxDetector._decode(frame.image_b64)

    @staticmethod
    def _decode(image_b64: str | None) -> Any:
        if not image_b64:
            return None
        import cv2
        import numpy as np

        payload = image_b64.split(",", 1)[-1]
        try:
            buf = np.frombuffer(base64.b64decode(payload), dtype=np.uint8)
        except ValueError:
            # 畸形 base64 (binascii.Error 是 ValueError 子类) 按"无图"处理,
            return None
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)

    @staticmethod
    def _merge(detections: list[Detection]) -> list[Detection]:
        """事件类去重 (同类取最高置信度), 桶体保留全部 (前 6 个, 供颜色/类型展示)."""
        best: dict[str, Detection] = {}
        bins: list[Detection] = []
        for det in detections:
            if det.class_key == "bin":
                bins.append(det)
                continue
            current = best.get(det.class_key)
            if current is None or det.confidence > current.confidence:
                best[det.class_key] = det
        bins.sort(key=lambda d: d.confidence, reverse=True)
        events = sorted(best.values(), key=lambda d: d.confidence, reverse=True)
        return events + bins[:6]


class HybridDetector:
    """主链路检测器, 按 DETECTOR_MODE 选择真实检测路径:

 - local: 本进程 ONNX(仓库内 model/ 权重, 自包含解码)
 - http: POST Ecoscout /api/detect/base64(进程解耦; 超时/失败降级到数字孪生)
 - twin: 纯数字孪生 (无模型环境)
 模拟器帧与剧本注入统一走数字孪生, 避免 CPU 推理拖垮 2s 节拍.
 """

    def __init__(self, twin: Any, onnx: OnnxDetector | None, http: Any = None, mode: str = "local") -> None:
        self.twin = twin
        self.onnx = onnx
        self.http = http
        self.mode = mode
        self.name = f"hybrid({mode}+twin)"

    def detect(self, frame: FramePacket) -> list[Detection]:
        has_image = getattr(frame, "image", None) is not None or bool(frame.image_b64)
        if frame.forced_events or not has_image:
            frame.meta["engine"] = "twin"
            return self.twin.detect(frame)

        if self.mode == "http" and self.http is not None:
            detections = self.http.try_detect(frame)
            if detections is not None:
                frame.meta["engine"] = "http"
                return detections
            # 超时 / 连接失败 / HTTP 错误: 本帧降级, 主链路继续
            frame.meta["engine"] = "twin(http-degraded)"
            frame.meta["degraded_reason"] = self.http.last_error
            return self.twin.detect(frame)

        if self.onnx is not None and self.onnx.loaded:
            frame.meta["engine"] = "onnx"
            return self.onnx.detect(frame)

        frame.meta["engine"] = "twin"
        return self.twin.detect(frame)

    def describe(self) -> dict[str, Any]:
        if self.mode == "http":
            info: dict[str, Any] = {"loaded": True, "models": [], "errors": []}
            if self.http is not None:
                info["http"] = self.http.describe()
                info["http"]["health"] = self.http.health()
        elif self.onnx is not None:
            info = self.onnx.describe()
        else:
            info = {"loaded": False, "models": [], "errors": ["未启用真实模型"]}
        info["engine"] = self.name
        info["mode"] = self.mode
        info["onnx_loaded"] = bool(self.onnx and self.onnx.loaded)
        info["bin_color"] = (
            self.onnx.bin_color.describe() if self.onnx is not None and self.onnx.bin_color else info.get("bin_color")
        )
        info["twin"] = getattr(self.twin, "name", "sim")
        return info
