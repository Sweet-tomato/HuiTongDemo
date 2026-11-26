"""进程级运行时调优。

端侧同一台机器上跑着三份 CPU 负载: ffmpeg 解码子进程、ONNX Runtime 线程池、
以及零星的 OpenCV 调用。OpenCV 默认按核数开内部线程, 会让本来已经吃满的核
再叠一层超订, 表现为推理 p95 抖动, 因此这里统一把线程数压到配置值。

设置必须尽早执行 (任何 cv2 调用之前), 且进程内只需生效一次。
"""

from __future__ import annotations

import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

_applied = False


def apply_runtime_settings() -> None:
    """幂等地把进程级调优落地: 目前只有 OpenCV 线程数。"""
    global _applied
    if _applied:
        return
    _applied = True

    limit = int(getattr(settings, "opencv_num_threads", 1) or 0)
    if limit <= 0:
        logger.info("OPENCV_NUM_THREADS=0，保留 OpenCV 默认线程数")
        return
    try:
        import cv2
    except Exception:
        return
    try:
        cv2.setNumThreads(limit)
        logger.info("OpenCV 线程数已限制为 %s，避免与 ONNX Runtime 抢核", limit)
    except Exception:
        logger.debug("设置 OpenCV 线程数失败", exc_info=True)
