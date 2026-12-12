"""慧瞳净界 Demo -- 配置.

所有可调参数都走环境变量, 默认值按“答辩现场可演示”的节奏压缩时间:
文档里的 30 分钟未处置升级, 在 demo 中由 ESCALATION_SECONDS 控制 (默认 180 秒).
"""

from __future__ import annotations

import math
import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from .options import HWACCEL_CHOICES, TRANSPORT_CHOICES

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # 仓库根 (data/ model/ samples/)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_positive_float(name: str, default: float) -> float:
    value = _env_float(name, default)
    if math.isfinite(value) and value > 0:
        return value
    warnings.warn(f"{name} 必须是有限正数，已回退为 {default}", RuntimeWarning, stacklevel=2)
    return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_int_map(name: str, default: dict[str, int]) -> dict[str, int]:
    """解析 `key=value,key=value` 形式的整数映射并覆盖到默认值上.

 例如 EDGE_CONFIRM_FRAMES="fire=2,overflow=5" 只改这两个事件的确认帧数,
 其余沿用内置表; 格式错误或空值静默忽略, 保证配置永远可用.
 """
    result = dict(default)
    for item in os.environ.get(name, "").split(","):
        key, sep, value = item.partition("=")
        if not sep:
            continue
        try:
            result[key.strip()] = int(value)
        except ValueError:
            continue
    return result


def _env_int_range(name: str, default: int, low: int, high: int) -> int:
    """读取整型配置并夹到合法区间，避免 0/负数等边界值在运行时静默失效。"""
    return min(high, max(low, _env_int(name, default)))


