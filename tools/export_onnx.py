"""一次性工具: 用 ultralytics 把.pt 权重导出为 ONNX.

用法 (在含 torch 的镜像里, 需先 `uv pip install --system ultralytics`):
    python tools/export_onnx.py model/fire_smoke_p2.pt
导出结果写到权重同目录, 文件名同名.onnx.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _export(src: Path) -> None:
    """单个权重导出: 优先 simplify, 缺 onnxsim 等依赖时降级无 simplify."""
    from ultralytics import YOLO

    model = YOLO(str(src))
    print(f"{src.name} names: {model.names}")
    try:
        out = model.export(format="onnx", imgsz=640, simplify=True)
    except Exception as exc:  # noqa: BLE001 - onnxsim 缺装时降级
        print(f"{src.name} simplify 导出失败 ({type(exc).__name__}: {exc}), 尝试无 simplify", file=sys.stderr)
        out = model.export(format="onnx", imgsz=640, simplify=False)
    print(f"{src.name} -> {out}")


def main() -> int:
    failed = 0
    if not sys.argv[1:]:
        print("用法: python tools/export_onnx.py <pt文件>...", file=sys.stderr)
        return 2
    for arg in sys.argv[1:]:
        src = Path(arg)
        if not src.is_file():
            print(f"{src}: 文件不存在, 跳过", file=sys.stderr)
            failed += 1
            continue
        try:
            _export(src)
        except Exception as exc:  # noqa: BLE001 - 单个失败不中断其余文件
            print(f"{src.name} 导出失败: {type(exc).__name__}: {exc}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
