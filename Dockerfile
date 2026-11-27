# =============================================================================
# 慧瞳净界 Demo -- 一体化镜像
#
# 说明:
# - 基础镜像直接用 Astral 官方的 `uv:python3.11`(自带 CPython + uv),
# 容器本身就是隔离环境, 所以用 `uv pip install --system` 直装系统 Python,
# 不再额外建 venv(少一层, 路径简单, venv 在容器里没有意义).
# - 模型权重不在镜像里: `-v./model:/app/model:ro` 挂载即启用
# ONNX 检测与桶体颜色分类 (本仓库自包含推理); 不挂则自动降级为数字孪生,
# 主链路照常可演示. 智能层 (研判/冷却/跟踪) 同为自包含实现, 无需外部工程.
#
# 构建:
# docker build -t huitong-demo.
# docker build -t huitong-demo:slim --build-arg INSTALL_TORCH=0. # 精简版
# 运行:
# docker run -d -p 8020:8020 -v huitong-data:/data huitong-demo
# docker run -d -p 8020:8020 -v huitong-data:/data \
# -v./model:/app/model:ro huitong-demo # 接真模型
# docker run -d -p 8020:8020 -v huitong-data:/data \
# -v./samples:/app/samples:ro huitong-demo # 替换示例画面
# =============================================================================

FROM astral/uv:python3.11-bookworm-slim

# ---- 构建参数 -----------------------------------------------------------------
# INSTALL_TORCH=1: 装 CPU 版 torch/torchvision(桶体颜色分类 ResNet18 需要).
# 置 0 可跳过约 200MB 依赖, bin_color 自动降级为"未加载", 不影响主链路.
ARG INSTALL_TORCH=1
# torch 必须走 PyTorch 官方 CPU 源, 否则默认 PyPI 拉到的是 CUDA 版 (约 2GB+).
# 服务器(国内)构建时改指 PyPI 镜像供依赖解析, 配合 TORCH_FINDLINKS 走阿里云 pytorch 镜像站.
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
# 精确钉版: 阿里云镜像站无 PEP503 索引结构只能 --find-links, 此时 PyPI 的 CUDA 版
# torch 与 +cpu 轮子同场竞价——不钉版 pip 按版本号选 CUDA 版(2GB+); 钉版后 +cpu
# 本地版本段只有 find-links 源能满足, 确定性解析. torchvision 小版本与 torch 严格
# 配对, 升级时两行一起改.
ARG TORCH_PIN=torch==2.14.1+cpu
ARG TORCHVISION_PIN=torchvision==0.29.1+cpu
# 国内服务器构建传 --build-arg TORCH_FINDLINKS=https://mirrors.aliyun.com/pytorch-wheels/cpu/
# (实测 23MB/s; pytorch.org 从国内服务器仅 195B/s 不可用)
ARG TORCH_FINDLINKS=""
# pip 镜像源参数化: 国内服务器构建传 --build-arg PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/
# (默认空=官方源, CI/境外零影响)
ARG PIP_INDEX=""
# apt 镜像源参数化: 国内服务器构建传 --build-arg APT_MIRROR=mirrors.aliyun.com
# (deb.debian.org 从国内服务器仅 ~24KB/s, 阿里云镜像 23MB/s; 默认空=官方源)
ARG APT_MIRROR=""

