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
- `probe_capture_size()`：用 OpenCV 做一次性尺寸探测（只在连接/重连时发生）；
- `FFmpegProcess`：stderr 排空、`read_into` 预分配读帧、单帧读超时（超时即 kill 子进程
  唤醒阻塞读），避免网络冻结时线程永久卡死；
- `FFmpegCapture`：对外只暴露 `read()` / `release()`；首帧失败时保留 ffmpeg 原始 stderr
  并回退软解一次，软解仍失败则把两段错误一起交给上层重连。

`RTSP_HWACCEL` 只接受固定枚举（`auto`/`cuda`/`qsv`/`d3d11va`/`vaapi`/`none` 等），
非法值在启动时告警并回退 `auto`，不会把任意字符串拼进命令行。

直播参数（`1280×720` 为例）：

```bash
ffmpeg -hide_banner -loglevel error -nostdin \
  -fflags nobuffer -flags low_delay -probesize 1000000 -analyzeduration 0 \
  -rtsp_transport tcp -hwaccel auto \
  -i rtsp://... -an -sn -dn \
  -vf fps=8,scale=1280:720 -pix_fmt bgr24 -f rawvideo pipe:1
```

本地文件回放额外加 `-stream_loop -1 -re`，按原生帧率循环，方便无摄像头联调。

### 4.2 `app/perception/rtsp.py`

- `FrameSample`：原始帧 + 时间戳 + 尺寸；`image_b64` 仅兼容旧回调时生成；
- `StreamWorker`：拉流线程 + 处理线程 + 最新帧队列；
- `StreamManager`：把 `FrameSample` 包装成 `FramePacket(image=...)` 送入 `Pipeline.ingest_frame()`；
- `status()` 额外返回 `transport`（ffmpeg/opencv）、`hwaccel`、`decode_backend`、`infer_fps`、`dropped_frames`。

线程生命周期：

- 处理线程用 `queue.get(timeout=0.2)` + `_stop` 事件退出，**不再依赖会被丢帧逻辑吞掉的 `None` 哨兵**；
  即使队列满、拉流线程还在写，`stop()` 也不会让处理线程永久阻塞在 `get()`；
- 每次 `start()` 新建队列并递增 `run_id`，上一轮残留线程看到 `run_id` 变化后自行退出，避免重复消费；
- 拉流主循环对 `capture.read()`、`frame.shape` 全量 `try/except`：解码/管道异常会写入
  `last_error`（含 ffmpeg stderr）、累加 `reconnects` 并进入退避重连，线程不会静默死亡；
- `stop()` 先置停止事件并释放管道；线程 3s 内未退出时在 `last_error` 中明确标注，不再谎报“已停止”。

读帧超时：`FFmpegCapture` 按 `3 / target_fps`（下限 5s、上限 30s）等待一帧；超时后由
`FFmpegProcess` kill 子进程并返回 `None`，上层走正常重连。

### 4.3 原始帧直通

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
| `RTSP_LOW_LATENCY` | 1 | nobuffer + low_delay |
| `RTSP_JPEG_QUALITY` | 90 | 1~100；越界自动夹到边界，仅兼容旧 `on_frame` 回调 |
| `STREAM_QUEUE_SIZE` | 1 | 最新帧队列容量 |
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

当前 `edge_onnx.py` 复用 Ecoscout 的 ONNX 后端，已有 CUDA 自动选择。继续提升单路帧率的顺序：

1. 换 `onnxruntime-gpu` / `onnxruntime-directml` / OpenVINO，确认 `providers` 生效；
2. INT8 量化（现场 300–500 帧校准）；
3. 合并垃圾/烟火模型，或对火焰/烟雾做级联（每 3 帧一次）；
4. 导出时融合 NMS，减少后处理。

### 7.3 线程预算

- 每站点 1 个拉流线程 + 1 个处理线程；
- `Pipeline.ingest_frame` 内部有全局锁，多站点会串行；当前 demo 规模可接受，后续可换成共享推理线程池；
- 端侧建议给 ffmpeg 留 1–2 核，`onnxruntime` 的 `intra_op` 设为物理核的 60% 左右。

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
| RTSP 尺寸探测多一次连接 | 目前用 OpenCV 打开一次拿分辨率 | 后续用 `ffprobe` 或解析 ffmpeg stderr |
| 分辨率中途变化 | 已用 `scale=W:H` 强制输出到探测尺寸；画面会被缩放而非错位 | 需要自适应时改为带帧头的容器（如 `nut`/`mjpeg`） |
| 硬件解码兼容性 | 首帧失败时保留原始 stderr 并回退软解一次；每次重连仍会先试硬解 | 记录失败设备，跨重连记忆并跳过硬解 |
| 多站点串行 | `Pipeline` 全局锁 | 改共享推理池 / 每站点独立队列 |
| 浏览器预览未接 | 控制台仍展示最近检测结果 | 可加 WebRTC/HLS 预览 |
| 延迟统计 | 目前只统计队列深度与帧率 | 增加 `capture_ts → case_ts` 的端到端耗时 |

---

## 10. 结论

这条链路的优化不是"把 ffmpeg 参数调快"，而是把职责拆开：

- **ffmpeg** 负责解码、抽帧、硬件加速；
- **拉流线程** 只保证拿到最新帧；
- **处理线程** 按自身能力消费，处理不过来就丢旧帧；
- **原始帧** 直通到模型，避免 JPEG/base64 往返。

四件事叠加后，采集帧率不再受推理拖累，端到端延迟有上界，画质也不再被中转损耗。
