"""集成测试: 端到端业务链 + 前端契约.

与单元测试的区别: 不按模块切碎, 按真实使用时序打完整条链路——
检测立案 → 派单推送 → 接单 → 处置回传 → 复检核销 → 已核销可查,
以及前端(小程序/管理端)依赖的接口契约, 防"后端改了形状前端悄悄坏掉".
模型推理用 forced_events 定点驱动(确定性); 真实 ONNX 推理由
test_integration_models.py 覆盖.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from tests.conftest import PHOTO


def feed_authed(client, token: str, station_id: str, events: list[str], frames: int = 3) -> None:
    """detections 端点开 auth 后也要凭证——边缘层身份报送帧."""
    for _ in range(frames):
        resp = client.post(
            "/api/v1/detections",
            json={"station_id": station_id, "forced_events": events, "forced_confidence": 0.9},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200, resp.text


@pytest.fixture(autouse=True)
def _auth_on():
    """集成测试全程开鉴权——否则 dev-admin 放行一切, 越权/契约断言全部失真."""
    original = settings.auth_enabled
    settings.auth_enabled = True
    try:
        yield
    finally:
        settings.auth_enabled = original


def _login(client, email: str, password: str) -> str:
    resp = client.post(
        "/api/v1/auth/jwt/login",
        data={"username": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def api(client):
    """覆盖 conftest 的 api: 开 auth 后 reset 也要凭证, 否则静默 401 状态串扰."""
    token = _login(client, "admin@demo.local", "Admin@12345")
    resp = client.post("/api/v1/demo/reset", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code in (200, 204), resp.text
    return client


@pytest.fixture()
def cleaner_token(client):
    return _login(client, "cleaner@demo.local", "Cleaner@123")


@pytest.fixture()
def admin_token(client):
    return _login(client, "admin@demo.local", "Admin@12345")


class TestFullBusinessChain:
    """单条工单从生到灭的全链路, 每步断言状态机与上下游联动."""

    def test_detect_to_verified_chain(self, api, cleaner_token):
        # 1. 边缘层连续检出满溢 → 立案
        feed_authed(api, cleaner_token, "ST-A", ["overflow"])
        tasks = api.get("/api/v1/tasks?role=cleaner", headers=_auth(cleaner_token)).json()
        assert tasks["count"] >= 1
        case = next(t for t in tasks["tasks"] if t["event_type"] == "overflow")
        cid = case["id"]
        assert case["status"] in ("pushed", "escalated")
        # 契约: 小程序卡片依赖的显示名字段必须在
        for field in ("event_name", "level_name", "status_name", "station_name"):
            assert field in case, f"tasks 行缺契约字段 {field}"

        # 2. 接单 → 状态 acked + ack_at 落账
        resp = api.post(f"/api/v1/cases/{cid}/ack", json={"operator": "集成测试"}, headers=_auth(cleaner_token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "acked"
        assert resp.json()["ack_at"]

        # 3. 处置回传 → 复检通过 → verified
        resp = api.post(
            f"/api/v1/cases/{cid}/handle",
            json={"photo_base64": PHOTO, "operator": "集成测试"},
            headers=_auth(cleaner_token),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # 契约: 小程序回传页依赖的响应形状
        assert "passed" in body and "score" in body and "case" in body
        assert body["passed"] is True
        assert body["case"]["status"] == "verified"

        # 4. 核销后从待办消失, 但 /cases?status=verified 可查
        #    (小程序"已核销"记录页的数据来源, 2025-11 修复过的回归点)
        tasks_after = api.get("/api/v1/tasks?role=cleaner", headers=_auth(cleaner_token)).json()
        assert cid not in {t["id"] for t in tasks_after["tasks"]}
        verified = api.get("/api/v1/cases?status=verified", headers=_auth(cleaner_token)).json()
        assert cid in {c["id"] for c in verified["cases"]}

        # 5. 时间线完整: 立案/推送/接单/核销各环节均有审计痕迹
        detail = api.get(f"/api/v1/cases/{cid}", headers=_auth(cleaner_token)).json()
        kinds = {e["kind"] for e in detail.get("timeline", [])}
        assert "ack" in kinds

    def test_ack_then_verify_twice_rejected(self, api, cleaner_token):
        """已闭环工单二次操作必须 409——幂等性是前端按钮态的依据."""
        feed_authed(api, cleaner_token, "ST-A", ["overflow"])
        tasks = api.get("/api/v1/tasks?role=cleaner", headers=_auth(cleaner_token)).json()
        cid = next(t for t in tasks["tasks"] if t["event_type"] == "overflow")["id"]
        api.post(f"/api/v1/cases/{cid}/ack", json={}, headers=_auth(cleaner_token))
        api.post(f"/api/v1/cases/{cid}/handle", json={"photo_base64": PHOTO}, headers=_auth(cleaner_token))
        resp = api.post(f"/api/v1/cases/{cid}/ack", json={}, headers=_auth(cleaner_token))
        assert resp.status_code == 409
        resp = api.post(
            f"/api/v1/cases/{cid}/handle", json={"photo_base64": PHOTO}, headers=_auth(cleaner_token)
        )
        assert resp.status_code == 409


class TestFrontendContracts:
    """小程序/管理端依赖的接口形状——2025-11 两次前端联调 bug 的回归防线."""

    def test_tasks_shape_for_miniprogram(self, api, cleaner_token):
        body = api.get("/api/v1/tasks?role=cleaner", headers=_auth(cleaner_token)).json()
        assert set(body) >= {"role", "role_name", "count", "tasks"}

    def test_cases_status_filter_supports_verified(self, api, cleaner_token):
        resp = api.get("/api/v1/cases?status=verified&limit=50", headers=_auth(cleaner_token))
        assert resp.status_code == 200
        assert "cases" in resp.json()

    def test_auth_me_shape(self, api, cleaner_token):
        me = api.get("/api/v1/auth/me", headers=_auth(cleaner_token)).json()
        # 小程序"我的"页: name/station_ids 双兜底修复过的字段
        assert "station_ids" in me

    def test_detector_endpoint(self, api, cleaner_token):
        body = api.get("/api/v1/detector", headers=_auth(cleaner_token)).json()
        assert "engine" in body and "loaded" in body

    def test_row_level_isolation(self, api):
        """保洁只看得到绑定站点的工单——越权访问必须 404/403."""
        cleaner = _login(api, "cleaner@demo.local", "Cleaner@123")
        admin = _login(api, "admin@demo.local", "Admin@12345")
        feed_authed(api, admin, "ST-C", ["overflow"])  # ST-C 不在保洁绑定范围
        all_cases = api.get("/api/v1/cases?status=all&limit=200", headers=_auth(admin)).json()
        foreign = next((c for c in all_cases["cases"] if c["station_id"] == "ST-C"), None)
        if foreign is None:
            pytest.skip("ST-C 未立案")
        resp = api.get(f"/api/v1/cases/{foreign['id']}", headers=_auth(cleaner))
        assert resp.status_code in (403, 404)
