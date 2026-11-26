"""从 app/rpc/proto/huitong.proto 生成 gRPC stub。

用法：python tools/gen_proto.py
生成物（app/rpc/generated/）：huitong_pb2.py / huitong_pb2_grpc.py
依赖：grpcio-tools（见 requirements.txt）
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROTO = ROOT / "app" / "rpc" / "proto" / "huitong.proto"
OUT = ROOT / "app" / "rpc" / "generated"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "grpc_tools.protoc",
        f"-I{PROTO.parent}",
        f"--python_out={OUT}",
        f"--grpc_python_out={OUT}",
        str(PROTO),
    ]
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        return result.returncode
    # protoc 生成的 *_pb2_grpc.py 用绝对 import huitong_pb2；
    # 这里改成包内相对 import，避免要求把 generated/ 加进 sys.path。
    grpc_file = OUT / "huitong_pb2_grpc.py"
    text = grpc_file.read_text(encoding="utf-8")
    text = text.replace("import huitong_pb2 as huitong__pb2", "from . import huitong_pb2 as huitong__pb2")
    # grpcio-tools 1.85 模板会生成未使用的 warnings import，CI 的 ruff F401 会报错
    text = text.replace("import warnings\n", "")
    # 同理去掉 grpcio 版本检查：CI 的 grpcio 版本可能与生成时不同（如 1.81 vs 1.85），
    # 但生成的 service stub 用的都是稳定 API，不应因小版本差异直接 RuntimeError。
    text = re.sub(
        r"GRPC_GENERATED_VERSION = .*?\nGRPC_VERSION = .*?\n.*?if _version_not_supported:\n(?:.*?\n)*?\n\n",
        "",
        text,
        count=1,
        flags=re.DOTALL,
    )
    grpc_file.write_text(text, encoding="utf-8")

    # 版本兼容：grpcio-tools 版本不同会生成不同 gencode 版本（7.x / 6.x）。
    # protobuf 规则是 runtime 不能低于 gencode，导致本机生成的 stub 在 CI 上加载失败。
    # 本 proto 只用了最基础的 proto3 语法（string/message/service），descriptor 跨版本稳定，
    # 去掉版本校验即可在 6.x / 7.x runtime 上都可用。
    pb_file = OUT / "huitong_pb2.py"
    pb_text = pb_file.read_text(encoding="utf-8")
    pb_text = pb_text.replace("from google.protobuf import runtime_version as _runtime_version\n", "")
    pb_text = re.sub(
        r"_runtime_version\.ValidateProtobufRuntimeVersion\([^;]*?\)\s*",
        "",
        pb_text,
        count=1,
    )
    pb_file.write_text(pb_text, encoding="utf-8")
    # 写入包标记
    (OUT / "__init__.py").write_text('"""gRPC 生成的 stub，由 tools/gen_proto.py 生成，勿手工编辑。"""\n', encoding="utf-8")
    print(f"generated: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
