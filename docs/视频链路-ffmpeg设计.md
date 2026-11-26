# 视频感知链路：ffmpeg 高帧率 / 低延迟设计

> 项目：慧瞳净界（HuiTongDemo）
> 范围：`app/perception/rtsp.py`、`app/media/ffmpeg.py`、`app/core/config.py`、`app/core/contracts.py`、`app/perception/edge_onnx.py`、`app/perception/edge_http.py`
> 目标：单路 ≥10 FPS 的稳定采样、端侧响应 ≤3 秒、画面质量不因链路二次劣化

---

## 1. 背景

慧瞳净界的视频入口是 RTSP 摄像头（`FRAME_SOURCE=rtsp`）或本地视频回放。原有感知层 `StreamWorker` 的工作方式：

```text
cv2.VideoCapture.read()          # 每帧都读
  → cv2.imencode(".jpg", ...)    # 每帧 JPEG 编码
  → base64                       # 字符串膨胀约 33%
  → on_frame 回调
      → pipeline.ingest_frame()  # 全局锁内同步推理
  → sleep 补足 target_fps
```

这条链路有三个结构性问题：

1. **推理阻塞采集**：回调在拉流线程里同步执行，推理一慢，RTSP 缓冲就堆积，延迟持续增长；
2. **强制 JPEG 往返**：感知层编码、边缘层再 base64 解码，既损失画质又浪费 CPU；
3. **抽帧方式低效**：`cv2` 仍按源帧率解码全部帧，再靠 `sleep` 丢掉多余帧，高分辨率下解码开销白白浪费。

在本机（8 vCPU、无 GPU）用 720p 视频、250 ms 模拟推理、目标 10 FPS 实测：旧链路 5 秒只处理 20 帧（3.93 fps），且读取被阻塞；实时流场景下相当于每秒积压约 6 帧，3 秒后延迟已不可接受。

---

## 2. 设计目标

| 指标 | 目标 | 说明 |
|---|---|---|
| 采集帧率 | 稳定达到 `RTSP_TARGET_FPS` | 不被推理拖慢 |
| 推理帧率 | 由模型能力决定，单独统计 | 处理不过来时丢旧帧 |
| 端到端延迟 | 队列深度 ≤1，无累积 | 永远处理最新帧 |
| 画质 | 原始帧直通，不做 JPEG 中转 | 仅 HTTP 模式按需编码 |
| 兼容性 | ffmpeg 不可用时回退 OpenCV | 演示环境不能因缺依赖启动失败 |

---

## 3. 总体设计

```text
                 ┌──────────────────────────────┐
                 │ ffmpeg（低延迟 + 硬件解码）   │
                 │ -vf fps=N 在解码侧抽帧        │
                 └──────────────┬───────────────┘
                                │ bgr24 rawvideo
                                ▼
                    ┌───────────────────────┐
                    │ 拉流线程               │
                    │ 读满一帧 → FrameSample │
                    └──────────┬────────────┘
                               │ 最新帧队列（容量 1）
                               ▼
                    ┌───────────────────────┐
                    │ 处理线程               │
                    │ 原始帧 → pipeline      │
                    │ （推理/规则/工单）      │
                    └───────────────────────┘
```

两个线程、一个容量为 1 的队列：

- 拉流线程只负责"拿到最新画面"，绝不做推理、JPEG 编码；
- 处理线程消费最新帧；处理慢时队列丢弃的是**旧帧**，不是新帧；
- `captured_frames`、`dropped_frames`、`reader_fps`、`infer_fps`、`queue_depth` 全部暴露到 `/api/v1/streams`。

### 3.1 为什么容量是 1

实时监控的目标不是"每帧都算"，而是"算最新的那帧"。容量 1 等价于：

```text
新帧到达 → 若处理线程还在忙，丢掉排队中的旧帧 → 放入新帧
```

这样端到端延迟上限约为 `1 / infer_fps`，不会随时间增长。若业务需要完整轨迹，应降低 `RTSP_TARGET_FPS` 或提升推理能力，而不是把队列做大。

### 3.2 抽帧放在解码侧

`ffmpeg -vf fps=8` 直接输出每秒 8 帧的 rawvideo：

- Python 不再读取并丢弃 30 fps 的多余帧；
- 管道带宽从 1080p30 的约 186 MB/s 降到 8 fps 的约 50 MB/s；
- 时间戳由 ffmpeg 统一，避免 `sleep` 漂移。