def _env_choice(name: str, default: str, choices: frozenset[str]) -> str:
    """按白名单校验枚举型配置，非法值回退默认值并显式告警。"""
    value = os.environ.get(name, default).strip().lower()
    if value not in choices:
        warnings.warn(
            f"{name}={value!r} 不在可选范围 {sorted(choices)} 内，已回退为 {default!r}",
            RuntimeWarning,
            stacklevel=2,
        )
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型配置，兼容常见真/假字面量，非法值回退默认值并显式告警。"""
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    warnings.warn(
        f"{name}={value} 无法识别，已回退为 {default}",
        RuntimeWarning,
        stacklevel=2,
    )
    return default


@dataclass(slots=True)
class Settings:
    app_name: str = "慧瞳净界 —— 社区垃圾站点智能识别与预警系统"
    version: str = "0.6.0-demo"
    api_prefix: str = "/api/v1"

    # 存储
    db_path: Path = field(
        default_factory=lambda: Path(os.environ.get("HUITONG_DB") or BASE_DIR / "data" / "huitong.db")
    )
    # 处置照片直传目录; Docker 下指向 /data/uploads 与业务库同卷持久化
    upload_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("UPLOAD_DIR") or BASE_DIR / "data" / "uploads")
    )

    # 边缘侧 (文档指标: 单路 ≥10 FPS, 端侧响应 ≤3 秒)
    infer_fps_target: float = _env_float("INFER_FPS_TARGET", 12.0)
    edge_confirm_frames: dict[str, int] = field(
        default_factory=lambda: _env_int_map(
            "EDGE_CONFIRM_FRAMES",
            {
                "fire": 2,
                "smoke": 2,
                "overflow": 3,
                "litter": 3,
                "mixed_waste": 2,
                "dumping": 2,
            },
        )
    )
    edge_close_misses: int = _env_int("EDGE_CLOSE_MISSES", 4)
    edge_cooldown_seconds: float = _env_float("EDGE_COOLDOWN_SECONDS", 45.0)

    escalation_seconds: float = _env_float("ESCALATION_SECONDS", 180.0)
    aggregate_window_seconds: float = _env_float("AGGREGATE_WINDOW_SECONDS", 300.0)
    suppress_fire_min_hits: int = _env_int("SUPPRESS_FIRE_MIN_HITS", 2)
    suppress_min_confidence: float = _env_float("SUPPRESS_MIN_CONFIDENCE", 0.55)
    # 研判实现: mock(规则化)/ agent(强制用智能体, ecoscout 为旧别名)/ auto(配了真 LLM 才用)
    reviewer_mode: str = os.environ.get("REVIEWER", "auto").lower()
    agent_provider: str = os.environ.get("AGENT_PROVIDER", "stub").lower()
    # 核销: 复检检测必开; VLM 图文核验按需叠加 (需要可用的 LLM provider)
    vlm_verify: bool = _env_bool("VLM_VERIFY", False)
    # 冷却策略: graded(本地分级表: 垃圾 15min / 烟火 90s, ecoscout 为旧别名) | builtin(统一冷却),
    # 再按比例缩放适配演示节奏
    cooldown_mode: str = os.environ.get("COOLDOWN_MODE", "graded").lower()
    cooldown_scale: float = _env_float("COOLDOWN_SCALE", 0.05)
    tracker_enabled: bool = _env_bool("TRACKER_ENABLED", True)

    # 满溢度来源: sim=模拟器推进 / vision=视觉反推 / fusion=有把握时用视觉
    fill_source: str = os.environ.get("FILL_SOURCE", "sim").lower()
    fill_overflow_floor: float = _env_float("FILL_OVERFLOW_FLOOR", 0.90)
    fill_litter_value: float = _env_float("FILL_LITTER_VALUE", 0.80)
    fill_ema_alpha: float = _env_float("FILL_EMA_ALPHA", 0.5)
    fill_min_confidence: float = _env_float("FILL_MIN_CONFIDENCE", 0.5)

    # 调度层
    fill_forecast_threshold: float = _env_float("FILL_FORECAST_THRESHOLD", 0.85)
    forecast_ema_alpha: float = _env_float("FORECAST_EMA_ALPHA", 0.4)
    forecast_window: int = _env_int("FORECAST_WINDOW", 30)
    depot_lat: float = _env_float("DEPOT_LAT", 23.4110)
    depot_lng: float = _env_float("DEPOT_LNG", 113.7300)
    # OR-Tools 求解预算: 小规模站点集 PATH_CHEAPEST_ARC 首解已与 GLS 长时间优化同质量
    # (8 站实测首解 1.3ms 与 GLS 1500ms 路线完全一致), 因此仅在站点数达到
    # route_solver_gls_min_stops 时才启用 GUIDED_LOCAL_SEARCH 并消耗 time_limit 预算.
    route_solver_time_limit_ms: int = _env_int("ROUTE_SOLVER_TIME_LIMIT_MS", 500)
    route_solver_gls_min_stops: int = _env_int("ROUTE_SOLVER_GLS_MIN_STOPS", 12)

    # 站点模拟器
    sim_enabled: bool = _env_bool("SIM_ENABLED", True)
    sim_tick_seconds: float = _env_float("SIM_TICK_SECONDS", 2.0)
    sim_fill_rate_per_min: float = _env_float("SIM_FILL_RATE_PER_MIN", 0.05)
    sim_infer_ms: float = _env_float("SIM_INFER_MS", 60.0)
    # Mock 研判的合成延迟妆饰 (ms): 仅用于演示台账观感, 压测时设 0
    sim_review_overhead_ms: float = _env_float("SIM_REVIEW_OVERHEAD_MS", 90.0)

    # 真实模型 (仓库内 model/ 下的 YOLOv8 ONNX, app/yolo_backend.py 自包含解码)
    model_enabled: bool = _env_bool("MODEL_ENABLED", True)
    # 检测器形态: twin(纯数字孪生)/ local(本进程 ONNX)/ http(调 Ecoscout 服务)
    detector_mode: str = os.environ.get("DETECTOR_MODE", "local").lower()
    ecoscout_api: str = os.environ.get("ECOSCOUT_API", "http://127.0.0.1:8010")
    ecoscout_api_timeout: float = _env_float("ECOSCOUT_API_TIMEOUT", 2.5)
    # 调用 Ecoscout 时是否让它落库/落图: 默认 false -- 只做纯推理, 台账以 demo 为唯一权威
    ecoscout_persist: bool = _env_bool("ECOSCOUT_PERSIST", False)
    ecoscout_with_image: bool = _env_bool("ECOSCOUT_WITH_IMAGE", False)
    bin_color_enabled: bool = _env_bool("BIN_COLOR_ENABLED", True)
    bin_color_model: str = os.environ.get(
        "BIN_COLOR_MODEL", str(BASE_DIR / "model" / "bin_color_resnet18.pt")
    )
    model_dir: str = os.environ.get("MODEL_DIR", str(BASE_DIR / "model"))
    model_files: tuple[str, ...] = tuple(
        f.strip()
        for f in os.environ.get(
            "MODEL_FILES", "Garbage/best.onnx,fire_smoke_p2.onnx"
        ).split(",")
        if f.strip()
    )
    model_conf_threshold: float = _env_float("MODEL_CONF", 0.35)
    model_iou_threshold: float = _env_float("MODEL_IOU", 0.45)
    model_nms_mode: str = _env_choice("MODEL_NMS", "hard", frozenset({"hard", "soft-gaussian", "soft-linear", "diou"}))
    model_nms_sigma: float = _env_positive_float("MODEL_NMS_SIGMA", 0.5)
    # ONNX Runtime 线程预算: 多个模型各自持有一个 session, 默认按 CPU/模型数均分,
    # 避免每个 session 都开满线程导致端侧严重超卖
    ort_intra_op_threads: int = _env_int_range("ORT_INTRA_OP_THREADS", 0, 0, 64)
    ort_inter_op_threads: int = _env_int_range("ORT_INTER_OP_THREADS", 1, 0, 16)
    # ORT 线程自旋: 1=低延迟(默认), 0=空闲时让出 CPU, 与解码进程共存时更省电
    ort_allow_spinning: int = _env_int_range("ORT_ALLOW_SPINNING", 1, 0, 1)
    # OpenCV 线程数: 端侧与 ONNX 共享 CPU, 默认 1 避免 cv2 内部再开满核导致超订;
    # 0=不干预, 沿用 OpenCV 默认(等于核数)
    opencv_num_threads: int = _env_int_range("OPENCV_NUM_THREADS", 1, 0, 64)
    # 上传/安卓相机帧的最长边上限: 0=不缩放; 4K 手机图先缩到 1280 再做推理/颜色分类
    ingest_max_dim: int = _env_int_range("INGEST_MAX_DIM", 1280, 0, 8192)
    # 解压炸弹防护: 字节数上限挡不住小压缩包解码成巨型位图, 解码前先解析头部校验像素数
    max_image_pixels: int = _env_int_range("MAX_IMAGE_PIXELS", 25_000_000, 1_000_000, 200_000_000)
    samples_dir: Path = field(default_factory=lambda: BASE_DIR / "samples")

    # 推送: Apprise 支持企业微信/钉钉/邮件/短信等上百种通道
    apprise_urls: tuple[str, ...] = tuple(
        u.strip() for u in os.environ.get("APPRISE_URLS", "").split(",") if u.strip()
    )

    # 感知层: 取帧来源 sim(模拟器)/ rtsp(实时拉流)
    frame_source: str = os.environ.get("FRAME_SOURCE", "sim").lower()
    rtsp_target_fps: float = _env_float("RTSP_TARGET_FPS", 2.0)
    rtsp_reconnect_seconds: float = _env_float("RTSP_RECONNECT_SECONDS", 3.0)
    # 重连抖动比例: 0=确定性退避(仅测试用), 0.25 表示实际等待落在基准值的 75%~125%
    # 多路同时断网时若不加抖动, 所有 worker 会同步重连, 形成连接风暴
    rtsp_reconnect_jitter: float = min(max(_env_float("RTSP_RECONNECT_JITTER", 0.25), 0.0), 1.0)
    # cv2.VideoCapture 打开超时 (FFmpeg 后端): 死地址不设超时会让拉流线程长时间阻塞
    rtsp_open_timeout_ms: int = _env_int("RTSP_OPEN_TIMEOUT_MS", 5000)
    # 时序表保留窗口 (edge_frames / fill_samples / audit_logs): 0 = 不清理
    retention_hours: float = _env_float("RETENTION_HOURS", 24.0)
    rtsp_urls: dict[str, str] = field(
        default_factory=lambda: {
            key.strip(): value.strip()
            for key, _, value in (
                item.partition("=") for item in os.environ.get("RTSP_URLS", "").split(",") if "=" in item
            )
            if key.strip() and value.strip()
        }
    )
    # 拉流解码：ffmpeg 优先，失败自动回退 OpenCV
    rtsp_use_ffmpeg: bool = _env_bool("RTSP_USE_FFMPEG", True)
    rtsp_hwaccel: str = _env_choice("RTSP_HWACCEL", "auto", HWACCEL_CHOICES)
    rtsp_transport: str = _env_choice("RTSP_TRANSPORT", "tcp", TRANSPORT_CHOICES)
    rtsp_low_latency: bool = _env_bool("RTSP_LOW_LATENCY", True)
    # JPEG 质量必须在 1~100：0 会让部分 OpenCV 构建编码失败，旧回调链路整段丢帧
    rtsp_jpeg_quality: int = _env_int_range("RTSP_JPEG_QUALITY", 90, 1, 100)
    stream_queue_size: int = _env_int("STREAM_QUEUE_SIZE", 1)
    ffmpeg_binary: str = os.environ.get("FFMPEG_BINARY", "")
    # 单帧读超时: 0=按 3 个帧间隔自动 (5~30s); 大于 0 时以配置为准
    rtsp_read_timeout_ms: int = _env_int_range("RTSP_READ_TIMEOUT_MS", 0, 0, 60_000)
    # ffmpeg 的 RTSP/TCP I/O 超时, 网络冻结时让 ffmpeg 自己退出, 与看门狗互为兜底
    rtsp_io_timeout_ms: int = _env_int_range("RTSP_IO_TIMEOUT_MS", 5000, 0, 60_000)
    # 尺寸探测缓存 / 硬解失败记忆, 避免每次重连多占一路摄像头或重复踩硬解
    rtsp_probe_cache_seconds: float = max(0.0, _env_float("RTSP_PROBE_CACHE_SECONDS", 600.0))
    # ffprobe 探测超时: 0=禁用 ffprobe, 直接用 OpenCV 探测 (OpenCV 会多占一路 RTSP 会话)
    rtsp_probe_timeout_ms: int = _env_int_range("RTSP_PROBE_TIMEOUT_MS", 3000, 0, 60_000)
    rtsp_hwaccel_retry_seconds: float = max(0.0, _env_float("RTSP_HWACCEL_RETRY_SECONDS", 600.0))
    # 卡流判定: 必须大于读超时, 实际阈值取 max(本值, 读超时+1s)
    rtsp_stall_seconds: float = max(0.0, _env_float("RTSP_STALL_SECONDS", 10.0))
    # 并发拉流上限: 0=不限制; 1080p 软解约 0.5~1.5 核/路, 按机器 CPU 留 20~30% 余量
    rtsp_max_streams: int = _env_int_range("RTSP_MAX_STREAMS", 8, 0, 128)
    # 解码线程: 0=按源分辨率自动(<=1080p 用 1, 更大用 2); 4K 软解单线程会读不动管道
    rtsp_decode_threads: int = _env_int_range("RTSP_DECODE_THREADS", 0, 0, 16)
    # 已知分辨率时直接写死, 可完全省掉额外一路 RTSP 探测会话 (0=自动探测)
    rtsp_width: int = _env_int_range("RTSP_WIDTH", 0, 0, 7680)
    rtsp_height: int = _env_int_range("RTSP_HEIGHT", 0, 0, 4320)
    # 自动探测时把过大的源（如 4K）等比压到最长边上限, 避免每帧搬运 20MB+
    rtsp_max_dim: int = _env_int_range("RTSP_MAX_DIM", 1280, 0, 7680)

    # CORS 允许来源 (逗号分隔): 小程序 H5 原型等跨域前端联调用;
    # 默认 * 是演示口径 -- 认证走 Bearer 头而非 Cookie, 浏览器不会自动带凭据, 风险有限;
    # 生产部署应收紧为具体前端域名. 同源伺服 (控制台 / /static/miniprogram.html) 不经过 CORS.
    cors_origins: str = os.environ.get("CORS_ORIGINS", "*")

    # 认证与授权 (fastapi-users + Casbin; 默认关闭, 开启后强制登录与数据范围)
    auth_enabled: bool = _env_bool("AUTH_ENABLED", False)
    jwt_secret: str = os.environ.get("JWT_SECRET", "huitong-dev-secret-change-me-in-prod")
    jwt_lifetime_seconds: int = _env_int("JWT_LIFETIME_SECONDS", 12 * 3600)
    auth_db_path: Path = field(
        default_factory=lambda: Path(os.environ.get("AUTH_DB") or BASE_DIR / "data" / "auth.db")
    )

    # gRPC 可选层（狭义 RPC）：三个服务地址为空 → 用进程内实现；配了地址但不可用 → 自动降级
    # 服务进程用 `python -m app.rpc.servers [judgment|edge|planner|all]` 启动
    rpc_judgment_url: str = os.environ.get("RPC_JUDGMENT_URL", "")   # 例 127.0.0.1:50201
    rpc_edge_url: str = os.environ.get("RPC_EDGE_URL", "")           # 例 127.0.0.1:50202
    rpc_planner_url: str = os.environ.get("RPC_PLANNER_URL", "")     # 例 127.0.0.1:50203
    rpc_timeout: float = _env_float("RPC_TIMEOUT", 3.0)
    # 单条 RPC 消息上限（MB）：处置照片 base64 可达 8MB，gRPC 默认 4MB 会直接拒收
    rpc_max_message_mb: int = _env_int("RPC_MAX_MESSAGE_MB", 32)
    # 熔断器: 连续失败 N 次后断开熔断 cooldown 秒, 期间直接走本地实现不再等待 timeout;
    # cooldown 结束后放行一次半开探测, 成功则闭合, 失败则重新断开
    rpc_circuit_failures: int = _env_int("RPC_CIRCUIT_FAILURES", 3)
    rpc_circuit_cooldown: float = _env_float("RPC_CIRCUIT_COOLDOWN", 30.0)
    rpc_judgment_port: int = _env_int("RPC_JUDGMENT_PORT", 50201)
    rpc_edge_port: int = _env_int("RPC_EDGE_PORT", 50202)
    rpc_planner_port: int = _env_int("RPC_PLANNER_PORT", 50203)

    # VLM(可选真实大模型; 未配置时走规则化 Mock 研判)
    llm_base_url: str = os.environ.get("LLM_BASE_URL", "")
    llm_api_key: str = os.environ.get("LLM_API_KEY", "")
    llm_model: str = os.environ.get("LLM_MODEL", "")
    llm_vlm_model: str = os.environ.get("LLM_VLM_MODEL", "")
    llm_temperature: float = _env_float("LLM_TEMPERATURE", 0.2)
    llm_max_tokens: int = _env_int("LLM_MAX_TOKENS", 1024)
    llm_timeout: float = _env_float("LLM_TIMEOUT", 8.0)
    # 研判/推送异步化: ingest 立案后立即返回, VLM 研判与分级推送由后台线程池完成.
    # 否则一次慢 LLM 调用 (超时 8s) 必然突破火警 5s 推送 SLA; 0=回退同步路径便于调试.
    review_async: bool = _env_bool("REVIEW_ASYNC", True)
    review_workers: int = _env_int_range("REVIEW_WORKERS", 4, 1, 32)
    # 在线链路不叠加重试: openai SDK 默认 max_retries=2, 一次失败要 3×timeout 才回落规则,
    # 会把"研判不可用"的感知延迟放大到分钟级. 需要重试时显式配大.
    llm_max_retries: int = _env_int("LLM_MAX_RETRIES", 0)
    # 连续失败到阈值后直接走规则, 冷却期结束再放行一次试探, 避免每次都等满 timeout
    llm_breaker_threshold: int = _env_int("LLM_BREAKER_THRESHOLD", 3)
    llm_breaker_cooldown: float = _env_float("LLM_BREAKER_COOLDOWN", 60.0)


settings = Settings()
