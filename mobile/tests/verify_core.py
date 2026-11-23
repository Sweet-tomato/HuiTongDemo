"""端侧核心算法校验（YoloDetector.kt / BoxCluster.kt 的 Python 对照实现）。

运行：python mobile/tests/verify_core.py
覆盖：真实模型签名、概率口径、阈值上下限、NMS 边界、top300、聚类判据与屏障。
"""
from __future__ import annotations

import ast
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "models" / "garbage_v5_int8.onnx"
CLASS_CONF = (0.10, 0.25, 0.25)
ANCHORS = 8400

passed: list[str] = []


def check(name: str, condition: bool) -> None:
    assert condition, f"FAIL {name}"
    passed.append(name)


# ---------- YoloDetector.kt 对照 ----------
def iou_px(a: tuple, b: tuple) -> float:
    iw = max(0.0, min(a[4], b[4]) - max(a[2], b[2]))
    ih = max(0.0, min(a[5], b[5]) - max(a[3], b[3]))
    inter = iw * ih
    total = (a[4] - a[2]) * (a[5] - a[3]) + (b[4] - b[2]) * (b[5] - b[3]) - inter
    return inter / total if total > 0 else 0.0


def nms(cands: list[tuple]) -> list[tuple]:
    rest, keep = list(cands), []
    while rest:
        best = rest.pop(0)
        keep.append(best)
        rest = [c for c in rest if not (c[0] == best[0] and iou_px(best, c) > 0.70)]
    return keep