---

## 4. 模块说明

### 4.1 `app/media/ffmpeg.py`

- `find_ffmpeg()`：`FFMPEG_BINARY` > `imageio-ffmpeg` 自带二进制 > `PATH`；
- `build_capture_cmd()`：构建拉流命令，按 url 自动区分直播/文件；`-vf` 同时带
  `fps=N` 和 `scale=W:H`，把输出强制到探测尺寸，保证 rawvideo 每帧字节数固定；
- `probe_capture_size()`：先试 `ffprobe`（若可用）读宽高，失败再回退 OpenCV；按 URL 做
  TTL 缓存，避免每次重连多占一路摄像头会话；已知分辨率时用 `RTSP_WIDTH/RTSP_HEIGHT` 直接
  跳过探测；自动探测到 4K 时等比压到 `RTSP_MAX_DIM`（默认 1280），避免每帧搬运 20MB+；
  `imageio-ffmpeg` 只分发 ffmpeg、不带 ffprobe，因此探测链必须允许静默降级；
- `FFmpegProcess`：stderr 排空、`read_into` 预分配读帧、单帧读超时；每个进程只保留一个
  看门狗线程（不再每帧创建 `Timer`），超时即 kill 子进程唤醒阻塞读；
- `FFmpegCapture`：对外只暴露 `read()` / `release()`；首帧失败时保留 ffmpeg 原始 stderr
  并回退软解一次；设备级硬解失败会记入进程级缓存（`RTSP_HWACCEL_RETRY_SECONDS`），
  期内重连直接走软解，避免每次重连都白等一次硬解初始化。

`RTSP_HWACCEL` 只接受固定枚举（`auto`/`cuda`/`qsv`/`d3d11va`/`vaapi`/`none` 等），
非法值在启动时告警并回退 `auto`，不会把任意字符串拼进命令行。枚举与校验统一放在
`app/core/options.py`，配置层和媒体层共享，避免 core → media 的反向依赖。

直播参数（`1280×720`、5s I/O 超时为例）：

```bash
ffmpeg -hide_banner -loglevel error -nostdin \
  -fflags nobuffer -flags low_delay -probesize 500000 -analyzeduration 0 \
  -rtsp_transport tcp -timeout 5000000 -rw_timeout 5000000 -threads 1 \
  -hwaccel auto -i rtsp://... -an -sn -dn \
  -vf fps=8,scale=1280:720 -pix_fmt bgr24 -f rawvideo pipe:1
```

- `-timeout` / `-rw_timeout` 走 RTSP demuxer 与 I/O 层，网络冻结时让 ffmpeg 自己退出，
  与 Python 侧读超时互为兜底；
- `-probesize` 从 1MB 降到 500KB，减少首帧等待；
- `-threads 1` 关闭多余解码帧线程，降低直播延迟；2~15 fps 抽帧场景足够。

本地文件回放额外加 `-stream_loop -1 -re`，按原生帧率循环，方便无摄像头联调。

### 4.2 `app/perception/rtsp.py`

- `FrameSample`：原始帧 + 时间戳 + 尺寸；`image_b64` 仅兼容旧回调时生成；
- `StreamWorker`：拉流线程 + 处理线程 + 最新帧队列；
- `StreamManager`：把 `FrameSample` 包装成 `FramePacket(image=...)` 送入 `Pipeline.ingest_frame()`；
- `status()` 额外返回 `transport`（ffmpeg/opencv）、`hwaccel`、`fallback_reason`、`decode_backend`、
  `infer_fps`、`dropped_frames`、`queue_wait_ms`、`last_frame_age_seconds`、`stalled`，
  以及顶层 `max_streams` / `active_streams` / `stalled_count`。

线程生命周期：

- 处理线程用 `queue.get(timeout=0.2)` + `_stop` 事件退出，**不再依赖会被丢帧逻辑吞掉的 `None` 哨兵**；
  即使队列满、拉流线程还在写，`stop()` 也不会让处理线程永久阻塞在 `get()`；
- 每次 `start()` 新建队列并递增 `run_id`，上一轮残留线程看到 `run_id` 变化后自行退出，避免重复消费；
- 拉流主循环对 `capture.read()`、`frame.shape` 全量 `try/except`：解码/管道异常会写入
  `last_error`（含 ffmpeg stderr）、累加 `reconnects` 并进入退避重连，线程不会静默死亡；
