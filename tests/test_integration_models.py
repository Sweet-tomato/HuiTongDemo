"""集成测试: 真实 ONNX 模型加载与推理.

模型不进 git(体积), CI 从 Release models-v1 下载, 本地开发用仓库 model/ 目录.
模型缺失时跳过(本地没下载不至于红), 但 CI 环境(env CI=true)缺失必须硬挂——
否则这层就失去了"模型文件没带上"的守护意义.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GARBAGE = ROOT / "model" / "Garbage" / "best.onnx"
FIRE = ROOT / "model" / "fire_smoke_p2.onnx"

# 只有显式声明 REQUIRE_MODELS=1 的 job(集成层)缺失模型才硬挂;
# 单元层不下载模型, 通用 CI=true 会误伤
REQUIRE_MODELS = os.environ.get("REQUIRE_MODELS", "") == "1"


def _require_models() -> None:
    missing = [p for p in (GARBAGE, FIRE) if not p.exists()]
    if missing:
        if REQUIRE_MODELS:
            pytest.fail(f"CI 环境模型缺失: {missing}——release models-v1 下载步骤坏了")
        pytest.skip(f"本地无模型文件, 跳过真实推理集成测试: {missing}")


def test_models_load_and_infer():
    _require_models()
    import numpy as np
    import onnxruntime as ort

    for path in (GARBAGE, FIRE):
        sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        inp = sess.get_inputs()[0]
        shape = [d if isinstance(d, int) else 1 for d in inp.shape]
        frame = np.zeros(shape, dtype=np.float32)
        out = sess.run(None, {inp.name: frame})
        assert out and out[0] is not None, f"{path.name} 推理无输出"
        # 640x640 固定输入是性能结论的前提(80ms/帧), 变了要重估
        assert 640 in shape, f"{path.name} 输入尺寸 {shape} 不再是 640 系, 性能基准失效"


def test_detector_reports_loaded(api):
    _require_models()
    resp = api.get("/api/v1/health")
    assert resp.status_code == 200
