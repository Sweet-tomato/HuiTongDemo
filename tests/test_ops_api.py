"""P1 生产接口: 处置照片直传 / 操作审计台账 / 外部推送回执."""

from __future__ import annotations

import base64
import csv
import io
from datetime import datetime, timedelta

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
def test_photo_upload_and_handle_by_url(auth_on, monkeypatch):
    from app.api import api as api_module

    admin = _login(auth_on, "admin@demo.local", "Admin@12345")
    case_id = _make_case(auth_on, admin)
    raw = _png()
    raw += bytes(-len(raw) % 3)
    encoded = base64.b64encode(raw).decode("ascii")
    monkeypatch.setattr(api_module, "MAX_IMAGE_B64", len(encoded))
    verifier = auth_on.app.state.ctx.pipeline.verifier
    verify = verifier.verify

    def check_photo(request):
        assert request.photo_b64 == "data:image/png;base64," + encoded
        return verify(request)

    monkeypatch.setattr(verifier, "verify", check_photo)
    path = f"/api/v1/cases/{case_id}/photos"
    assert auth_on.post(path, headers=admin, files={"file": ("a.png", raw + b"x", "image/png")}).status_code == 413

    up = auth_on.post(
        path,
        headers=admin,
        files={"file": ("after.png", raw, "image/png")},
    )
    assert up.status_code == 200, up.text
    url = up.json()["url"]
    assert url.startswith(f"/uploads/cases/{case_id}/after-")

    assert auth_on.get(url).status_code == 401
    photo = auth_on.get(url, headers=admin)
    assert photo.status_code == 200 and photo.content == raw
    assert "no-store" in photo.headers["cache-control"]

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