- `stop()` 先置停止事件并释放管道；线程 3s 内未退出时在 `last_error` 中明确标注，不再谎报“已停止”。

读帧超时：`FFmpegCapture` 按 `RTSP_READ_TIMEOUT_MS` 或 `3 / target_fps`（下限 5s、上限 30s）
等待一帧；超时后由 `FFmpegProcess` kill 子进程并返回 `None`，上层走正常重连。
`RTSP_IO_TIMEOUT_MS` 同时下发给 ffmpeg 的 `-timeout` / `-rw_timeout`，两层互为兜底。

### 4.3 观测与准入

- `queue_wait_ms`：帧从解码完成（`sample.ts`）到真正进入处理线程的排队耗时，保留最近 60 帧的均值与峰值；
- `last_frame_age_seconds`：`state=running` 时距最近一帧的秒数；
- `stalled`：`running` 且 `age > max(RTSP_STALL_SECONDS, 读超时 + 1s)`，避免把慢启动误判成卡流；
- `GET /metrics` 新增 `sensing` 汇总：`active_streams` / `max_streams` / `stalled_count` /
  `dropped_frames` / `reconnects` / `avg_queue_wait_ms`；`GET /streams` 仍提供逐站点明细；
- 准入：`RTSP_MAX_STREAMS` 限制存活拉流线程数（含重连中的线程），超限时 `start` 抛
  `ValueError`，API 返回 400，避免多站点把 CPU/句柄打满。

### 4.4 原始帧直通

`FramePacket` 新增可选字段：

```python
image: Any | None = None  # BGR ndarray，RTSP 直通
```

- `OnnxDetector.detect()` 优先使用 `frame.image`，没有才解码 `image_b64`；
- `EcoscoutHttpDetector` 在 HTTP 模式下按需把原始帧编码一次（跨进程只能走 base64）；
- `Pipeline._update_fill_from_vision` 判断"是否有真实画面"时同时接受两种字段。

旧调用方（上传图片、Base64 抓拍、处置回传）完全不受影响。

---

## 5. 配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `FRAME_SOURCE` | sim | `rtsp` 时启用拉流 |
| `RTSP_URLS` | 空 | `ST-A=rtsp://...,ST-B=...` |
| `RTSP_TARGET_FPS` | 2 | 解码侧抽帧目标；高帧率演示可设 8–15 |
| `RTSP_USE_FFMPEG` | 1 | 0 强制 OpenCV |
| `RTSP_HWACCEL` | auto | auto/cuda/qsv/d3d11va/vaapi/none 等固定枚举；非法值告警并回退 auto |
| `RTSP_TRANSPORT` | tcp | tcp/udp/udp_multicast |
| `RTSP_LOW_LATENCY` | 1 | nobuffer + low_delay + 单解码线程 |
| `RTSP_IO_TIMEOUT_MS` | 5000 | ffmpeg `-timeout` / `-rw_timeout`，0=不设置 |
| `RTSP_OPEN_TIMEOUT_MS` | 5000 | OpenCV 探测/回退时的打开超时，防死地址阻塞 |
| `RTSP_READ_TIMEOUT_MS` | 0 | 单帧读超时；0=按帧率自动（5~30s） |
| `RTSP_STALL_SECONDS` | 10 | 卡流阈值；实际取 max(本值, 读超时+1s) |
| `RTSP_WIDTH` / `RTSP_HEIGHT` | 0 / 0 | 已知分辨率时写死，省掉额外探测会话 |
| `RTSP_MAX_DIM` | 1280 | 自动探测时把 4K 源等比压到最长边上限；0=不压 |
| `RTSP_PROBE_CACHE_SECONDS` | 600 | 尺寸探测缓存；0=每次重连重新探测 |
| `RTSP_PROBE_TIMEOUT_MS` | 3000 | ffprobe 探测超时；0=禁用 ffprobe，直接用 OpenCV |
| `RTSP_RECONNECT_JITTER` | 0.25 | 重连抖动比例；0=确定性退避（仅测试用） |
| `RTSP_HWACCEL_RETRY_SECONDS` | 600 | 硬解失败记忆；期内重连直接走软解 |
| `RTSP_MAX_STREAMS` | 8 | 并发拉流上限；0=不限制 |
| `RTSP_DECODE_THREADS` | 0 | 解码线程；0=按源分辨率自动（≤1080p 用 1，更大用 2 并切 `-thread_type slice`） |
| `RTSP_JPEG_QUALITY` | 90 | 1~100；越界自动夹到边界，仅兼容旧 `on_frame` 回调 |
| `STREAM_QUEUE_SIZE` | 1 | 最新帧队列容量 |
| `ORT_INTRA_OP_THREADS` | 0 | 每个 ONNX session 的 intra-op 线程；0=按 CPU/模型数均分 |
| `ORT_ALLOW_SPINNING` | 1 | 1=自旋等待（低延迟）；0=空闲让出 CPU，与解码共存时更省电 |
| `OPENCV_NUM_THREADS` | 1 | cv2 线程数；1=不与 ONNX 抢核；0=沿用 OpenCV 默认（=核数） |
| `ORT_INTER_OP_THREADS` | 1 | ONNX session inter-op 线程 |
| `INGEST_MAX_DIM` | 1280 | 上传/安卓相机帧最长边上限；0=不缩放 |
| `FFMPEG_BINARY` | 空 | 自定义 ffmpeg 路径 |

