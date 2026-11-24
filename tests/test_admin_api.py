"""管理侧接口: 令牌刷新, /users 账号管理, /stations/{id} 编辑与停用.

覆盖矩阵: admin 全功能 / 非 admin 403 / 越社区 404 / 行级绑定即时生效.
"""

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


# --------------------------------------------------------------------------- #
# POST /auth/refresh
# --------------------------------------------------------------------------- #
def test_refresh_issues_new_token(auth_on):
    headers = _login(auth_on, "admin@demo.local", "Admin@12345")
    resp = auth_on.post("/api/v1/auth/refresh", headers=headers)
    assert resp.status_code == 200
    new_token = resp.json()["access_token"]
    assert new_token
    # 新 token 立即可用
    me = auth_on.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"})
    assert me.status_code == 200 and me.json()["role"] == "admin"


def test_refresh_requires_login(auth_on):
    assert auth_on.post("/api/v1/auth/refresh").status_code == 401


def test_refresh_dev_mode_returns_null_token(api):
    body = api.post("/api/v1/auth/refresh").json()
    assert body["access_token"] is None and body["token_type"] == "bearer"


# --------------------------------------------------------------------------- #
# /users 账号管理
# --------------------------------------------------------------------------- #
def test_users_admin_crud_roundtrip(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")

    # 列表: 本社区全量, 不含跨社区账号, 不含密码哈希
    users = auth_on.get("/api/v1/users", headers=admin).json()
    emails = {u["email"] for u in users}
    assert {"admin@demo.local", "cleaner@demo.local"} <= emails
    assert "other-community@demo.local" not in emails, "跨社区账号必须不可见"
    assert all("password" not in u and "hashed_password" not in u for u in users)

    # 创建: 绑定 ST-A 的保洁员
    created = auth_on.post("/api/v1/users", headers=admin, json={
        "email": "temp-cleaner@demo.local", "password": "Temp@12345",
        "role": "cleaner", "display_name": "临时保洁", "station_ids": ["ST-A"],
    })
    assert created.status_code == 201, created.text
    assert created.json()["station_ids"] == ["ST-A"]

    # 行级绑定即时生效: 新账号只见 ST-A
    temp = _login(auth_on, "temp-cleaner@demo.local", "Temp@12345")
    assert auth_on.get("/api/v1/auth/me", headers=temp).json()["station_ids"] == ["ST-A"]

    # 更新: 改角色 + 重绑站点
    uid = created.json()["id"]
    patched = auth_on.patch(f"/api/v1/users/{uid}", headers=admin, json={
        "role": "grid", "station_ids": ["ST-C"],
    })
    assert patched.status_code == 200
    assert patched.json()["role"] == "grid" and patched.json()["station_ids"] == ["ST-C"]

    # 停用账号: 已签发 token 立即失效 (active=True 依赖拒收)
    auth_on.patch(f"/api/v1/users/{uid}", headers=admin, json={"is_active": False})
    assert auth_on.get("/api/v1/auth/me", headers=temp).status_code == 401


def test_users_forbidden_for_non_admin(auth_on):
    for account in (("property@demo.local", "Property@123"), ("cleaner@demo.local", "Cleaner@123")):
        headers = _login(auth_on, *account)
        assert auth_on.get("/api/v1/users", headers=headers).status_code == 403
        assert auth_on.post("/api/v1/users", headers=headers, json={
            "email": "x@demo.local", "password": "Xx@123456", "role": "cleaner",
        }).status_code == 403


def test_users_validation_and_isolation(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")

    # 未知角色 422 / 短密码 422 / 未知站点 400 / 重复邮箱 409
    assert auth_on.post("/api/v1/users", headers=admin, json={
        "email": "a@demo.local", "password": "Aa@123456", "role": "superman"}).status_code == 422
    assert auth_on.post("/api/v1/users", headers=admin, json={
        "email": "a@demo.local", "password": "short", "role": "cleaner"}).status_code == 422
    assert auth_on.post("/api/v1/users", headers=admin, json={
        "email": "a@demo.local", "password": "Aa@123456", "role": "cleaner",
        "station_ids": ["ST-NOPE"]}).status_code == 400
    assert auth_on.post("/api/v1/users", headers=admin, json={
        "email": "cleaner@demo.local", "password": "Aa@123456", "role": "cleaner"}).status_code == 409

    # 跨社区 PATCH: 拿到 C-002 用户的 id, 本社区 admin 改它必须 404
    other = _login(auth_on, "other-community@demo.local", "Other@123")
    other_id = auth_on.get("/api/v1/auth/me", headers=other).json()["id"]
    assert auth_on.patch(f"/api/v1/users/{other_id}", headers=admin,
                         json={"display_name": "x"}).status_code == 404
    assert auth_on.patch("/api/v1/users/not-a-uuid", headers=admin,
                         json={"display_name": "x"}).status_code == 404

    # 自锁保护: admin 不能停用/降级自己
    self_id = auth_on.get("/api/v1/auth/me", headers=admin).json()["id"]
    assert auth_on.patch(f"/api/v1/users/{self_id}", headers=admin,
                         json={"is_active": False}).status_code == 400
    assert auth_on.patch(f"/api/v1/users/{self_id}", headers=admin,
                         json={"role": "cleaner"}).status_code == 400


# --------------------------------------------------------------------------- #
# /stations/{id} 查看 / 编辑 / 停用
# --------------------------------------------------------------------------- #
def test_station_get_patch_disable(auth_on):
    admin = _login(auth_on, "admin@demo.local", "Admin@12345")

    detail = auth_on.get("/api/v1/stations/ST-A", headers=admin)
    assert detail.status_code == 200 and detail.json()["disabled"] is False

    # PATCH: rtsp_url 带凭据写入, 响应里必须脱敏
    patched = auth_on.patch("/api/v1/stations/ST-A", headers=admin, json={
        "name": "A 点-东门", "rtsp_url": "rtsp://admin:secret@192.168.1.20:554/ch1"})
    assert patched.status_code == 200
    assert patched.json()["name"] == "A 点-东门"
    assert "secret" not in patched.json()["rtsp_url"]

    # DELETE = 软停用: 仍在列表里, 带 disabled 标志, 预测剔除
    deleted = auth_on.delete("/api/v1/stations/ST-A", headers=admin)
    assert deleted.status_code == 200 and deleted.json()["disabled"] is True
    listing = {s["id"]: s for s in auth_on.get("/api/v1/stations", headers=admin).json()}
    assert listing["ST-A"]["disabled"] is True
    preds = auth_on.get("/api/v1/dispatch/predictions", headers=admin).json()["predictions"]
    assert "ST-A" not in {p["station_id"] for p in preds}

    # PATCH 恢复
    restored = auth_on.patch("/api/v1/stations/ST-A", headers=admin, json={"disabled": False})
    assert restored.status_code == 200 and restored.json()["disabled"] is False


def test_station_scope_rules(auth_on):
    cleaner = _login(auth_on, "cleaner@demo.local", "Cleaner@123")
    # cleaner 无 /stations write: 403; 绑定的 ST-A 可读, 未绑定的 ST-D 404
    assert auth_on.get("/api/v1/stations/ST-A", headers=cleaner).status_code == 200
    assert auth_on.get("/api/v1/stations/ST-D", headers=cleaner).status_code == 404
    assert auth_on.get("/api/v1/stations/ST-NOPE", headers=cleaner).status_code == 404
    assert auth_on.patch("/api/v1/stations/ST-A", headers=cleaner, json={"name": "x"}).status_code == 403
    assert auth_on.delete("/api/v1/stations/ST-A", headers=cleaner).status_code == 403
