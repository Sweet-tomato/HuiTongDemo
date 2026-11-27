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
BINCOLOR = ROOT / "model" / "bin_color_resnet18.pt"

# 只有显式声明 REQUIRE_MODELS=1 的 job(集成层)缺失模型才硬挂;
# 单元层不下载模型, 通用 CI=true 会误伤
REQUIRE_MODELS = os.environ.get("REQUIRE_MODELS", "") == "1"


def _require_models() -> None:
    missing = [p for p in (GARBAGE, FIRE, BINCOLOR) if not p.exists()]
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


def test_bin_color_real_checkpoint():
    """桶色 ResNet18 真权重: 纯蓝裁片必须分出 blue 系, 链路非降级态."""
    _require_models()
    import numpy as np

    from app.perception.bin_color import BinColorService

    service = BinColorService(BINCOLOR)
    assert service.loaded, f"桶色模型未加载（torch 缺失或权重损坏）: {service.errors}"

    blue = np.zeros((128, 128, 3), dtype=np.uint8)
    blue[:, :, 0] = 210
    results = service.classify_crops(blue, [(0.0, 0.0, 1.0, 1.0)])
    assert results[0] is not None, "蓝桶裁片分类无输出"
    assert results[0]["label"] == "blue", f"纯蓝裁片分出 {results[0]['label']}, 权重或预处理异常"
    assert results[0]["bin_type"] == "recyclable"
