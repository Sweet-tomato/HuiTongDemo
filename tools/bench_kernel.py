"""进程内 Rust 扩展（PyO3） vs 纯 Python：同一算法的真实加速比。

前置：先用 maturin 构建 wheel 并安装：
    docker run --rm -v /mnt/d/Rust/HuiTongDemo/tools/bench/huitong_rs:/io \
        ghcr.io/pyo3/maturin build --release -i python3.11
然后：
    docker run --rm -v /mnt/d/Rust/HuiTongDemo:/src --workdir /src huitong-demo:test \
        sh -c "uv pip install --system tools/bench/huitong_rs/target/wheels/huitong_rs-*.whl \
               && python tools/bench_kernel.py"

对比口径：同一组检测，Python 跑 VisionFillEstimator.estimate，
Rust 跑 huitong_rs.estimate_fill（含 Python->Rust 参数封送的成本）。
"""

from __future__ import annotations

import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("SIM_ENABLED", "0")

from app.contracts import Detection
from app.fill_estimate import VisionFillEstimator


def bench(name: str, fn, iters: int) -> float:
    fn()
    fn()
    times = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1e6)
    times.sort()
    p50 = statistics.median(times)
    print(f"{name:56s} p50={p50:9.1f}us")
    return p50


def main() -> None:
    import huitong_rs

    est = VisionFillEstimator()

    # 真实量级：一个拥挤画面 ~6 个桶 + 2 溢出 + 3 落地垃圾
    real_dets = (
        [Detection("bin", 0.9, (0.1 * i, 0.4, 0.1 * i + 0.06, 0.8)) for i in range(6)]
        + [Detection("overflow", 0.91, (0.22, 0.30, 0.45, 0.55)),
           Detection("overflow", 0.83, (0.52, 0.33, 0.66, 0.50))]
        + [Detection("litter", 0.7, (0.2 * i, 0.85, 0.2 * i + 0.05, 0.93)) for i in range(3)]
    )
    real_tuples = [(d.class_key, d.confidence, d.bbox) for d in real_dets]

    # 放大量级：300 桶 × 60 溢出 = 18000 对几何判定（看算法级加速比）
    big_tuples = (
        [("bin", 0.9, (i % 20 * 0.05, i // 20 * 0.05, i % 20 * 0.05 + 0.03, i // 20 * 0.05 + 0.03))
         for i in range(300)]
        + [("overflow", 0.9, (j * 0.01, j * 0.01, j * 0.01 + 0.02, j * 0.01 + 0.02)) for j in range(60)]
        + [("litter", 0.7, (0.0, 0.0, 0.01, 0.01))]
    )
    big_dets = [Detection(k, c, b) for k, c, b in big_tuples]

    print("== 正确性对照（Python 与 Rust 应给出同一结论）==")
    py_r = est.estimate(real_dets)
    rs_r = huitong_rs.estimate_fill(real_tuples)
    print("python:", py_r)
    print("rust  :", rs_r)
    assert rs_r is not None and abs(py_r.value - rs_r[0]) < 1e-6, "结果不一致"

    print("\n== 真实量级（11 个检测）==")
    t_py = bench("Python estimate_fill（含对象遍历）", lambda: est.estimate(real_dets), 5000)
    t_rs = bench("Rust estimate_fill（含参数封送）", lambda: huitong_rs.estimate_fill(real_tuples), 5000)
    print(f"-> 加速比 {t_py / max(t_rs, 0.01):.1f}x；单次省 {t_py - t_rs:.1f}us")

    print("\n== 放大量级（361 个检测，1.8 万对几何判定）==")
    t_py_b = bench("Python estimate_fill", lambda: est.estimate(big_dets), 300)
    t_rs_b = bench("Rust estimate_fill", lambda: huitong_rs.estimate_fill(big_tuples), 300)
    print(f"-> 加速比 {t_py_b / max(t_rs_b, 0.01):.1f}x；单次省 {t_py_b - t_rs_b:.1f}us")

    print("\n参照：进程内空函数调用 ~0.1us；sidecar HTTP 往返 ~291us（bench_ipc 实测）")


if __name__ == "__main__":
    main()
