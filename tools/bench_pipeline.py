"""部署环境基准: 剖析 ingest_frame 各阶段的真实耗时 (µs 级).

在目标容器里运行 (挂载仓库到 /src):
 docker run --rm -v /mnt/d/Rust/HuiTongDemo:/src --workdir /src \
 huitong-demo:test python tools/bench_pipeline.py

回答的问题: "纯 Python 编排层在每帧里到底占多少时间" -- 这是评估 Rust
是否值得引入的实测基线. ONNX/cv2 的重计算本就在 C++ 后端, 不属于
Python 编排层; ONNX 推理占比用 README §10 的实测值 (约 0.8-1s/帧) 对照.
"""

from __future__ import annotations

import base64
import io
import json
import os
import statistics
import time

os.environ.setdefault("SIM_ENABLED", "0")
os.environ["SIM_INFER_MS"] = "0"  # 只测真实代码路径, 剔除人为 sleep
os.environ.setdefault("HUITONG_DB", "/tmp/bench.db")
os.environ.setdefault("AUTH_DB", "/tmp/bench-auth.db")
os.environ.setdefault("AUTH_ENABLED", "0")

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from app.context import build_context
from app.contracts import FramePacket
from app.fill_estimate import VisionFillEstimator
from app.rules import RuleContext
from app.utils import now


def bench(name: str, fn, iters: int = 300) -> float:
    """返回 p50(µs)."""
    fn()
    fn()
    times = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1e6)
    times.sort()
    p50 = statistics.median(times)
    p95 = times[min(int(len(times) * 0.95), len(times) - 1)]
    print(f"{name:48s} p50={p50:9.1f}us  p95={p95:9.1f}us")
    return p50


def main() -> None:
    ctx = build_context()
    pipeline = ctx.pipeline
    store = ctx.store
    estimator = VisionFillEstimator()

    frame = FramePacket(station_id="ST-A", ts=now(), fill_ratio=0.9, phase="day", source="sim")
    frame_forced = FramePacket(
        station_id="ST-A", ts=now(), fill_ratio=0.9, phase="day",
        source="sim", forced_events=("overflow", "litter"),
    )

    print("== 每帧管线各阶段（数字孪生路径，SIM_INFER_MS=0）==")
    t_detect = bench("detector.detect (twin)", lambda: pipeline.detector.detect(frame_forced))
    t_infer = bench("edge.infer (detect+tracker+stat)", lambda: pipeline.edge.infer(
        FramePacket(station_id="ST-A", ts=now(), fill_ratio=0.9, phase="day",
                    source="sim", forced_events=("overflow",))))
    result = pipeline.edge.infer(frame_forced)
    dets = result.detections
    t_enrich = bench("_enrich_detections", lambda: pipeline._enrich_detections(list(dets)))
    t_fill = bench("fill_estimator.estimate", lambda: estimator.estimate(dets))
    t_frame_db = bench("store.add_frame (SQLite insert+JSON)", lambda: store.add_frame(result))
    rule_ctx = RuleContext(
        station_id="ST-A", station_name="南门垃圾分类亭", ts=now(),
        phase="day", lat=23.41, lng=113.72,
    )
    bench("engine.feed (rules)", lambda: pipeline.engine.feed(rule_ctx, dets))
    t_ingest = bench("pipeline.ingest_frame 全链路", lambda: pipeline.ingest_frame(
        FramePacket(station_id="ST-A", ts=now(), fill_ratio=0.9, phase="day",
                    source="sim", forced_events=("overflow",))))

    print("\n== 帧载荷的编解码/序列化（真实 1280x720 JPEG）==")
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (720, 1280, 3), dtype=np.uint8)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82])
    jpg_bytes = jpg.tobytes()
    b64 = base64.b64encode(jpg_bytes).decode()
    print(f"JPEG 尺寸 {len(jpg_bytes)/1024:.0f}KB, base64 {len(b64)/1024:.0f}KB")
    bench("cv2.imencode 1280x720 JPEG", lambda: cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82]), 60)
    bench("cv2.imdecode JPEG", lambda: cv2.imdecode(np.frombuffer(jpg_bytes, np.uint8), cv2.IMREAD_COLOR), 60)
    bench(f"base64.b64encode {len(jpg_bytes)/1024:.0f}KB", lambda: base64.b64encode(jpg_bytes), 60)
    bench(f"base64.b64decode {len(b64)/1024:.0f}KB", lambda: base64.b64decode(b64), 60)
    dets_payload = [{"class_key": d.class_key, "confidence": d.confidence, "bbox": d.bbox} for d in dets]
    bench("json.dumps(小 payload ~1KB)", lambda: json.dumps(dets_payload))
    bench("json.dumps(base64 帧 ~400KB)", lambda: json.dumps({"image": b64}), 60)
    bench("json.loads(base64 帧 ~400KB)", lambda: json.loads('{"image":"' + b64 + '"}'), 60)

    print("\n== 轮询热点：/stations 与 /overview 载荷构建 ==")
    bench("stations_payload()", lambda: pipeline.stations_payload(), 60)
    bench("overview()", lambda: pipeline.overview(), 60)

    print(f"\n汇总：twin 检测 {t_detect:.0f}us / edge.infer {t_infer:.0f}us / ingest_frame {t_ingest:.0f}us")
    print("对照：ONNX 真实推理 README 实测 ~800-1000ms/帧；帧率目标 2s/站 × 8 站")


if __name__ == "__main__":
    main()