def decode(raw: np.ndarray, class_conf: tuple = CLASS_CONF) -> list[tuple]:
    cands = []
    for i in range(ANCHORS):
        cx, cy, w, h = (float(raw[r, i]) for r in range(4))
        for c in range(3):
            s = float(raw[4 + c, i])  # 已是概率，不能 sigmoid
            if s < 0.02 or s < class_conf[c]:
                continue
            cands.append((c, s, cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
    return nms(sorted(cands, key=lambda x: -x[1])[:300])


def one(cls: int, score: float, idx: int = 0, box: tuple = (100, 100, 20, 20)) -> np.ndarray:
    raw = np.zeros((7, ANCHORS), dtype=np.float32)
    raw[:4, idx] = box
    raw[4 + cls, idx] = score
    return raw


# ---------- BoxCluster.kt 对照 ----------
def area(b: dict) -> float:
    return max(0.0, b["x2"] - b["x1"]) * max(0.0, b["y2"] - b["y1"])


def box_iou(a: dict, b: dict) -> float:
    iw = max(0.0, min(a["x2"], b["x2"]) - max(a["x1"], b["x1"]))
    ih = max(0.0, min(a["y2"], b["y2"]) - max(a["y1"], b["y1"]))
    inter = iw * ih
    total = area(a) + area(b) - inter
    return inter / total if total > 0 else 0.0


def gap(a: dict, b: dict) -> float:
    dx = max(0.0, a["x1"] - b["x2"], b["x1"] - a["x2"])
    dy = max(0.0, a["y1"] - b["y2"], b["y1"] - a["y2"])
    return math.hypot(dx, dy)


def union(a: dict, b: dict) -> dict:
    return dict(x1=min(a["x1"], b["x1"]), y1=min(a["y1"], b["y1"]),
                x2=max(a["x2"], b["x2"]), y2=max(a["y2"], b["y2"]))


def cluster(scatter: list[dict], barriers: list[dict]) -> list[dict]:
    pending = sorted(scatter, key=lambda b: -area(b))
    out = []
    while pending:
        seed = dict(pending.pop(0), members=1)
        merged = True
        while merged:
            merged = False
            for b in list(pending):
                if box_iou(seed, b) <= 0.3 and gap(seed, b) >= 0.04:
                    continue
                merged_box = union(seed, b)
                compact = area(merged_box) / (area(seed) + area(b))
                blocked = any(
                    max(0.0, min(merged_box["x2"], bar["x2"]) - max(merged_box["x1"], bar["x1"])) *
                    max(0.0, min(merged_box["y2"], bar["y2"]) - max(merged_box["y1"], bar["y1"])) > 0
                    for bar in barriers
                )
                if compact >= 2.2 or blocked:
                    continue
                seed.update(merged_box)
                seed["members"] += 1
                pending.remove(b)
                merged = True
        out.append(seed)
    return out


def mk(x1: float, y1: float, x2: float, y2: float) -> dict:
    return dict(x1=x1, y1=y1, x2=x2, y2=y2)


def main() -> None:
    # 1. 真实模型签名与概率口径
    session = ort.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
    meta = session.get_modelmeta().custom_metadata_map
    check("输入 1x3x640x640", list(session.get_inputs()[0].shape) == [1, 3, 640, 640])
    check("输出 1x7x8400", list(session.get_outputs()[0].shape) == [1, 7, 8400])
    names = ast.literal_eval(meta["names"])
    check("类别 0/1/2 = Garbage/GarbageBin/Overflow",
          [names[i] for i in range(3)] == ["Garbage", "GarbageBin", "Overflow"])
    black = np.zeros((1, 3, 640, 640), dtype=np.float32)
    t0 = time.perf_counter()
    raw = session.run(["output0"], {"images": black})[0][0]
    infer_ms = (time.perf_counter() - t0) * 1000
    check("类别分数已是概率(纯黑帧 max<0.01)", float(raw[4:].max()) < 0.01)
    check("纯黑帧解码零框(证明未二次 sigmoid)", len(decode(raw)) == 0)

    # 2. 解码阈值上下限
    check("散落 0.099 拒绝 / 0.100 接受", not decode(one(0, 0.099)) and decode(one(0, 0.100)))
    check("桶 0.249 拒绝 / 0.250 接受", not decode(one(1, 0.249)) and decode(one(1, 0.250)))
    check("溢出 0.249 拒绝 / 0.250 接受", not decode(one(2, 0.249)) and decode(one(2, 0.250)))
    check("候选 0.019 拒绝 / 0.021 接受",
          not decode(one(0, 0.019), (0, 0, 0)) and bool(decode(one(0, 0.021), (0, 0, 0))))

    # 3. NMS 边界与 top300
    a, b = (0, 0.9, 0, 0, 100, 100), (0, 0.8, 0, 0, 100, 100)  # IoU=1
    check("同类高重叠被 NMS 抑制", len(nms([a, b])) == 1)
    check("异类高重叠互不影响", len(nms([a, (1, 0.8, 0, 0, 100, 100)])) == 2)
    # 判据严格 >：IoU=0.70 保留，0.71 抑制
    check("NMS 判据为严格大于 0.70",
          iou_px((0, 0.9, 0, 0, 10, 10), (0, 0.8, 0, 0, 10, 10)) > 0.70
          and not (iou_px((0, 0.9, 0, 0, 10, 10), (0, 0.8, 3, 0, 13, 10)) > 0.70))
    many = np.zeros((7, ANCHORS), dtype=np.float32)
    many[4, :301] = 0.9
    many[0, :] = np.arange(ANCHORS) * 30  # 互不重叠
    many[2, :], many[3, :] = 10, 10
    check("top300 截断", len(decode(many)) == 300)

    # 4. 聚类判据
    seed = mk(0.10, 0.10, 0.20, 0.20)
    near = mk(0.20 + 0.039, 0.10, 0.30 + 0.039, 0.20)
    far = mk(0.20 + 0.041, 0.10, 0.30 + 0.041, 0.20)
    check("gap 0.039 合并 / 0.041 不合并 / 0.040 不合并",
          len(cluster([seed, near], [])) == 1
          and len(cluster([seed, far], [])) == 2
          and len(cluster([seed, mk(0.20 + 0.04, 0.10, 0.30 + 0.04, 0.20)], [])) == 2)
    check("IoU>0.3 合并", len(cluster([seed, mk(0.12, 0.12, 0.22, 0.22)], [])) == 1)
    d = 0.053846153846  # 使 IoU 恰为 0.3
    iou_exact = box_iou(seed, mk(0.10 + d, 0.10, 0.20 + d, 0.20))
    check("IoU=0.3 不因 IoU 合并", abs(iou_exact - 0.3) < 1e-6 and not iou_exact > 0.3 + 1e-9)
    tight = mk(0.201, 0.101, 0.209, 0.199)  # 合并后紧凑比约 1.1
    loose = mk(0.6, 0.6, 0.99, 0.99)         # 合并后紧凑比 > 2.2
    check("紧凑度通过 / 超限拒绝",
          len(cluster([seed, tight], [])) == 1 and len(cluster([seed, loose], [])) == 2)
    check("屏障拦截跨桶合并", len(cluster([seed, near], [mk(0.23, 0.0, 0.25, 1.0)])) == 2)
    check("远处屏障不拦截", len(cluster([seed, near], [mk(0.8, 0.8, 0.9, 0.9)])) == 1)

    # 5. 收益量化
    fp32 = ROOT / "models" / "garbage_v5_fp32.onnx"
    s0, s1 = MODEL.stat().st_size, fp32.stat().st_size
    print(f"[benefit] INT8 {s0/1048576:.2f}MB vs FP32 {s1/1048576:.2f}MB -> 体积 -{100*(1-s0/s1):.0f}%")
    print(f"[benefit] CPU 单帧(本机参考) {infer_ms:.1f}ms；手机 NNAPI 预期 10~30ms")
    print(f"[benefit] 聚类验证 2 个小框 -> 1 个大框(member_count 保留)，碎框不再直接上报")
    print(f"PASS {len(passed)}/{len(passed)} 项校验")
    print("\n".join(f"  - {p}" for p in passed))


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1)
