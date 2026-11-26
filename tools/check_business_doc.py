"""校验"正式业务版"接口文档与运行中的服务一致.

- 文档 §2 表里列出的每个路径/方法, 必须真实存在
- docs/openapi.business.json 里不得残留演示路径与演示字段
- 演示版接口数量 - 过滤后数量 == 6(demo 专属路径数)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import httpx

DOC = Path(__file__).resolve().parent.parent / "docs" / "接口说明-正式版.md"
SPEC = Path(__file__).resolve().parent.parent / "docs" / "openapi.business.json"
README = Path(__file__).resolve().parent.parent / "README.md"
TESTS = Path(__file__).resolve().parent.parent / "tests"
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020"

# README 两处声明用例总数: 概览表"收集 **N** 个用例" 与运行命令注释"全量收集 N 个用例"
TEST_COUNT_PATTERN = re.compile(r"收集 \*\*(\d+)\*\* 个用例|全量收集 (\d+) 个用例")

DEMO_PATHS = {
    "/api/v1/demo/reset",
    "/api/v1/demo/scenario/{name}",
    "/api/v1/demo/tick",
    "/api/v1/samples",
    "/api/v1/samples/{name}",
    "/api/v1/stations/{station_id}/samples/{name}",
}
DEMO_FIELDS = ("forced_events", "forced_confidence", "simulate_unresolved")


def _norm(path: str) -> str:
    """文档里写的是相对路径 (/cases), 服务是 /api/v1/cases; 去掉 query 再补前缀."""
    clean = path.split("?")[0].rstrip()
    return clean if clean.startswith("/api/v1") else "/api/v1" + clean


def load_live_spec() -> dict:
    """优先取运行中服务的 openapi; 服务不可达时回退到应用对象直接生成 (供 CI 离线校验)."""
    try:
        return httpx.get(f"{BASE}/openapi.json", timeout=3).json()
    except Exception:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from app.main import app

        return app.openapi()


def count_tests() -> int:
    """按 `def test_` 计数: 当前用例全部是普通函数, 无 parametrize 展开, 与 collect 数一致."""
    return sum(
        1
        for path in sorted(TESTS.glob("test_*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("def test_")
    )


def check_readme_test_count() -> tuple[int, int]:
    """README 声明的用例数必须等于 tests/ 下实际用例数, 防止新增测试后文档腐烂."""
    matches = TEST_COUNT_PATTERN.findall(README.read_text(encoding="utf-8"))
    declared = {int(first or second) for first, second in matches}
    actual = count_tests()
    assert declared, "README 里没有找到用例数声明（形如「收集 **N** 个用例」）"
    assert declared == {actual}, f"README 用例数 {sorted(declared)} 与实际 {actual} 不一致，请同步更新"
    return actual, len(matches)


def main() -> None:
    live = load_live_spec()
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    doc = DOC.read_text(encoding="utf-8")

    # 1) 文档表格里的方法+路径
    documented = {
        (m.upper(), _norm(p))
        for m, p in re.findall(r"\|\s*\d+\s*\|\s*(GET|POST|PUT|PATCH|DELETE)\s*\|\s*`([^`]+)`", doc)
    }
    live_ops = {
        (method.upper(), path)
        for path, item in live["paths"].items()
        for method in item
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    }
    spec_ops = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method.lower() in {"get", "post", "put", "patch", "delete"}
    }

    missing = sorted((m, p) for m, p in documented if (m, p) not in live_ops)
    assert not missing, f"文档里写了但服务没有：{missing}"
    assert spec_ops == documented, (
        f"openapi.business.json 与文档表格不一致：缺 {documented - spec_ops}，多 {spec_ops - documented}"
    )

    leftover_paths = sorted(set(spec["paths"]) & DEMO_PATHS)
    assert not leftover_paths, f"business spec 里还有演示路径：{leftover_paths}"

    for name, schema in spec.get("components", {}).get("schemas", {}).items():
        props = schema.get("properties") or {}
        for field in DEMO_FIELDS:
            assert field not in props, f"business spec 里还有演示字段：{field}（schema {name}）"
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            for param in operation.get("parameters") or []:
                assert param.get("name") not in DEMO_FIELDS, (
                    f"business spec 里还有演示参数：{method.upper()} {path} {param.get('name')}"
                )

    # 3) 数量关系
    removed = len(live["paths"]) - len(spec["paths"])
    assert removed == len(DEMO_PATHS), f"过滤路径数 {removed} != {len(DEMO_PATHS)}"

    print(f"PASS：文档 {len(documented)} 个操作 / {len(spec['paths'])} 个路径，与服务完全一致")
    print(f"     已剔除 {removed} 个演示路径、{len(DEMO_FIELDS)} 个演示字段；无残留")

    # 4) README 用例数与 tests/ 实际数量一致
    actual, places = check_readme_test_count()
    print(f"PASS：README 声明的用例数 {actual} 与实际一致（{places} 处声明）")


if __name__ == "__main__":
    main()
