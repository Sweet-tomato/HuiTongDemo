"""导出"正式业务版"OpenAPI: 从运行中的服务 (或应用对象) 生成 openapi 后,
剔除演示路径 (/demo/*, /samples*) 与演示字段 (forced_events, forced_confidence, simulate_unresolved),
写入 docs/openapi.business.json, 供生成 TS 类型 / Postman 集合.

用法:
 python tools/export_business_openapi.py [BASE_URL] # 默认 http://127.0.0.1:8020; 不可达时离线生成
配套校验: python tools/check_business_doc.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "openapi.business.json"
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020"

DEMO_PATHS = {
    "/api/v1/demo/reset",
    "/api/v1/demo/scenario/{name}",
    "/api/v1/demo/tick",
    "/api/v1/samples",
    "/api/v1/samples/{name}",
    "/api/v1/stations/{station_id}/samples/{name}",
}
DEMO_FIELDS = ("forced_events", "forced_confidence", "simulate_unresolved")

INFO = {
    "title": "慧瞳净界 —— 社区垃圾站点智能识别与预警系统（正式业务版）",
    "description": (
        "仅包含生产环境对外的业务接口：站点接入、边缘状态、事件与工单闭环、角色待办、"
        "推送台账、日报、满溢预测与清运调度、总览与指标、账号管理与令牌刷新。\n\n"
        "已剔除演示接口（/demo/*、/samples*）与演示字段"
        "（forced_events、forced_confidence、simulate_unresolved）。"
    ),
    "version": "0.6.0-demo",
}


def load_live_spec() -> dict:
    """优先取运行中服务的 openapi; 服务不可达时回退到应用对象直接生成 (供 CI 离线使用)."""
    try:
        return httpx.get(f"{BASE}/openapi.json", timeout=3).json()
    except Exception:
        sys.path.insert(0, str(ROOT))
        from app.main import app

        return app.openapi()


def strip_demo_fields(spec: dict) -> dict:
    """从 components.schemas 的属性与各操作的 parameters 里删掉演示字段."""
    for schema in (spec.get("components") or {}).get("schemas", {}).values():
        props = schema.get("properties") or {}
        for field in DEMO_FIELDS:
            props.pop(field, None)
        if "required" in schema:
            schema["required"] = [r for r in schema["required"] if r not in DEMO_FIELDS]
    for item in spec["paths"].values():
        for operation in item.values():
            params = operation.get("parameters") or []
            operation["parameters"] = [p for p in params if p.get("name") not in DEMO_FIELDS]
            body = (operation.get("requestBody") or {}).get("content", {})
            for media in body.values():
                schema = media.get("schema") or {}
                props = schema.get("properties") or {}
                for field in DEMO_FIELDS:
                    props.pop(field, None)
    return spec


def main() -> None:
    spec = load_live_spec()
    spec["paths"] = {p: item for p, item in spec["paths"].items() if p not in DEMO_PATHS}
    spec = strip_demo_fields(spec)
    spec["info"] = INFO
    OUT.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {OUT.name}：{len(spec['paths'])} 个路径（剔除 {len(DEMO_PATHS)} 个演示路径）")


if __name__ == "__main__":
    main()