# ---- 环境变量 ------------------------------------------------------------------
# PYTHONUNBUFFERED: 日志实时输出到 docker logs
# PYTHONDONTWRITEBYTECODE: 镜像内不写 __pycache__
# UV_LINK_MODE=copy: 跨文件系统层拷贝 (uv 在 scratch/overlayfs 上的推荐做法)
# UV_COMPILE_BYTECODE=1: 安装时预编译, 启动稍快
# UV_NO_CACHE=1: 不把下载的 wheel 缓存进镜像层 -- 缓存与安装同层时缓存本身
# 会永久留在镜像里 (torch/onnxruntime/opencv 等大 wheel 合计白白胖 300~400MB),
# 容器运行时不会再用到它; 本地构建提速应改用 BuildKit cache mount.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# ---- 运行期系统库---------------------------------------------------------------
# opencv-python-headless 需要 libglib2.0(去掉 GUI 依赖后仍要 glib),
# onnxruntime 的 OpenMP 算子需要 libgomp; tzdata 供日志/时区显示.
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" \
            /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" \
            /etc/apt/sources.list 2>/dev/null || true; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 tzdata \
    && rm -rf /var/lib/apt/lists/*

# ---- Python 依赖--------------------------------------------------------------
# 先只拷依赖清单, 最大化利用 Docker 层缓存: 改业务代码不会重装依赖.
COPY requirements.txt ./

# 1) grpcio-tools 无条件剔除: 它只供本地 `python tools/gen_proto.py` 重新生成
# stub 用, requirements.txt 里也注明"部署时不需要"; stub 已提交进仓库
# (app/rpc/generated), 运行时 grpcio/protobuf 本体保留, RPC 拆进程部署不受影响.
# 2) INSTALL_TORCH=1 时先从 PyTorch CPU 源装 torch/torchvision,
# 之后装 requirements 时 torch 已满足版本约束会自动跳过;
# 3) INSTALL_TORCH=0 时用与 CI 相同的方式剔除 torch 行再装其余依赖.
RUN grep -vE '^grpcio-tools([<>!=]|$)' requirements.txt > /tmp/requirements-runtime.txt \
    && if [ "${INSTALL_TORCH}" = "1" ]; then \
        uv pip install --system --index-url "${TORCH_INDEX}" ${TORCH_FINDLINKS:+--find-links "${TORCH_FINDLINKS}"} "${TORCH_PIN}" "${TORCHVISION_PIN}" \
        && uv pip install --system ${PIP_INDEX:+--index-url "$PIP_INDEX"} -r /tmp/requirements-runtime.txt; \
    else \
        grep -vE '^(torch|torchvision)([<>!=]|$)' /tmp/requirements-runtime.txt > /tmp/requirements-slim.txt \
        && uv pip install --system ${PIP_INDEX:+--index-url "$PIP_INDEX"} -r /tmp/requirements-slim.txt; \
    fi

# ---- 应用代码------------------------------------------------------------------
# 只拷运行必需的部分 (tests/tools/docs 不进镜像, 见.dockerignore);
# samples/ 是"示例画面检测"素材目录: 放进 jpg/png 即随镜像打包,
# 目录为空时 /samples 返回空列表, 检测接口 404, 属预期降级
COPY app ./app
COPY samples ./samples

# ---- 非 root 用户与数据目录-----------------------------------------------------
# SQLite 两个库 (业务库 + 认证库) 与处置照片目录都放 /data, 挂卷即可持久化
RUN useradd --create-home --uid 10001 huitong \
    && mkdir -p /data \
    && chown -R huitong:huitong /app /data
USER huitong

# 数据库与上传路径走环境变量, 与.env.example 口径一致.
# UPLOAD_DIR 必须落在卷内: 默认 BASE_DIR/data/uploads=/app/data/uploads 不在挂载点,
# 容器重建会丢全部处置照片, 而工单库里只剩 URL 悬空引用.
# MODEL_DIR 不设值: 默认即 /app/model (BASE_DIR/model), `-v./model:/app/model:ro` 挂载即用.
ENV HUITONG_DB=/data/huitong.db \
    AUTH_DB=/data/auth.db \
    UPLOAD_DIR=/data/uploads

# 8020: 控制台 + REST API (一体化单进程, 也是默认形态).
# 若拆 RPC 多进程部署 (python -m app.rpc.servers [judgment|edge|planner|all]),
# 各服务默认监听 50201/50202/50203 (RPC_*_PORT 可调), 按需 -p 发布;
# 单体形态下这些端口不监听, 无需发布.
EXPOSE 8020
VOLUME ["/data"]

# 存活探针: 直接打应用自带的健康检查接口
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8020/api/v1/health',timeout=3)"

# 容器里必须监听 0.0.0.0(不是 main() 里的 127.0.0.1), 外部才能访问
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8020"]
