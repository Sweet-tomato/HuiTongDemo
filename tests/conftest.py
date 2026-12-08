"""pytest 公共夹具: 独立临时库 + 关闭模拟线程, 保证用例可复现."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="huitong-test-"))
os.environ.setdefault("SIM_ENABLED", "0")
os.environ["SIM_INFER_MS"] = "0"
os.environ["HUITONG_DB"] = str(_TMP / "test.db")
os.environ["AUTH_DB"] = str(_TMP / "auth.db")

import pytest  # noqa: E402 环境变量必须先于 app 导入
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

_PHOTO_CACHE: str | None = None


def photo_data_url() -> str:
    """用 Pillow 生成一张合法的 64x64 PNG(data URL), 首次调用后缓存.

 原常量是手写的 1x1 base64, cv2.imdecode 会刷
 ``libpng error: IDAT: incorrect data check`` 并解码失败; 换成真正编码的
 PNG 后, 处置回传才会完整走通 ONNX 的图像解码路径.
 """
    global _PHOTO_CACHE
    if _PHOTO_CACHE is None:
        import base64
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), (188, 188, 188)).save(buffer, format="PNG")
        _PHOTO_CACHE = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return _PHOTO_CACHE


PHOTO = photo_data_url()


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def api(client):
    client.post("/api/v1/demo/reset")
    return client


def feed(client, station_id: str, events: list[str], frames: int = 3, confidence: float = 0.9) -> list[dict]:
    """连续送帧, 模拟边缘层持续检出某事件."""
    out = []
    for _ in range(frames):
        resp = client.post(
            "/api/v1/detections",
            json={
                "station_id": station_id,
                "forced_events": events,
                "forced_confidence": confidence,
            },
        )
        assert resp.status_code == 200, resp.text
        out.append(resp.json())
    # 研判/推送已异步化: 送帧返回仅代表立案, 测试中检查工单/推送状态前必须等后台落地.
    # 落地后把响应里的 pending_review 占位回填为最终动作, 让用例断言的是业务结果而非时序.
    pipeline = client.app.state.ctx.pipeline
    pipeline.wait_reviews()
    store = client.app.state.ctx.store
    for frame in out:
        for case in frame.get("cases", []):
            if case.get("action") != "pending_review":
                continue
            # 优先用后台任务记录的完整结局 (含 merged_from/push 等细节)
            outcome = pipeline.review_outcome(case["case_id"])
            if outcome is not None:
                case.clear()
                case.update(outcome)
                continue
            row = store.get_case(case["case_id"])
            if row is None:
                continue
            if row["status"] == "suppressed":
                case["action"] = "suppressed"
            elif row["pushed_at"]:
                case["action"] = "pushed"
            elif row["status"] == "closed":
                case["action"] = "merged"
            else:
                case["action"] = "reviewed"
    return out
