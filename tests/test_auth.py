"""认证与数据隔离: fastapi-users(JWT)+ Casbin(权限)+ user_stations(行级范围)."""

from __future__ import annotations

import pytest

from app.core.config import settings
pytestmark = pytest.mark.anyio


def _login(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/jwt/login", data={"username": email, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": "Bearer " + resp.json()["access_token"]}


@pytest.fixture()
def auth_on(api):
    original = settings.auth_enabled
    settings.auth_enabled = True
    try:
        yield api
    finally:
        settings.auth_enabled = original


def test_requires_login(auth_on):
    assert auth_on.get("/api/v1/cases").status_code == 401
    assert auth_on.get("/api/v1/overview").status_code == 401
    # 运维探针保持开放, 便于负载均衡与监控
    assert auth_on.get("/api/v1/health").status_code == 200


def test_auth_config_reports_enabled(auth_on):
    body = auth_on.get("/api/v1/auth/config").json()
    assert body["auth_enabled"] is True
    assert {a["role"] for a in body["demo_accounts"]} >= {"admin", "property", "cleaner", "grid"}


def test_cleaner_sees_only_own_stations(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/closed_loop", headers=admin)      # ST-A
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)       # ST-D

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    cases = auth_on.get("/api/v1/cases", headers=cleaner).json()["cases"]
    assert cases, "保洁员应能看到自己站点的工单"
    assert {c["station_id"] for c in cases} <= {"ST-A", "ST-B"}

    stations = auth_on.get("/api/v1/stations", headers=cleaner).json()
    assert {s["id"] for s in stations} == {"ST-A", "ST-B"}


def test_cross_station_case_is_404(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)  # ST-D
    target = next(
        c for c in auth_on.get("/api/v1/cases", headers=admin).json()["cases"] if c["station_id"] == "ST-D"
    )

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.get(f"/api/v1/cases/{target['id']}", headers=cleaner).status_code == 404
    resp = auth_on.post(
        f"/api/v1/cases/{target['id']}/handle",
        headers=cleaner,
        json={"photo_base64": "data:image/png;base64,AAAA"},
    )
    assert resp.status_code == 404


def test_role_cannot_open_dashboard(auth_on):
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.get("/api/v1/overview", headers=cleaner).status_code == 403
    assert auth_on.get("/api/v1/metrics", headers=cleaner).status_code == 403
    assert auth_on.post("/api/v1/dispatch/plan", headers=cleaner).status_code == 403

    property_token = _login(auth_on, "property@demo.local", "Property@123")
    assert auth_on.get("/api/v1/overview", headers=property_token).status_code == 200
    assert auth_on.post("/api/v1/dispatch/plan", headers=property_token).status_code == 200


def test_demo_endpoints_admin_only(auth_on):
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.post("/api/v1/demo/reset", headers=cleaner).status_code == 403
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    assert auth_on.post("/api/v1/demo/reset", headers=admin).status_code == 200


def test_cross_community_is_empty(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/closed_loop", headers=admin)

    other = _login(auth_on, "other-community@demo.local", "Other@123")
    assert auth_on.get("/api/v1/cases", headers=other).json()["total"] == 0
    assert auth_on.get("/api/v1/stations", headers=other).json() == []


def test_cross_community_aggregates_are_empty(auth_on):
    """回归: 聚合接口同样按行级范围收窄 -- overview/metrics/reports/audit
    曾不做 station_ids 过滤, 跨社区用户能读出别家的统计与审计."""
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/closed_loop", headers=admin)

    other = _login(auth_on, "other-community@demo.local", "Other@123")
    overview = auth_on.get("/api/v1/overview", headers=other).json()
    assert overview["stations"] == []
    assert overview["cases"] == []
    assert overview["pushes"] == []
    assert overview["frames"] == []
    assert overview["stats"]["cases_total"] == 0

    metrics = auth_on.get("/api/v1/metrics", headers=other).json()
    assert metrics["edge"]["stations"] == 0
    assert metrics["ops"]["push_total"] == 0

    report = auth_on.get("/api/v1/reports/summary", headers=other).json()
    assert report["total_cases"] == 0
    assert report["push_total"] == 0

    # C-002 的审计只能看到本社区且 station 为空的账号管理条目; 当前无任何此类操作
    assert auth_on.get("/api/v1/audit/logs", headers=other).json()["logs"] == []
    # C-002 property 在策略里没有 /dispatch 权限, 本身就该 403 (防泄漏双保险)
    assert auth_on.get("/api/v1/dispatch/predictions", headers=other).status_code == 403


def test_dev_mode_keeps_working(api):
    """AUTH_ENABLED=0: 开发态按 admin 放行, 现有 demo/截图流程不受影响."""
    assert settings.auth_enabled is False
    assert api.get("/api/v1/cases").status_code == 200
    assert api.get("/api/v1/overview").status_code == 200


def test_property_sees_all_stations(auth_on):
    """物业是社区级角色: 站点可见范围=本社区全部站点 (原先依赖空绑定, 看到 0 个)."""
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/closed_loop", headers=admin)

    prop = _login(auth_on, "property@demo.local", "Property@123")
    stations = auth_on.get("/api/v1/stations", headers=prop).json()
    assert len(stations) == 8, "property 应看到社区全部站点"

    cases = auth_on.get("/api/v1/cases", headers=prop).json()["cases"]
    assert cases, "property 应能看到工单"


def test_frames_upload_requires_auth(auth_on):
    """POST /stations/{id}/frames 与 /detections 同口径: 匿名 401, 越界站点 404."""
    assert (
        auth_on.post(
            "/api/v1/stations/ST-A/frames",
            data={"forced_events": "fire"},
        ).status_code
        == 401
    )

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    # 范围内站点放行 (cleaner 绑定 ST-A/ST-B, 有 /detect write)
    assert (
        auth_on.post(
            "/api/v1/stations/ST-A/frames",
            headers=cleaner,
            data={"forced_events": "fire"},
        ).status_code
        == 200
    )
    # 范围外站点 404(不暴露站点是否存在)
    assert (
        auth_on.post(
            "/api/v1/stations/ST-D/frames",
            headers=cleaner,
            data={"forced_events": "fire"},
        ).status_code
        == 404
    )


def test_frames_and_events_scoped_by_stations(auth_on):
    """/frames, /events 按行级范围过滤: cleaner 看不到其他站点的帧与活动事件."""
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)  # ST-D

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    frames = auth_on.get("/api/v1/frames", headers=cleaner).json()["frames"]
    assert {f["station_id"] for f in frames} <= {"ST-A", "ST-B"}

    body = auth_on.get("/api/v1/events", headers=cleaner).json()
    assert {e["station_id"] for e in body["active"]} <= {"ST-A", "ST-B"}
    assert {f["station_id"] for f in body["recent"]} <= {"ST-A", "ST-B"}
