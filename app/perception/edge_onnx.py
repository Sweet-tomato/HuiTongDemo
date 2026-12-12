"""真实边缘检测: YOLOv8 ONNX 权重 + 本仓库自包含解码后端.

- 权重: `model/*.onnx`(Ultralytics 导出, 元数据带 `names`)
- 解码: `app/perception/yolo_backend.py:YoloOnnxBackend`；类别映射后统一做 NMS
- 后端: onnxruntime(CPU)+ opencv-python

导入或加载失败时 `loaded=False`, 主链路自动只走数字孪生检测器, 不会阻断启动.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.contracts import Detection, FramePacket
from app.perception.nms import select_boxes
from app.perception.yolo_backend import Candidates, YoloOnnxBackend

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
    并发帧会互相抢线程, 墙钟反而变慢. 默认按 CPU/模型数均分, 上限 2.

    上限 2 是 8 核集中式 8 路并发实测结论: intra-op 2 吞吐 24.2fps/p50 290ms,
    intra-op 4 因线程过订阅吞吐降到 21.2fps/p50 355ms. 单流边缘设备若追求
    单帧最低延迟, 可用 ORT_INTRA_OP_THREADS=4 显式覆盖.
    """
    if override > 0:
        return override
    return max(1, min(2, max(1, cpu_count) // max(1, model_count)))


class OnnxDetector:
    """多模型集成: 垃圾检测模型 + 烟火模型, 桶体再补颜色分类."""

    name = "onnx-yolov8"

    def __init__(self, model_dir: str | Path | None = None, bin_color: Any = None) -> None:
        self.model_dir = Path(model_dir or settings.model_dir)
        self.conf = settings.model_conf_threshold
        self.iou = settings.model_iou_threshold
        self.nms_mode = settings.model_nms_mode
        self.nms_sigma = settings.model_nms_sigma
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
        self.pool_workers = 0
        self._attempted = False
        self._lock = threading.Lock()

    def _ensure_models(self) -> None:
        """首次真正需要真实推理时才创建 ORT session 与线程池（带双重检查锁）。"""
        if self._attempted:
            return
        with self._lock:
            if self._attempted:
                return
            self._attempted = True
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
            # 池大小按"模型数 × 并发站点容量"计算: 站点数取配置,
            # 为 0(不限)时按 4 路估算, 上限 32
            streams = int(getattr(settings, "rtsp_max_streams", 0) or 0)
            capacity = max(1, min(streams or 4, 16))
            self.pool_workers = max(1, min(32, len(self.models) * capacity))
            if len(self.models) > 1:
                self._pool = ThreadPoolExecutor(
                    max_workers=self.pool_workers, thread_name_prefix="onnx-model"
                )

    @property
    def loaded(self) -> bool:
        self._ensure_models()
        return bool(self.models)

    def describe(self, *, initialize: bool = False) -> dict[str, Any]:
        """自述状态; 默认只报告是否已初始化, 不触发模型加载 (看板轮询零成本)."""
        if initialize:
            self._ensure_models()
        return {
            "engine": self.name,
            "loaded": bool(self.models),
            "lazy": not self._attempted,
            "models": [
                {"file": m["file"], "names": m["names"], "mapped": {str(k): v for k, v in m["classes"].items()}}
                for m in self.models
            ],
            "bin_color": self.bin_color.describe(initialize=initialize) if self.bin_color else None,
            "errors": self.errors,
            "conf_threshold": self.conf,
            "iou_threshold": self.iou,
            "nms_mode": self.nms_mode,
            "nms_sigma": self.nms_sigma,
            "ort_intra_threads": self.intra_op_threads,
            "model_pool_workers": self.pool_workers if self._pool else 0,
        }

    def detect(self, frame: FramePacket) -> list[Detection]:
        self._ensure_models()
        image = self._image(frame)
        if image is None:
            return []

        # 每帧只做一次预处理而不是每模型一次. 预处理串行做在并行推理之前,
        # 动态输入模型按实图长边定边长, 同帧内解析结果一致所以仍能共享
        blobs: dict[int, tuple[Any, float, float, float]] = {}
        orig_hw = image.shape[:2]
        for model in self.models:
            backend = model["backend"]
            size = backend.input_size_for(image)
            if size not in blobs:
                blobs[size] = backend.preprocess(image)

        def run_model(model: dict[str, Any]) -> Candidates | None:
            backend = model["backend"]
            blob, scale, pad_x, pad_y = blobs[backend.input_size_for(image)]
            try:
                return backend.infer_candidates(blob, self.conf, scale, pad_x, pad_y, orig_hw)
            except Exception as exc:  # noqa: BLE001 - 单模型推理异常不丢整帧
                logger.warning("模型 %s 推理异常: %s", model["file"], exc, exc_info=True)
                return None

        if self._pool is not None:
            # 复用池: 各 session.run 相互独立且线程安全, 模型间并行缩短墙钟;
            # 池大小按模型数与并发站点容量计算, 上限 32 防止线程无限膨胀
            per_model = list(self._pool.map(run_model, self.models))
        else:
            per_model = [run_model(model) for model in self.models]

        detections = self._merge(per_model, orig_hw)
        bins = [d for d in detections if d.class_key == "bin"]
        if bins and self.bin_color and getattr(self.bin_color, "loaded", False):
            infos = self.bin_color.classify_crops(image, [d.bbox for d in bins])
            for detection, info in zip(bins, infos):
                if info:
                    detection.bin_color = info["label"]
                    detection.bin_type = info["bin_type"]
                    detection.bin_type_name = f"{info['bin_type_name']}（{info['label_name']}桶）"
        return detections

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

    def _merge(self, batches: list[Candidates | None], orig_hw: tuple[int, int]) -> list[Detection]:
        """同一业务类（含不同模型、别名）共用一轮 NMS。只对保留框归一化。"""
        import numpy as np

        groups: dict[str, list[tuple[str, np.ndarray, np.ndarray]]] = {}
        for model, batch in zip(self.models, batches):
            if batch is None:
                continue
            for cid, key in model["classes"].items():
                mask = batch.class_ids == cid
                if mask.any():
                    groups.setdefault(key, []).append((model["file"], batch.boxes[mask], batch.scores[mask]))

        height, width = orig_hw
        detections = []
        for key, parts in groups.items():
            boxes = np.concatenate([boxes for _, boxes, _ in parts])
            scores = np.concatenate([scores for _, _, scores in parts])
            sources = []
            for source, _, part_scores in parts:
                sources.extend([source] * len(part_scores))
            selected = select_boxes(
                boxes, scores, self.conf, self.iou, mode=self.nms_mode,
                sigma=self.nms_sigma, limit=6 if key == "bin" else None,
            )
            for idx, score in selected:
                x1, y1, x2, y2 = boxes[idx].tolist()
                detections.append(Detection(
                    class_key=key, model=sources[idx], confidence=round(score, 3),
                    bbox=(round(x1 / width, 4), round(y1 / height, 4), round(x2 / width, 4), round(y2 / height, 4)),
                ))
        return sorted(detections, key=lambda d: (d.class_key == "bin", -d.confidence))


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

    def describe(self, *, initialize: bool = False) -> dict[str, Any]:
        if self.mode == "http":
            info: dict[str, Any] = {"loaded": True, "models": [], "errors": []}
            if self.http is not None:
                info["http"] = self.http.describe()
                # 看板轮询走零网络 IO 的被动健康视图, 避免下游黑洞时每 2.5s 白等一个 timeout
                info["http"]["health"] = self.http.cached_health()
        elif self.onnx is not None:
            info = self.onnx.describe(initialize=initialize)
        else:
            info = {"loaded": False, "models": [], "errors": ["未启用真实模型"]}
        info["engine"] = self.name
        info["mode"] = self.mode
        info["onnx_loaded"] = bool(info.get("loaded"))
        info["bin_color"] = (
            self.onnx.bin_color.describe(initialize=initialize) if self.onnx is not None and self.onnx.bin_color else info.get("bin_color")
        )
        info["twin"] = getattr(self.twin, "name", "sim")
        return info
