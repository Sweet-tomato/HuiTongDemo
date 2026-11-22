"""一次性工具: 用 ultralytics 把 .pt 权重导出为 ONNX.

用法(在含 torch 的镜像里, 需先 `uv pip install --system ultralytics`):
    python tools/export_onnx.py model/fire_smoke_p2.pt
导出结果写到权重同目录, 文件名同名 .onnx.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ultralytics import YOLO


def main() -> None:
    for arg in sys.argv[1:]:
        src = Path(arg)
        model = YOLO(str(src))
        print(f"{src.name} names: {model.names}")
        out = model.export(format="onnx", imgsz=640, simplify=True)
        print(f"{src.name} -> {out}")


if __name__ == "__main__":
    main()