def test_ledger_cursor_search_counts_and_export(auth_on):
    from app.api.auth import SEED_USERS

    cleaner = next(u for u in SEED_USERS if u["role"] == "cleaner")
    headers = _login(auth_on, cleaner["email"], cleaner["password"])
    store = auth_on.app.state.ctx.store
    common = dict(level="P1", event_type="overflow", station_name="南门", role="cleaner", station_id="ST-A",
                  created_at="2026-01-02T11:00:00.000", status="pushed", title="满溢")
    with store.transaction():
        for i in range(205):
            store.create_case(id=f"L-{i:03d}", assignee="目标%_" if i == 0 else "值班人员", **common)
        store.create_case(id="DONE", **{**common, "status": "verified"})
        store.create_case(id="OTHER-ROLE", **{**common, "role": "grid"})
        store.create_case(id="OTHER-STATION", **{**common, "station_id": "ST-D"})

    def ledger(**params):
        response = auth_on.get("/api/v1/cases/ledger", headers=headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    page = ledger(include_stations="true")
    assert page["counts"] == {"open": 205, "all": 206, "pushed": 205, "verified": 1}
    assert page["total"] == 205 and len(page["cases"]) == 40
    assert {s["id"] for s in page["stations"]} == {"ST-A", "ST-B"}
    assert not {"photo_after", "workorder_body", "verdict", "rowid"}.intersection(page["cases"][0])
    store.create_case(id="NEWER", **common)  # 同毫秒并发新增，不挤乱后续页
    ids = [c["id"] for c in page["cases"]]
    while page["next_cursor"]:
        page = ledger(cursor=page["next_cursor"])
        ids.extend(c["id"] for c in page["cases"])
    assert ids == [f"L-{i:03d}" for i in reversed(range(205))]

    assert ledger(q="满溢")["total"] == 206
    filters = dict(q="%_", station_id="ST-A", role="cleaner", event_type="overflow", status="open")
    assert [c["id"] for c in ledger(**filters)["cases"]] == ["L-000"]
    exported = auth_on.get("/api/v1/cases/export", headers=headers, params=filters)
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert [r[0] for r in rows[1:]] == ["L-000"]
    assert ledger(role="grid")["total"] == 0
    assert not ledger(case_id="OTHER-STATION")["cases"]
    assert auth_on.post("/api/v1/cases/L-000/ack", headers=headers).status_code == 200
    updated = ledger(case_id="L-000")
    assert len(updated["cases"]) == 1 and updated["cases"][0]["status"] == "acked"
    assert updated["counts"]["acked"] == 1 and updated["total"] == 206
    assert not ledger(status="pushed", case_id="L-000")["cases"]
    assert auth_on.get("/api/v1/cases/ledger?cursor=invalid", headers=headers).status_code == 422


def test_dashboard_full_scope_counts_hourly_and_active_events(auth_on, monkeypatch):
    from app.api.auth import SEED_USERS
    from app.core.utils import now, ts

    ctx = auth_on.app.state.ctx
    noon = now().replace(hour=12, minute=0, second=0, microsecond=0)
    common = dict(station_id="ST-A", station_name="南门", event_type="overflow", role="cleaner", level="P1")
    with ctx.store.transaction():
        for i in range(18):
            ctx.store.create_case(**common, status="pushed", created_at=ts(noon))
        ctx.store.create_case(**common, status="resolved", created_at=ts(noon - timedelta(days=1)))
        for status in ("verified", "suppressed", "rejected"):
            ctx.store.create_case(**common, status=status, created_at=ts(noon))
    event = {"station_id": "ST-A", "event_type": "overflow", "hits": 4}
    monkeypatch.setattr(ctx.pipeline.engine, "snapshot", lambda: [event])
    path = "/api/v1/overview/dashboard"
    responses = [auth_on.get(path, headers=_login(auth_on, u["email"], u["password"]))
                 for u in SEED_USERS if u["role"] == "property"]
    assert all(r.status_code == 200 for r in responses)
    data, other = (r.json() for r in responses)
    assert data["stats"]["open_cases"] == 20 and data["stats"]["total_cases"] == 22
    assert data["stats"]["today_cases"] == sum(data["hourly_cases"]) == data["hourly_cases"][12] == 21
    assert len(data["hourly_cases"]) == 24 and data["stats"]["verify_rate"] == 0.5
    assert len(data["cases"]) == 8 and all(c["status"] in ("pushed", "rejected") for c in data["cases"])
    station = next(s for s in data["stations"] if s["id"] == "ST-A")
    assert station["open_cases"] == 20 and data["active_events"] == [dict(event, station_name=station["name"])]
    assert other["stats"]["open_cases"] == other["stats"]["total_cases"] == sum(other["hourly_cases"]) == 0
    assert other["cases"] == other["stations"] == other["active_events"] == []
    cleaner = next(u for u in SEED_USERS if u["role"] == "cleaner")
    assert auth_on.get(path, headers=_login(auth_on, cleaner["email"], cleaner["password"])).status_code == 403


def test_worker_case_scope_is_shared_by_actions_exports_and_photos(auth_on):
    from app.api.auth import SEED_USERS

    accounts = {u["role"]: u for u in SEED_USERS if u.get("community", "C-001") == "C-001"}
    cleaner, prop = [_login(auth_on, accounts[r]["email"], accounts[r]["password"]) for r in ("cleaner", "property")]
    own = _make_case(auth_on, prop)
    other = _make_case(auth_on, prop, event_type="fire")
    auth_on.app.state.ctx.store.update_station("ST-C", fill_ratio=0.95)
    station_case = _make_case(auth_on, prop, station_id="ST-C")
    base = "/api/v1/cases"
    images = {"file": ("after.png", _png(), "image/png")}
    for case_id, expected in ((own, 200), (other, 404), (station_case, 404)):
        url = auth_on.post(f"{base}/{case_id}/photos", headers=prop, files=images).json()["url"]
        assert auth_on.head(url, headers=cleaner).status_code == expected
        assert auth_on.get(url, headers=cleaner).status_code == expected
        assert auth_on.get(f"{base}/{case_id}", headers=cleaner).status_code == expected
        assert auth_on.get("/api/v1/pushes", params={"case_id": case_id}, headers=cleaner).status_code == expected
        if expected == 404:
            for action in ("ack", "escalate", "handle"):
                assert auth_on.post(f"{base}/{case_id}/{action}", headers=cleaner,
                                    json={"photo_url": url} if action == "handle" else {}).status_code == 404
            assert auth_on.post(f"{base}/{case_id}/photos", headers=cleaner, files=images).status_code == 404

    assert {c["id"] for c in auth_on.get(base, headers=cleaner).json()["cases"]} == {own}
    rows = auth_on.get(base + "/export", headers=cleaner).content.decode("utf-8-sig")
    assert own in rows and other not in rows and station_case not in rows
    assert {p["case_id"] for p in auth_on.get("/api/v1/pushes", headers=cleaner).json()["pushes"]} == {own}
    assert auth_on.get("/api/v1/stations/ST-A", headers=cleaner).json()["open_cases"] == 1
    assert auth_on.post(f"{base}/{own}/ack", headers=cleaner).status_code == 200


def test_push_sla_uses_each_channel_completion_and_result(api, monkeypatch):
    from app.analytics import ops
    from app.core.contracts import PushReceipt, ReviewVerdict

    ctx = api.app.state.ctx
    service = ctx.pipeline.dispatcher
    origin = datetime(2025, 1, 1, 12)
    clock = origin
    monkeypatch.setattr(ops, "now", lambda: clock)
    monkeypatch.setattr(settings, "apprise_urls", ("mock",))

    def send(message):
        nonlocal clock
        if message.channel == "apprise" and message.role == "grid":
            clock += timedelta(seconds=6)
        else:
            clock += timedelta(milliseconds=250)
        if message.channel == "apprise" and message.role == "property":
            raise TimeoutError("模拟通道失败")
        return PushReceipt(ok=True, channel=message.channel)

    for channel in service.channels.values():
        monkeypatch.setattr(channel, "send", send)
    case = ctx.store.create_case(station_id="ST-B", station_name="B", event_type="fire", level="P0",
                                 title="烟火", created_at=origin.isoformat())
    verdict = ReviewVerdict("confirm", "P0", 0.1, "到场", "烟火", "请到场", "复核确认")
    summary = service.dispatch(case, verdict)
    assert summary["status"] == "partial" and summary["sla_ok"] is False
    assert summary["end_to_end_seconds"] == 6.75
    receipts = summary["receipts"]
    assert [(r["ok"], r["sla_ok"]) for r in receipts] == [(True, True), (False, False), (True, True), (True, False)]
    rows = ctx.store.list_pushes(case_id=case["id"])[::-1]
    assert [r["latency_ms"] for r in rows] == [250, 500, 750, 6750]
    assert [r["sla_ok"] for r in rows] == [True, False, True, False]
    assert rows[-1]["started_at"] == rows[-2]["sent_at"] and receipts[-1]["latency_ms"] == 6000
    assert ctx.store.get_case(case["id"])["pushed_at"] == rows[0]["sent_at"]


def test_failed_dispatch_does_not_mark_case_as_pushed(api, monkeypatch):
    from app.core.contracts import PushReceipt
    from conftest import feed

    ctx = api.app.state.ctx
    monkeypatch.setattr(ctx.pipeline.dispatcher.channels["inapp"], "send", lambda m: PushReceipt(False, m.channel))
    result = feed(api, "ST-A", ["overflow"])[-1]["cases"][0]
    assert result["action"] == "reviewed"
    assert result["push"]["status"] == "failed" and result["push"]["sla_ok"] is False
    case = ctx.store.get_case(result["case_id"])
    assert case["status"] == "reviewed" and case["pushed_at"] is None and case["escalation_due_at"]

    monkeypatch.setattr(ctx.pipeline.dispatcher.channels["inapp"], "send", lambda m: PushReceipt(True, m.channel))
    response = api.post(f"/api/v1/cases/{case['id']}/escalate")
    assert response.status_code == 200
    successes = [r for r in ctx.store.list_pushes(case_id=case["id"])[::-1] if r["status"] == "sent"]
    assert response.json()["pushed_at"] == successes[0]["sent_at"]
    assert response.json()["status"] == "escalated"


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