接口变化：`GET /api/v1/streams` 的站点行新增上述统计字段，原有字段保持兼容。

---

## 6. 实测

环境：8 vCPU / 16 GB / 无 GPU，720p/30fps 本地视频模拟直播，目标 10 FPS。

### 6.1 采集性能

| 目标帧率 | 实测稳态 | 首帧启动 |
|---|---|---|
| 10 fps | 10.2 fps | 0.11 s（`hwaccel=none`）/ 1.08 s（`auto`，本机无 GPU 探测后回退） |
| 30 fps | 33.1 fps | 0.11 s |

说明：`auto` 在没有可用硬件解码的机器上会先尝试多个加速器，带来约 1 秒启动延迟；本地文件回放已固定用 `none`，实时流建议在确认设备有 GPU/NPU 后再开 `auto`。

### 6.2 解耦效果（250 ms 模拟推理，10 fps 采样，5 秒）

| 指标 | 旧链路（同步） | 新链路（解耦） |
|---|---|---|
| 采集帧数 | 被阻塞，等同处理数 | 50（10.2 fps） |
| 处理帧数 | 20（3.93 fps） | 20（4.0 fps） |
| 丢弃旧帧 | 无（积压在缓冲） | 29 |
| 队列深度 | 不可控 | ≤1 |
| 端到端延迟 | 随运行时间增长 | 约 1 / 4.0 ≈ 0.25 s |

### 6.3 JPEG 中转成本

| 分辨率 | `cv2.imencode` JPEG q90 |
|---|---|
| 1280×720 | 2.2 ms/帧 |
| 1920×1080 | 4.7 ms/帧 |

单看 CPU 占比不算致命，但它是**每帧固定开销 + 画质损失**；原始帧直通后两项都消失。

---

## 7. 端侧部署

### 7.1 硬件解码选择

| 平台 | 建议 |
|---|---|
| Windows + Intel 核显 | `RTSP_HWACCEL=d3d11va` 或 `qsv` |
| Windows + NVIDIA | `RTSP_HWACCEL=cuda` |
| Linux + Intel/AMD | `RTSP_HWACCEL=vaapi`（需 `/dev/dri` 权限） |
| RK3588 | 厂商 BSP 的 ffmpeg（`h264_rkmpp`），或改用 GStreamer MPP |
| 无加速 | `RTSP_HWACCEL=none`，优先降 `RTSP_TARGET_FPS` |

`auto` 适合"不确定设备是否有硬件解码"的演示环境，但会多约 1 秒启动探测。

### 7.2 模型侧

当前 `app/perception/yolo_backend.py` 使用自包含 `YoloOnnxBackend`（onnxruntime CPU）：

- 每个 session 的 `intra_op_num_threads` 由 `ORT_INTRA_OP_THREADS` 控制，默认按
  `CPU 核数 / 模型数` 均分（上限 4），避免 3 个模型各自开满线程；
- 多模型推理共用 `OnnxDetector` 内的一个 `ThreadPoolExecutor`（大小=模型数），
  不再每帧创建线程池，也避免多站点并发时线程数膨胀；
