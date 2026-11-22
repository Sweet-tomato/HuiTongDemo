"""真实边缘检测: 直接复用 Ecoscout 工程的 YOLOv8 ONNX 权重与解码代码.

- 权重: `Ecoscout/app/models/*.onnx`(Ultralytics 导出, 元数据带 `names`)
- 解码: import Ecoscout 的 `app/services/inference.py:OnnxYoloBackend`
 (letterbox 预处理, YOLOv8 输出解码, 按类 NMS), 不重复实现
- 后端: onnxruntime(CPU)+ opencv-python

导入或加载失败时 `loaded=False`, 主链路自动只走数字孪生检测器, 不会阻断启动.
"""

from __future__ import annotations

import base64
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

from .config import settings
from .contracts import Detection, FramePacket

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
    return re.sub(r"[^a-z]", "", name.lower())


def _load_ecoscout_backend() -> Any:
    """按文件路径导入 Ecoscout 的 OnnxYoloBackend, 避免引入其包级依赖."""
    path = Path(settings.ecoscout_root) / "app" / "services" / "inference.py"
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location("ecoscout_inference", path)
        if not spec or not spec.loader:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["ecoscout_inference"] = module
        spec.loader.exec_module(module)
        return module.OnnxYoloBackend
    except Exception:  # noqa: BLE001 - 复用外部工程, 导入失败不应影响主链路
        return None


class OnnxDetector:
    """多模型集成: 垃圾分类模型 + 烟火模型 + 火焰专用模型, 桶体再补颜色分类."""

    name = "onnx-yolov8"

    def __init__(self, model_dir: str | Path | None = None, bin_color: Any = None) -> None:
        self.model_dir = Path(model_dir or settings.model_dir)
        self.conf = settings.model_conf_threshold
        self.iou = settings.model_iou_threshold
        self.bin_color = bin_color
        self.models: list[dict[str, Any]] = []
        self.errors: list[str] = []
        backend_cls = _load_ecoscout_backend()
        if backend_cls is None:
            self.errors.append(f"未找到 Ecoscout 推理代码：{settings.ecoscout_root}")
            return
        self.backend_name = "ecoscout.OnnxYoloBackend"
        for filename in settings.model_files:
            path = self.model_dir / filename
            if not path.exists():
                self.errors.append(f"{filename}: 文件不存在")
                continue
            try:
                backend = backend_cls(path)
                names = self._read_names(path)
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
                self.errors.append(f"{filename}: {type(exc).__name__}: {exc}")

    @staticmethod
    def _read_names(path: Path) -> dict[int, str]:
        """Ultralytics 把 names 写在 ONNX 元数据里, 形如 {0: 'fire', 1: 'smoke'}."""
        import ast

        import onnxruntime as ort

        meta = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]).get_modelmeta()
        raw = meta.custom_metadata_map.get("names", "{}")
        data = ast.literal_eval(raw) if raw.strip().startswith("{") else {}
        return {int(k): str(v) for k, v in data.items()}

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
        }

    def detect(self, frame: FramePacket) -> list[Detection]:
        image = self._decode(frame.image_b64)
        if image is None:
            return []
        height, width = image.shape[:2]
        found: list[Detection] = []
        bins: list[Detection] = []
        for model in self.models:
            for pred in model["backend"].predict(image, self.conf, self.iou):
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

        # 桶体颜色分类: 蓝色可回收 / 绿色厨余 / 红色有害 / 灰色其他
        for detection in bins:
            info = (
                self.bin_color.classify_crop(image, detection.bbox)
                if self.bin_color and getattr(self.bin_color, "loaded", False)
                else None
            )
            if info:
                detection.bin_color = info["label"]
                detection.bin_type = info["bin_type"]
                detection.bin_type_name = f"{info['bin_type_name']}（{info['label_name']}桶）"
            found.append(detection)
        return self._merge(found)

    @staticmethod
    def _decode(image_b64: str | None) -> Any:
        if not image_b64:
            return None
        import cv2
        import numpy as np

        payload = image_b64.split(",", 1)[-1]
        buf = np.frombuffer(base64.b64decode(payload), dtype=np.uint8)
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

 - local: 本进程 ONNX(复用 Ecoscout 权重)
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
        if frame.forced_events or not frame.image_b64:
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
