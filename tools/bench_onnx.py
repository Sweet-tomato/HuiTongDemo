"""多 ONNX 模型推理: 串行 vs 并行 session.run 的墙钟对比.

在目标容器里运行 (挂载仓库到 /app, 模型权重需已挂载):
    docker run --rm -v /mnt/d/Rust/HuiTongDemo:/app:ro -w /app \
        huitong-demo:test python tools/bench_onnx.py

回答的问题: "多个检测模型串行推理 vs 并行推理差多少"——这是 OnnxDetector
detect() 采用 ThreadPoolExecutor 并行 infer_blob 的实测依据. 部署机核数
不同结论会变, 换环境先跑一遍再判断收益.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import onnxruntime as ort

FILES = ["model/Garbage/best.onnx", "model/fire_smoke_p2.onnx"]
ITERS = 6


def main() -> None:
    sessions = [ort.InferenceSession(f, providers=["CPUExecutionProvider"]) for f in FILES]
    names = [s.get_inputs()[0].name for s in sessions]
    blob = np.random.rand(1, 3, 640, 640).astype(np.float32)

    def run(i: int) -> None:
        sessions[i].run(None, {names[i]: blob})

    for i in range(len(sessions)):  # warmup
        run(i)

    t0 = time.perf_counter()
    for _ in range(ITERS):
        for i in range(len(sessions)):
            run(i)
    seq = (time.perf_counter() - t0) / ITERS

    with ThreadPoolExecutor(max_workers=len(sessions)) as pool:
        t0 = time.perf_counter()
        for _ in range(ITERS):
            list(pool.map(run, range(len(sessions))))
        par = (time.perf_counter() - t0) / ITERS

    print(f"cpu_count={os.cpu_count()}")
    print(f"sequential: {seq * 1000:.0f} ms/frame")
    print(f"parallel  : {par * 1000:.0f} ms/frame  ({seq / par:.2f}x)")


if __name__ == "__main__":
    main()
