"""校验 requirements.txt 是否覆盖代码里真实 import 的第三方包.

用法: python tools/check_requirements.py
退出码 0=全部覆盖; 1=有运行时依赖缺失.
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

# import 名 -> 发行包名
MODULE_TO_PACKAGE = {
    "PIL": "Pillow",
    "apprise": "apprise",
    "apscheduler": "APScheduler",
    "casbin": "casbin",
    "cryptography": "cryptography",   # tools/gen_dev_cert.py 生成本地 CA
    "cv2": "opencv-python-headless",
    "fastapi": "fastapi",
    "fastapi_users": "fastapi-users",
    "google": "protobuf",       # gRPC 生成的 huitong_pb2.py 会 import google.protobuf
    "grpc": "grpcio",
    "httpx": "httpx",
    "imageio_ffmpeg": "imageio-ffmpeg",
    "numpy": "numpy",
    "onnxruntime": "onnxruntime",
    "openai": "openai",
    "ortools": "ortools",
    "pydantic": "pydantic",
    "pytest": "pytest",
    "sqlalchemy": "SQLAlchemy",
    "uvicorn": "uvicorn",
    "playwright": "playwright",
    "torch": "torch",
    "torchvision": "torchvision",
    "ultralytics": "ultralytics",
}

# 只在工具/测试里用, 或按需启用, 缺失只告警不失败
OPTIONAL = {"playwright", "torch", "torchvision", "pytest", "ultralytics"}


def imports_in(paths: list[pathlib.Path]) -> set[str]:
    modules: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    return modules


def requirement_names(text: str) -> set[str]:
    names: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name = re.split(r"[<>=!~\[; ]", line, 1)[0]
        names.add(name.lower())
    return names


def main() -> None:
    files = (
        list((ROOT / "app").rglob("*.py"))
        + list((ROOT / "tests").rglob("*.py"))
        + list((ROOT / "tools").rglob("*.py"))
    )
    stdlib = set(sys.stdlib_module_names)
    third = sorted(m for m in imports_in(files) if m not in stdlib and m not in {"app", "tests", "conftest"})
    declared = requirement_names((ROOT / "requirements.txt").read_text(encoding="utf-8"))

    missing: list[str] = []
    optional_missing: list[str] = []
    for module in third:
        package = MODULE_TO_PACKAGE.get(module)
        if package is None:
            missing.append(f"{module}（未在映射表里，请确认发行包名）")
            continue
        if package.lower() in declared:
            continue
        if module in OPTIONAL:
            optional_missing.append(f"{module}({package})")
        else:
            missing.append(f"{module}({package})")

    print(f"代码中第三方 import：{len(third)} 个 -> {third}")
    if optional_missing:
        print(f"可选依赖（未写入 requirements，符合预期）：{optional_missing}")
    if missing:
        print(f"缺失的运行时依赖：{missing}")
        sys.exit(1)
    print("PASS：requirements.txt 覆盖全部运行时依赖")


if __name__ == "__main__":
    main()
