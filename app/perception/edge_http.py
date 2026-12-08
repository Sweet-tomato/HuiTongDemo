"""HTTP 模式: 把边缘检测委托给独立运行的 Ecoscout 服务 (进程/版本解耦).

调用 Ecoscout 现成接口 `POST /api/detect/base64`, 只用其返回的结构化检测结果,
不共享数据库, 不 import 其代码; 超时或不可用时按配置降级到数字孪生.
"""

from __future__ import annotations

import time
from typing import Any

from app.core.config import settings
from app.core.contracts import Detection, FramePacket
from app.media.imageutil import probe_image_size
# Ecoscout 的 class_id -> 本系统事件键 (见 Ecoscout app/constants.py::ALL_CLASSES)
ECOSCOUT_CLASS_MAP: dict[int, str | None] = {
    0: "bin",       # 垃圾桶
    1: "overflow",  # 垃圾溢出
    2: "litter",    # 散落垃圾
    3: "fire",      # 火焰
    4: "smoke",     # 烟雾
}


class EcoscoutHttpDetector:
    name = "ecoscout-http"

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        client: Any = None,
        persist: bool | None = None,
        with_image: bool | None = None,
    ) -> None:
        self.base_url = (base_url or settings.ecoscout_api).rstrip("/")
        self.timeout = timeout if timeout is not None else settings.ecoscout_api_timeout
        self.persist = settings.ecoscout_persist if persist is None else persist
        self.with_image = settings.ecoscout_with_image if with_image is None else with_image
        self._client = client
        self.calls = 0
        self.errors = 0
        self.last_error: str | None = None
        self.last_latency_ms: float = 0.0
        # 被动健康信号: 每次真实推理调用即一次探活, 看板轮询读缓存而不再发起网络请求
        self._passive_ok: bool | None = None
        self._passive_at: float | None = None
        if self.persist:
            import logging

            logging.getLogger(__name__).warning(
                "ECOSCOUT_PERSIST=1：Ecoscout 会写自己的 alert_records，可能与 demo 台账重复"
            )

    def query_params(self) -> dict[str, str]:
        return {
            "persist": "true" if self.persist else "false",
            "with_image": "true" if self.with_image else "false",
        }

    # ------------------------------------------------------------------ #
    def _http(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def health(self) -> dict[str, Any]:
        """显式探活 (有网络 IO): 只在调用方明确要求时使用, 看板请走 cached_health()."""
        try:
            resp = self._http().get(self.base_url + "/api/status", timeout=self.timeout)
            ok = resp.status_code == 200
            self._passive_ok, self._passive_at = ok, time.monotonic()
            return {"ok": ok, "status_code": resp.status_code, "endpoint": self.base_url}
        except Exception as exc:  # noqa: BLE001
            self._passive_ok, self._passive_at = False, time.monotonic()
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "endpoint": self.base_url}

    def cached_health(self) -> dict[str, Any]:
        """零网络 IO 的健康视图: 由推理调用/显式探活的最近结果被动推断.

        /overview 每 2.5s 轮询一次, 若在这里同步请求 /api/status,
        下游服务黑洞时每次轮询都要白等一个 timeout (默认 2.5s).
        """
        if self._passive_at is None:
            return {"ok": None, "endpoint": self.base_url, "source": "unprobed"}
        age = time.monotonic() - self._passive_at
        return {
            "ok": self._passive_ok,
            "endpoint": self.base_url,
            "source": "passive",
            "age_seconds": round(age, 1),
        }

    def describe(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "endpoint": self.base_url,
            "timeout_seconds": self.timeout,
            "persist": self.persist,
            "with_image": self.with_image,
            "calls": self.calls,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_latency_ms": round(self.last_latency_ms, 1),
        }

    # ------------------------------------------------------------------ #
    def try_detect(self, frame: FramePacket) -> list[Detection] | None:
        """返回 None 表示调用失败 (调用方据此降级), 返回 [] 表示成功但没有目标."""
        image_b64 = self._image_b64(frame)
        if not image_b64:
            return []
        started = time.perf_counter()
        self.calls += 1
        try:
            resp = self._http().post(
                self.base_url + "/api/detect/base64",
                params=self.query_params(),
                json={"image": image_b64},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            payload = resp.json()
            self.last_latency_ms = (time.perf_counter() - started) * 1000
            self.last_error = None
            self._passive_ok, self._passive_at = True, time.monotonic()
            return self._to_detections(payload, self._image_size(image_b64))
        except Exception as exc:  # noqa: BLE001 - 超时/连接失败/HTTP 错误都走降级
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_latency_ms = (time.perf_counter() - started) * 1000
            self._passive_ok, self._passive_at = False, time.monotonic()
            return None

    def detect(self, frame: FramePacket) -> list[Detection]:
        return self.try_detect(frame) or []

    @staticmethod
    def _image_b64(frame: FramePacket) -> str | None:
        """HTTP 模式只接受 base64；原始帧按需编码一次，避免感知层强制 JPEG。"""
        if frame.image_b64:
            return frame.image_b64
        image = getattr(frame, "image", None)
        if image is None:
            return None
        import base64

        import cv2

        ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(getattr(settings, "rtsp_jpeg_quality", 90))])
        if not ok:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()

    @staticmethod
    def _image_size(image_b64: str | None) -> tuple[int, int]:
        """Ecoscout 返回像素坐标, 需要原图尺寸做归一化 (失败则按 1280x720 兜底).

        只解析 JPEG/PNG 头部标记而非 cv2.imdecode 全图: 720p 高熵图可省约 9ms/帧,
        4K 图可省约 79ms/帧, 且不再引入大块像素内存.
        """
        if image_b64:
            try:
                import base64

                payload = image_b64.split(",", 1)[-1]
                # SOF/IHDR 几乎总在文件头几 KB 内: 先只解码头部前缀 (成本与分辨率无关),
                # 解析失败 (如大 EXIF 段把 SOF 推后) 再回退全量解码.
                head_len = (len(payload) // 4) * 4
                for cutoff in (min(head_len, 8192), head_len):
                    if cutoff < 4:
                        continue
                    size = probe_image_size(base64.b64decode(payload[:cutoff]))
                    if size is not None:
                        return size
                    if cutoff == head_len:
                        break
            except Exception:  # noqa: BLE001
                pass
        return 1280, 720



    @staticmethod
    def _to_detections(payload: dict[str, Any], size: tuple[int, int]) -> list[Detection]:
        width, height = max(size[0], 1), max(size[1], 1)
        out: list[Detection] = []
        for item in payload.get("detections") or []:
            class_id = item.get("class_id")
            key = ECOSCOUT_CLASS_MAP.get(int(class_id)) if class_id is not None else None
            if key is None:
                continue
            bbox = item.get("bbox") or [0, 0, 0, 0]
            x1 = min(max(float(bbox[0]) / width, 0.0), 1.0)
            y1 = min(max(float(bbox[1]) / height, 0.0), 1.0)
            x2 = min(max(float(bbox[2]) / width, 0.0), 1.0)
            y2 = min(max(float(bbox[3]) / height, 0.0), 1.0)
            out.append(
                Detection(
                    class_key=key,
                    confidence=round(float(item.get("confidence") or 0.0), 3),
                    bbox=(round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)),
                    model=f"ecoscout:{item.get('source') or 'model'}",
                    bin_color=item.get("bin_color"),
                    bin_type=item.get("bin_type_key"),
                    bin_type_name=item.get("bin_type_name"),
                )
            )
        return out
