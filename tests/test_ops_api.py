"""P1 生产接口: 处置照片直传 / 操作审计台账 / 外部推送回执."""

from __future__ import annotations

import io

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


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 200, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _make_case(client, headers, station_id: str = "ST-A", event_type: str = "overflow") -> str:
    """确定性送帧产一个未闭环工单: closed_loop 剧本可能因重复抑制返回 suppressed 工单
    (时序敏感), forced_events 直送 + 过滤 open 状态更稳."""
    for _ in range(6):
        resp = client.post("/api/v1/detections", headers=headers, json={
            "station_id": station_id, "forced_events": [event_type], "forced_confidence": 0.9})
        assert resp.status_code == 200, resp.text
        cases = client.get("/api/v1/cases", headers=headers).json()["cases"]
        open_cases = [
            c for c in cases
            if c["station_id"] == station_id and c["event_type"] == event_type
            and c["status"] not in ("verified", "closed", "suppressed")
        ]
        if open_cases:
            return open_cases[0]["id"]
    pytest.fail(f"{station_id}/{event_type} 没有产生未闭环工单")


# --------------------------------------------------------------------------- #
# POST /cases/{id}/photos + handle photo_url
# --------------------------------------------------------------------------- #
def test_photo_upload_and_handle_by_url(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_id = _make_case(auth_on, admin)

    up = auth_on.post(
        f"/api/v1/cases/{case_id}/photos",
        headers=admin,
        files={"file": ("after.png", _png(), "image/png")},
    )
    assert up.status_code == 200, up.text
    url = up.json()["url"]
    assert url.startswith(f"/uploads/cases/{case_id}/after-")

    # 静态挂载可访问 (对象存储替身)
    assert auth_on.get(url).status_code == 200

    done = auth_on.post(
        f"/api/v1/cases/{case_id}/handle",
        headers=admin,
        json={"photo_url": url, "note": "已清运"},
    )
    assert done.status_code == 200, done.text
    detail = auth_on.get(f"/api/v1/cases/{case_id}", headers=admin).json()
    # 关键语义: 库里存 URL, 不存 base64 大图
    assert detail["photo_after"] == url
    assert not str(detail["photo_after"]).startswith("data:")


def test_photo_upload_validation(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_id = _make_case(auth_on, admin)

    # 非图片类型 400 / 非法 kind 422 / 越站工单 404
    bad = auth_on.post(
        f"/api/v1/cases/{case_id}/photos",
        headers=admin,
        files={"file": ("x.txt", b"not an image", "text/plain")},
    )
    assert bad.status_code == 400
    assert auth_on.post(
        f"/api/v1/cases/{case_id}/photos?kind=middle",
        headers=admin,
        files={"file": ("a.png", _png(), "image/png")},
    ).status_code == 422

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)  # ST-D 工单
    other = next(
        c["id"] for c in auth_on.get("/api/v1/cases", headers=admin).json()["cases"]
        if c["station_id"] == "ST-D"
    )
    assert auth_on.post(
        f"/api/v1/cases/{other}/photos",
        headers=cleaner,
        files={"file": ("a.png", _png(), "image/png")},
    ).status_code == 404


def test_handle_photo_url_must_belong_to_case(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_a = _make_case(auth_on, admin)
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)
    case_b = next(
        c["id"] for c in auth_on.get("/api/v1/cases", headers=admin).json()["cases"]
        if c["station_id"] == "ST-D"
    )
    url_a = auth_on.post(
        f"/api/v1/cases/{case_a}/photos",
        headers=admin,
        files={"file": ("a.png", _png(), "image/png")},
    ).json()["url"]
    # A 的照片不能拿去核销 B; 伪造路径同样被拦
    assert auth_on.post(
        f"/api/v1/cases/{case_b}/handle", headers=admin, json={"photo_url": url_a}
    ).status_code == 400
    assert auth_on.post(
        f"/api/v1/cases/{case_b}/handle", headers=admin,
        json={"photo_url": "/uploads/cases/../../etc/passwd"},
    ).status_code == 400


# --------------------------------------------------------------------------- #
# GET /audit/logs
# --------------------------------------------------------------------------- #
def test_audit_logs_record_mutation(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_id = _make_case(auth_on, admin)
    auth_on.post(f"/api/v1/cases/{case_id}/ack", headers=admin, json={"operator": "王主管"})
    auth_on.patch("/api/v1/stations/ST-A", headers=admin, json={"name": "A-审计测试"})
    auth_on.post(
        f"/api/v1/cases/{case_id}/photos",
        headers=admin,
        files={"file": ("after.png", _png(), "image/png")},
    )

    logs = auth_on.get("/api/v1/audit/logs", headers=admin).json()["logs"]
    actions = {(log["action"], log["target_type"]) for log in logs}
    assert ("case.ack", "case") in actions
    assert ("station.update", "station") in actions
    assert ("case.photo_upload", "case") in actions
    ack = next(log for log in logs if log["action"] == "case.ack")
    assert ack["actor_name"] == "管理员" and ack["station_id"] == "ST-A"
    photo = next(log for log in logs if log["action"] == "case.photo_upload")
    assert photo["station_id"] == "ST-A"

    # 物业可读, 保洁员 403
    prop = _login(auth_on, "property@demo.local", "Property@123")
    assert auth_on.get("/api/v1/audit/logs", headers=prop).status_code == 200
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.get("/api/v1/audit/logs", headers=cleaner).status_code == 403


# --------------------------------------------------------------------------- #
# POST /push/ack
# --------------------------------------------------------------------------- #
def test_push_ack_roundtrip(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    _make_case(auth_on, admin)
    pushes = auth_on.get("/api/v1/pushes", headers=admin).json()["pushes"]
    assert pushes, "closed_loop 剧本应产生推送记录"
    push_id = pushes[0]["id"]

    ack = auth_on.post("/api/v1/push/ack", headers=admin, json={
        "push_id": push_id, "status": "delivered", "detail": "企微已送达"})
    assert ack.status_code == 200, ack.text
    body = ack.json()
    assert body["status"] == "delivered" and body["acked_at"]

    # 重复回执 409 / 不存在 404 / 非法状态 422
    assert auth_on.post("/api/v1/push/ack", headers=admin, json={
        "push_id": push_id, "status": "read"}).status_code == 409
    assert auth_on.post("/api/v1/push/ack", headers=admin, json={
        "push_id": 999999, "status": "delivered"}).status_code == 404
    assert auth_on.post("/api/v1/push/ack", headers=admin, json={
        "push_id": push_id, "status": "bogus"}).status_code == 422

    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.post("/api/v1/push/ack", headers=cleaner, json={
        "push_id": 1, "status": "delivered"}).status_code == 403


# --------------------------------------------------------------------------- #
# GET /cases/export + POST /stations/{id}/fill (P2)
# --------------------------------------------------------------------------- #
def test_cases_export_csv(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_id = _make_case(auth_on, admin)
    auth_on.post("/api/v1/demo/scenario/mixed_waste", headers=admin)  # ST-D 工单

    resp = auth_on.get("/api/v1/cases/export", headers=admin)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    text = resp.content.decode("utf-8-sig")  # BOM 头
    lines = text.strip().splitlines()
    assert lines[0].startswith("工单号"), "CSV 首行应为中文表头"
    assert case_id in text

    # 行级范围: cleaner 导出只有绑定站点的行
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    rows = auth_on.get("/api/v1/cases/export", headers=cleaner).content.decode("utf-8-sig")
    assert "ST-A" in rows and "ST-D" not in rows


def test_station_fill_calibrate(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")

    cal = auth_on.post("/api/v1/stations/ST-A/fill", headers=admin,
                       json={"fill_ratio": 0.66, "note": "人工称重校准"})
    assert cal.status_code == 200, cal.text
    assert abs(cal.json()["fill_ratio"] - 0.66) < 1e-6

    # 采样入库且进入预测时序 (series 按站点列表返回, samples[-1] 为最新)
    series = auth_on.get("/api/v1/dispatch/series", headers=admin).json()
    entry = next(s for s in series["series"] if s["station_id"] == "ST-A")
    assert abs(entry["samples"][-1]["v"] - 0.66) < 1e-6
    logs = auth_on.get("/api/v1/audit/logs", headers=admin).json()["logs"]
    assert any(log["action"] == "station.fill_calibrate" and log["station_id"] == "ST-A" for log in logs)

    # 越界值 422 / 未授权写 403 / 越站 404
    assert auth_on.post("/api/v1/stations/ST-A/fill", headers=admin,
                        json={"fill_ratio": 1.5}).status_code == 422
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    assert auth_on.post("/api/v1/stations/ST-A/fill", headers=cleaner,
                        json={"fill_ratio": 0.5}).status_code == 403
    # 403 (无写权限) 先于 404 (越站): 404 要用可写角色打不存在的站点验证
    assert auth_on.post("/api/v1/stations/ST-D/fill", headers=cleaner,
                        json={"fill_ratio": 0.5}).status_code == 403
    assert auth_on.post("/api/v1/stations/ST-NOPE/fill", headers=admin,
                        json={"fill_ratio": 0.5}).status_code == 404


# --------------------------------------------------------------------------- #
# GET /metrics 的 sensing 汇总
# --------------------------------------------------------------------------- #
def test_metrics_sensing_summary(api):
    resp = api.get("/api/v1/metrics")
    assert resp.status_code == 200, resp.text
    sensing = resp.json()["sensing"]
    for key in ("active_streams", "max_streams", "stalled_count", "dropped_frames",
                "reconnects", "avg_queue_wait_ms"):
        assert key in sensing


def test_metrics_sensing_zero_wait_and_stalled(api, monkeypatch):
    """零等待也要计入均值；卡流的 running 流不计入 active_streams。"""
    ctx = api.app.state.ctx

    def fake_status():
        return {
            "max_streams": 8,
            "stations": [
                {"station_id": "ST-A", "state": "running", "stalled": False, "queue_wait_ms": 0.0},
                {"station_id": "ST-B", "state": "running", "stalled": True, "queue_wait_ms": 10.0},
            ],
        }

    monkeypatch.setattr(ctx.streams, "status", fake_status)
    resp = api.get("/api/v1/metrics")
    assert resp.status_code == 200, resp.text
    sensing = resp.json()["sensing"]
    assert sensing["avg_queue_wait_ms"] == 5.0
    assert sensing["active_streams"] == 1