- 同尺寸模型共享一份 letterbox blob，预处理每帧只做一次。

继续提升单路帧率的顺序：

1. 换 `onnxruntime-gpu` / `onnxruntime-directml` / OpenVINO，确认 `providers` 生效；
2. INT8 量化（现场 300–500 帧校准）；
3. 合并垃圾/烟火模型，或对火焰/烟雾做级联（每 3 帧一次）；
4. 导出时融合 NMS，减少后处理。

### 7.3 线程与内存预算

- 每站点 1 个 ffmpeg 进程 + 拉流线程 + 处理线程；推理在各站点处理线程并发，
  `Pipeline` 的全局锁只守规则/工单/台账写入；
- 模型并行由共享池限制在“模型数”个任务，不会随站点数线性膨胀；
- ffmpeg 侧 `-threads 1` + `-sws_flags fast_bilinear` 降低解码帧线程和缩放开销；
- 端侧建议给 ffmpeg 留 1–2 核，`onnxruntime` 的 intra-op 按实际压测调，
  4 核机器建议 1，8 核机器 2；
- 采集侧优先接摄像头**子码流**（640/720p、15fps），比在主码流上抽 2fps 省一整轮解码。

### 7.4 安卓相机接入

- 安卓端每 2s 一帧时，直接走 `POST /stations/{id}/frames`（multipart）最省：
  服务端把 JPEG 一次解码成 BGR ndarray，不再 base64 编码后由检测器二次解码；
- `INGEST_MAX_DIM`（默认 1280）会先把 3~4K 手机图缩到 1280 再做 letterbox/颜色分类；
- 若安卓端已装 RTSP 服务（如 IP Webcam），可直接把地址填进 `RTSP_URLS`，
  服务端会走同一套 ffmpeg 低延迟链路。

---

## 8. 兼容性与回退

- `RTSP_USE_FFMPEG=0` 或 ffmpeg 缺失 → 自动 `_Capture`（OpenCV），行为与旧版一致；
- `on_frame` 旧回调仍可用，内部按需 JPEG 编码；
- `image_b64` 字段保留，上传/HTTP/旧测试不受影响；
- `FramePacket.image` 为可选字段，序列化路径不涉及它（`EdgeResult` 才落库）。

---

## 9. 风险与后续

| 项 | 说明 | 计划 |
|---|---|---|
| RTSP 尺寸探测多一次连接 | 已改为 ffprobe 优先、OpenCV 兜底；仍按 URL TTL 缓存，已知分辨率可用 `RTSP_WIDTH/HEIGHT` 完全跳过 | 目标设备若装系统 ffmpeg，保持 `FFPROBE_BINARY` 指向同目录即可；未装则维持 OpenCV 探测 |
| 分辨率中途变化 | 已用 `scale=W:H` 强制输出到探测尺寸；画面会被缩放而非错位 | 需要自适应时改为带帧头的容器（如 `nut`/`mjpeg`） |
| 硬件解码兼容性 | 首帧失败保留原始 stderr 并回退软解；设备级失败在进程内记忆 10 分钟 | 按 codec/profile 细分失败原因，避免误拉黑 |
| 多站点资源 | 推理已由共享 ONNX 线程池并发，池大小按 `RTSP_MAX_STREAMS` 设上限；缺少显式 CPU/显存配额 | 增加每路资源采样与调度，按实测动态调整并发上限 |
| 浏览器预览未接 | 控制台仍展示最近检测结果 | 可加 WebRTC/HLS 预览 |
| 延迟统计 | 已有队列等待、帧龄与卡流标记 | 增加 `capture_ts → case_ts` 的端到端耗时 |
| 真实 RTSP 回归 | CI 只用本地文件 + 假进程覆盖逻辑分支 | 加 mediamtx nightly / 管道半途 SIGSTOP 故障注入 |

---

## 10. 结论

这条链路的优化不是"把 ffmpeg 参数调快"，而是把职责拆开：

- **ffmpeg** 负责解码、抽帧、硬件加速；
- **拉流线程** 只保证拿到最新帧；
- **处理线程** 按自身能力消费，处理不过来就丢旧帧；
- **原始帧** 直通到模型，避免 JPEG/base64 往返。

四件事叠加后，采集帧率不再受推理拖累，端到端延迟有上界，画质也不再被中转损耗。
