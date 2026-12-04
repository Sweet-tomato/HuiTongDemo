# 慧瞳净界 —— 社区垃圾站点智能识别与预警系统（Demo）

> **一句话定位**：按《第十九届"挑战杯"广东大学生课外学术科技作品竞赛 · 参赛作品申报表》实现的**可运行五层 Demo**——摄像头一帧画面进来，经边缘检测、规则引擎去抖立案、二次研判（可接真实 VLM）、分级推送、拍照回传复检核销，最后用满溢预测 + OR-Tools 排清运路线，全流程在 `http://127.0.0.1:8020` 的控制台上可看可点。

| 项 | 值 |
| --- | --- |
| 版本 | `0.6.0-demo`（`app/core/config.py: settings.version`） |
| 后端 | FastAPI + SQLite（单进程，默认演示无需外部服务） |
| Web 管理端 | `/static/webadmin.html`（可选择演示数据或连接真实接口）；旧版演示控制台为 `/` 与 `/console` |
| 接口 | `/api/v1` 下共 **54** 个操作（50 个路径，含认证和演示接口）；`/docs` 提供可交互的 OpenAPI 文档 |
| 端口 | `8020` |
| 测试 | `python -m pytest --collect-only -q tests` 收集 **190** 个用例，其中 `tests/test_flow.py` 56 个；依赖本地权重或样张的用例按条件跳过 |
| 演示数据 | 8 个站点（`ST-A`…`ST-H`）、6 类事件、6 个一键剧本 |

**文档地图**

| 文件 | 内容 |
| --- | --- |
| `README.md`（本文） | 定位、架构、快速开始、开源件表、接口清单、主链路、规则、环境变量、演示脚本、边界 |
| `/docs`（运行中） | 完整接口表、请求模型与在线调试（**含演示接口**） |
| `docs/接口说明-正式版.md` | **正式业务接口**（41 个路径 / 45 个操作），已过滤 6 个演示专用路径以及 `forced_*`、`simulate_unresolved` 等演示字段 |
| `docs/openapi.business.json` | 过滤后的机器可读规范（可生成前端 TS 类型），由 `tools/export_business_openapi.py` 导出 |
| `docs/架构说明.md` | 五层数据流、模块职责、数据表、关键设计取舍 |
| `docs/设计决策说明.md` | 主链路的实现约束、异常分支与测试背景 |
| `docs/视频链路-ffmpeg设计.md` | 感知层 ffmpeg 拉流、解码侧抽帧、采集/推理解耦与端侧配置 |
| `docs/视频链路-阶段报告.md` | 本阶段改动、实测数据、测试口径与后续计划 |

---

## 1. 五层架构

申报表定义的「感知层 → 边缘层 → 智能层 → 应用层 → 调度层」，在本 demo 中各自落成**可替换的 Protocol + 一个默认实现**：

| 层 | 职责 | 实现 | 文件 |
| --- | --- | --- | --- |
| 感知层 | 站点注册、取帧（模拟器 / 上传 / RTSP / 本地视频 / Android 送帧） | `StationSimulator`（默认每 2s 一轮）/ `StreamManager`（按站点拉流） | `app/simulation/sim.py`、`app/perception/rtsp.py`、`app/api/api.py` |
| 边缘层 | 本地 YOLOv8 推理、低时延、断网缓存与补传 | `HybridDetector`（`OnnxDetector` 真模型 + `SimulatedDetector` 数字孪生）+ `EdgeNode`（帧率/时延/backlog） | `app/perception/edge_onnx.py`、`app/perception/edge.py` |
| 智能层 | 规则引擎去抖 + 事件状态机；VLM 二次研判、聚合、误报抑制、等级评定、工单文案 | `EventRuleEngine` + `Reviewer`（`MockVlmReviewer` / `LlmReviewer` / `AgentReviewer`） | `app/reasoning/rules.py`、`app/reasoning/review.py`、`app/reasoning/agent.py`、`app/core/taxonomy.py` |
| 应用层 | 分级推送（站内 + Apprise 外部通道）、接单、拍照回传、复检自动核销、超时升级 | `DispatchService`（`InAppChannel`/`AppriseChannel`）+ `ReDetectVerifier` | `app/analytics/ops.py`、`app/pipeline.py` |
| 调度层 | 满溢时序预测 + 清运顺序与路线优化 | `EmaForecaster`（EMA + 最小二乘）+ `OrtoolsRoutePlanner`（CVRPTW） | `app/analytics/forecast.py` |
| 编排 | 一帧从检测到工单闭环的流水线、总览与指标 | `Pipeline` / `AppContext` | `app/pipeline.py`、`app/context.py`、`app/main.py` |

边缘检测、研判、推送、核销、预测与路线规划的接口契约定义在 `app/core/contracts.py`（`Detector`、`Reviewer`、`PushChannel`、`DispositionVerifier`、`Forecaster`、`RoutePlanner`、`FrameSource`）。

### 1.1 目录

后端按职责分为七个功能包，启动入口仍是 `app.main:app`。查一条请求时，从 `app/api/api.py` 进入 `app/pipeline.py`，再按目录树定位具体实现。[分包提交 `f40d71e`](https://github.com/Sweet-tomato/HuiTongDemo/commit/f40d71e0d29a211503b62ac4dae84d02941e12a3)

```text
HuiTongDemo/
├─ app/
│  ├─ main.py                      # FastAPI 入口、控制台与静态资源
│  ├─ context.py                   # 装配存储、流水线、模拟器、拉流器和调度器
│  ├─ pipeline.py                  # 送帧 → 检测 → 工单 → 复检核销
│  ├─ core/
│  │  ├─ config.py                 # Settings 与环境变量
│  │  ├─ contracts.py              # 五层接口契约与数据结构
│  │  ├─ taxonomy.py               # 事件、等级与角色路由
│  │  └─ utils.py                  # 时间、ID、距离等公共函数
│  ├─ storage/db.py                # SQLite 业务表、迁移与种子站点
│  ├─ perception/
│  │  ├─ rtsp.py                   # RTSP / 本地视频取帧
│  │  ├─ edge.py                   # 数字孪生、边缘节点与断网缓存
│  │  ├─ edge_onnx.py              # 检测模式选择与本地模型集成
│  │  ├─ yolo_backend.py           # ONNX 推理与 YOLO 候选框解码
│  │  ├─ nms.py                    # 硬 NMS、Soft-NMS 与 DIoU-NMS
│  │  ├─ edge_http.py              # 调用 Ecoscout 的检测接口
│  │  ├─ bin_color.py              # 桶体裁剪与颜色分类
│  │  ├─ tracker.py                # IoU 跟踪
│  │  └─ fill_estimate.py          # 根据检测框估算满溢度
│  ├─ reasoning/
│  │  ├─ rules.py                  # 连续帧去抖与事件状态机
│  │  ├─ cooldown.py               # 分级冷却策略
│  │  ├─ review.py                 # 规则研判与 LLM 研判
│  │  ├─ agent.py                  # 研判智能体与 VLM 核验
│  │  └─ agent_provider.py         # 本地规则与 OpenAI 兼容服务适配
│  ├─ analytics/
│  │  ├─ ops.py                    # 分级推送与处置照片复检
│  │  ├─ forecast.py               # 满溢预测与路线规划
│  │  └─ digest.py                 # 运营日报
│  ├─ api/
│  │  ├─ api.py                    # HTTP 路由
│  │  ├─ schemas.py                # 请求与响应模型
│  │  └─ auth.py                   # JWT 认证与 Casbin 授权
│  ├─ simulation/sim.py            # 站点模拟器与六个演示剧本
│  ├─ security/                    # Casbin 的 model.conf 与 policy.csv
│  ├─ static/echarts.min.js        # 本地 ECharts
│  └─ templates/console.html       # 单页控制台，7 个 Tab，2.5s 轮询
├─ mobile/
│  ├─ android/app/src/main/
│  │  ├─ assets/garbage_v5_int8.onnx    # 随 Android 工程分发的端侧权重
│  │  └─ java/com/example/garbage/mobile/
│  │     ├─ MainActivity.java      # 监控节点入口
│  │     ├─ CameraCapture.java     # Camera2 取帧
│  │     ├─ FrameLoop.java         # 定时送出最新画面
│  │     ├─ HuitongClient.java     # 后端 HTTP 客户端
│  │     ├─ YoloDetector.java      # 端侧 ONNX 检测
│  │     └─ BoxCluster.java        # 检测框聚类
│  ├─ tests/verify_core.py         # 端侧算法的 Python 对照脚本
│  └─ server_edge_detections.patch # 服务端接收端侧框的补丁草案
├─ samples/                        # 自备样张，仓库仅含占位文件
├─ tests/                          # pytest：工单、RTSP、视觉估算、权限与运营接口
├─ tools/
│  ├─ check_requirements.py        # 检查依赖覆盖
│  ├─ check_business_doc.py        # 校验正式业务接口文档
│  ├─ export_business_openapi.py   # 导出正式业务规范
│  ├─ export_onnx.py               # 导出检测模型
│  └─ fix_cn_punct.py              # 中文标点整理工具
├─ docs/                           # 正式业务接口、架构说明、设计决策（见文档地图）
├─ .github/workflows/ci.yml        # 静态检查、单元测试与文档校验
├─ .env.example                    # 环境变量示例
├─ Dockerfile                      # Python 3.11 镜像
├─ requirements.txt
├─ start.ps1
└─ start.bat
```

首次启动会生成 `data/`，用于 SQLite 和直传照片；本地推理所需的服务端权重另放在 `model/`（§2.3）。

---

## 2. 快速开始

### 2.1 环境

- Windows / macOS / Linux，Python **3.10+**（CI 和 Docker 使用 3.11）
- 纯 CPU 即可；ONNX 推理用 `onnxruntime` 的 `CPUExecutionProvider`

### 2.2 安装与启动

```powershell
cd HuiTongDemo
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```

打开：

- 新版 Web 管理端 <http://127.0.0.1:8020/static/webadmin.html>：选择「连接接口」并登录即可查看当前服务的数据。
- 旧版演示控制台 <http://127.0.0.1:8020/console>（与 `/` 同内容，提供一键剧本）
- 手机实时识别 <http://127.0.0.1:8020/live>（手机接入需 `.\start.ps1 -Lan -Tls`，见 §4.11）
- 接口文档 <http://127.0.0.1:8020/docs>（在线调试含演示接口；原始规范见 `/openapi.json`）

首次启动会创建 SQLite 库并播种 8 个站点。在旧版演示控制台的「总览」点「一键：满溢闭环」，可打开工单接单，再点「模拟拍照」查看核销结果。

Windows 一键：双击 `start.bat`；需要由脚本安装依赖时，在 PowerShell 执行 `.\start.ps1 -Install`。

### 2.3 依赖与真实模型

`requirements.txt` 分五组：

- **Web**：`fastapi` / `uvicorn[standard]` / `python-multipart` / `pydantic` / `httpx`
- **认证**：`fastapi-users[sqlalchemy]` / `casbin` / `sqlalchemy` / `aiosqlite`
- **边缘检测**：`onnxruntime` / `opencv-python-headless` / `numpy`
- **业务**：`torch`+`torchvision`（桶体颜色，可关）/ `ortools` / `apscheduler` / `apprise` / `openai`
- **测试**：`pytest` / `Pillow`，测试夹具会生成有效 PNG 作为处置照片

真实 ONNX 推理只需把权重放进 `model/`（已 gitignore，属本机资产）：

```text
HuiTongDemo/
├─ model/
│  ├─ Garbage/best.onnx       # 垃圾检测 (Garbage/GarbageBin/Overflow; best_int8 为量化备选)
│  ├─ fire_smoke_p2.onnx      # 烟火检测 (tools/export_onnx.py 从 .pt 导出)
│  └─ bin_color_resnet18.pt   # 桶体颜色分类 (torch, 可关)
└─ samples/                   # 自备样张（jpg/jpeg/png），放入后可在控制台选择
```

解码与桶色推理均为本仓库自包含实现（`app/perception/yolo_backend.py` / `app/perception/bin_color.py`），不再要求 Ecoscout 同级目录。权重缺失时不会阻断启动，`GET /api/v1/detector` 的 `errors` 会说明原因，若无本地模型可用，主链路走数字孪生。Docker 运行时挂载：`-v ./model:/app/model:ro`。

### 2.4 验证

```powershell
# 健康检查
curl http://127.0.0.1:8020/api/v1/health

# 正式业务文档校验（对照运行中的 OpenAPI，也支持离线生成）
python tools/check_business_doc.py

# 端到端测试（独立临时库、关闭模拟线程、SIM_INFER_MS=0）
python -m pytest tests -q
```

### 2.5 常用开关

| 目的 | 做法 |
| --- | --- |
| 关闭后台模拟器，只手动送帧 | `$env:SIM_ENABLED="0"` 后重启 |
| 只走数字孪生 | `$env:DETECTOR_MODE="twin"` 后重启 |
| 恢复文档口径的 30 分钟升级 | `$env:ESCALATION_SECONDS="1800"` |
| 清空演示数据 | 控制台「重置演示数据」或 `POST /api/v1/demo/reset` |

配置表见 §7。

### 2.6 Docker 启动

```sh
docker build --build-arg INSTALL_TORCH=0 -t huitong-demo .
docker run --rm -p 127.0.0.1:8020:8020 -v huitong-data:/data huitong-demo
```

精简镜像适合模拟演示。若要跑桶色分类，构建时使用默认 `INSTALL_TORCH=1`，启动时另挂载服务端权重到 `/app/model:ro`。业务库、认证库及直传照片保存在 `/data` 卷。

---

## 3. 开源件使用表

> 设计原则：**能直接用开源件的地方不手写**，且每个开源件都落在一个 Protocol 边界后面——不可用时自动降级，链路不断。

| 组件 | 用途 | 替代了什么手写实现 | 代码位置 |
| --- | --- | --- | --- |
| **FastAPI** + uvicorn + Pydantic v2 + python-multipart | REST 路由、请求校验、OpenAPI、静态资源与控制台托管 | 手写 `http.server` 路由表、手写参数解析与校验、手写 Swagger | `app/main.py`、`app/api/api.py`、`app/api/schemas.py`、`requirements.txt` |
| **SQLite**（stdlib `sqlite3`，WAL 模式） | 站点 / 帧 / 工单 / 时间线 / 推送 / 满溢时序 / 计划 / 审计共 8 张业务表 | 自研文件存储或进程内字典（重启即丢） | `app/storage/db.py` |
| **onnxruntime**（CPU）+ **opencv-python-headless** | YOLOv8 ONNX 推理；base64 图像解码（`cv2.imdecode`） | 手写推理后端、手写解码 | `app/perception/edge_onnx.py: OnnxDetector.detect/_decode` |
| **本仓库 YOLOv8 解码**（`app/perception/yolo_backend.py: YoloOnnxBackend`） | letterbox 预处理、YOLOv8 输出解码、按类 NMS | 原本要复用外部工程的推理代码 | `OnnxDetector` 先把各模型候选框映射到业务类，再按类做一次 NMS；保留不同位置的同类目标，最多给 6 个桶体分类颜色 |
| **桶体颜色分类**（`bin_color_resnet18.pt` + `app/perception/bin_color.py` 自包含推理） | 桶体裁剪后跑 ResNet18，补 `bin_color` / `bin_type`（蓝可回收 / 绿厨余 / 红有害 / 灰其他），作为混投研判证据 | 手写颜色阈值判定（受光照影响大） | `app/perception/bin_color.py: BinColorService/_ResNet18Classifier`、`app/perception/edge_onnx.py` 桶体分支、`app/reasoning/review.py` 证据链 |
| **Ecoscout HTTP 服务**（`POST /api/detect/base64`） | 检测下沉到独立进程：进程/版本解耦、多机部署，超时或不可用自动降级数字孪生 | 进程内 import 的强耦合（模型升级要重启 demo） | `app/perception/edge_http.py: EcoscoutHttpDetector`、`app/perception/edge_onnx.py: HybridDetector(mode="http")` |
| **Google OR-Tools**（`ortools.constraint_solver`） | CVRPTW 清运路线：以预测满溢时间为最迟到达时间窗，最小化总里程 | 手写"最近邻贪心 + 排序"（旧实现） | `app/analytics/forecast.py: OrtoolsRoutePlanner.plan()` |
| **APScheduler**（`BackgroundScheduler`） | ① 站点模拟 tick（`SIM_TICK_SECONDS`）② 超时升级扫描（`max(3s, 3×tick)`） | 手写 `threading.Timer` 循环 / 自建调度器 | `app/simulation/sim.py: StationSimulator.start()`、`app/context.py` |
| **Apprise** | 企业微信 / 钉钉 / 邮件 / 短信 / Telegram 等上百种推送通道，多 URL 一次下发 | 为每家平台各写一套 webhook 适配 | `app/analytics/ops.py: AppriseChannel`（`settings.apprise_urls`） |
| **Apache ECharts 5.6.0**（本地 `app/static/echarts.min.js`，非 CDN） | 总览页「站点负荷趋势」折线图、指标页「事件分布」环形饼图 | 手写 canvas/SVG 图表 | `app/templates/console.html: refreshTrend()/renderTypeChart()`、`app/static/echarts.min.js` |
| **openai 官方 SDK** | VLM 研判走 OpenAI 兼容接口（DeepSeek / Qwen / vLLM 均可） | 手写 HTTP 请求 + JSON 解析 + 重试 | `app/reasoning/review.py: LlmReviewer` |
| **fastapi-users**（JWT 认证） | 用户表、argon2 密码哈希、`/auth/jwt/login` 登录与 Token 校验 | 手写登录接口、密码哈希、Token 签发/过期 | `app/api/auth.py`、`app/main.py` |
| **Casbin**（RBAC 策略） | 角色 × 社区 × 资源 × 动作的授权判定（`model.conf` + `policy.csv`） | 手写 if/else 权限判断 | `app/api/auth.py`、`app/security/` |
| **Pillow / httpx**（测试侧） | 生成有效处置照片、校验 HTTP 请求与响应 | — | `tests/conftest.py`、`tools/check_business_doc.py` |

### 3.1 降级矩阵（答辩现场最关心）

| 缺什么 | 系统行为 | 看哪里 |
| --- | --- | --- |
| 本地模式下没有可用 ONNX 权重 | `OnnxDetector.loaded=False`，`HybridDetector` 走数字孪生；部分模型可加载时继续使用已加载模型，`/detector` 列出 `models` 和 `errors` | `app/perception/edge_onnx.py` |
| 未配置 `APPRISE_URLS` 或缺少 Apprise 包 | 无 URL 时只发站内 `inapp`；已配置 URL 但外部通道调用失败时，台账记录失败回执，站内推送照常 | `app/analytics/ops.py: channels_for()` |
| 默认配置且未接入 LLM | 使用可复现的 `MockVlmReviewer`。`REVIEWER=auto` 优先使用真实智能体 provider，再按 `LLM_*` 配置选择 `LlmReviewer` 或规则兜底 | `app/pipeline.py: _build_reviewer()`、`app/reasoning/review.py` |
| 未装 OR-Tools | 有待清运站点时调用 `/dispatch/plan` 会返回 500；没有待清运站点时返回空计划 | `app/analytics/forecast.py` |
| 控制台图表库缺失 | 图表区留白，主流程不受影响（`refreshTrend` 内 try/catch） | `app/templates/console.html` |
| 未装 torch / 缺颜色权重 | `BinColorService.loaded=False`，桶体仍输出检测框但没有 `bin_type`；`/detector.bin_color.errors` 说明原因 | `app/perception/bin_color.py` |
| HTTP 模式下 Ecoscout 未启动/超时 | 该帧 `engine=twin(http-degraded)`，`/detector.http` 里累计 `errors` 与 `last_error`；主链路继续 | `app/perception/edge_http.py`、`app/perception/edge_onnx.py: HybridDetector.detect` |
| gRPC 服务未启动/拒连/超时（配了 `RPC_*_URL`） | 三个 client 自动回退到对应进程内实现（研判/核销/边缘推理/路线规划），`describe()` 里记 `failures` 与 `last_error`；主链路继续 | `app/rpc/clients.py`、`/reviewer`、`/overview.solver` |

### 3.2 与 Ecoscout 的两种检测模式

```powershell
# 模式 1（默认）：本进程直接跑 ONNX，权重在 ./model，解码与颜色分类自包含
$env:DETECTOR_MODE="local"

# 模式 2：检测下沉到独立 Ecoscout 服务（先把它跑起来）
# 先在另一个终端启动已部署的 Ecoscout 服务，在本项目终端设置：
$env:DETECTOR_MODE="http"
$env:ECOSCOUT_API="http://127.0.0.1:8010"
$env:ECOSCOUT_API_TIMEOUT="2.5"
```

| | `local` | `http` |
| --- | --- | --- |
| 依赖 | 只读 `./model` 下的权重 | Ecoscout 服务在线（8010） |
| 延迟 | 进程内 ONNX 推理，受输入尺寸、模型和 CPU 影响 | HTTP 往返 + 对端推理，超过 `ECOSCOUT_API_TIMEOUT` 时降级 |
| 解耦 | 模型升级需重启 demo | Ecoscout 可独立升级/重启，demo 无感 |
| 副作用 | 无 | 默认 `ECOSCOUT_PERSIST=0`：调 Ecoscout 时带 `persist=false&with_image=false`，**只推理不落库**；不会产生第二份台账 |
| 失败行为 | 缺权重 → 数字孪生 | 超时/拒连 → 该帧 `twin(http-degraded)`，`/detector.http.errors` 计数 |

> **台账唯一权威**：demo 的 `cases` 是事件生命周期（状态机/聚合/升级/核销），Ecoscout 的 `alert_records` 只是逐帧流水。因此 http 模式默认让 Ecoscout「只推理不落库」；只有把 `ECOSCOUT_PERSIST=1` 显式打开才会双写（启动时会打 warning）。Ecoscout 侧对应参数：`POST /api/detect/{image,base64}?persist=false&with_image=false`（默认 `true`，保持它自己的页面行为不变）。

两种模式都可提供桶体颜色（`local` 需要本机 ResNet18 权重，`http` 取决于 Ecoscout 返回的 `bin_color/bin_type_name`），供研判与工单引用。


### 3.3 狭义 RPC（gRPC，可选）

智能层研判、边缘节点、调度规划三处实现了 **gRPC 服务 + 客户端**，调用方以本地函数调用的方式完成跨进程调用（有 IDL、生成 Stub、强类型服务方法），不是普通 HTTP REST：

| 服务 | RPC 方法（proto 契约 `app/rpc/proto/huitong.proto`） | 替代的本地调用 | 默认端口 |
| --- | --- | --- | --- |
| `JudgmentService` | `Review` / `VerifyDisposal` / `Health` | `AgentReviewer.review()` / `AgentVlmVerifier.verify()` | 50201 |
| `EdgeNodeService` | `Infer` / `Flush` / `SetOnline` / `Status` / `Reset` / `Health` | `EdgeNode.infer()` 等五个方法 | 50202 |
| `PlannerService` | `Plan` / `Health` | `OrtoolsRoutePlanner.plan()` | 50203 |

**运行方式**（三个服务可在不同机器；`all` 为共用一进程一端口）：

```powershell
# 终端 1：起服务（默认 :50200，同时注册三个 service）
python -m app.rpc.servers all
# 或拆分部署：python -m app.rpc.servers judgment / edge / planner

# 终端 2：把主 demo 指向服务
$env:RPC_JUDGMENT_URL="127.0.0.1:50200"
$env:RPC_EDGE_URL="127.0.0.1:50200"
$env:RPC_PLANNER_URL="127.0.0.1:50200"
python -m uvicorn app.main:app --port 8020
```

**双模式与降级**：地址为空 → 客户端直接透传原有进程内实现（零开销，默认答辩路径）；地址已配但服务拒连/超时 → 客户端记 `failures`/`last_error` 并自动用本地实现完成本次调用，主链路不中断。控制台 `/overview` 的 `reviewer` / `solver` 与 `/reviewer` 自述会显示 `rpc-*` 前缀，可据此确认当前走的是远程服务还是本地。

**DT0 传递**：各层 DTO 仍是 `app/core/contracts.py` 的 dataclass，`app/rpc/codec.py` 用 `asdict()` + 类型注解复原，在 JSON 信封里保住 `datetime`、`tuple` 与嵌套 dataclass；Proto 侧统一用 `JsonRequest/JsonResponse` 信封，加字段时无需改 proto。Stub 由 `python tools/gen_proto.py` 生成（已提交到 `app/rpc/generated/`）。

**验收**：`python tools/verify_rpc_e2e.py`（需先起服务）会验证三处均通过 gRPC 往返成功；`python -m pytest tests -q` 中的 `tests/test_rpc.py` 覆盖序列化往返、真实 RPC 与降级。

### 3.4 智能层实现（全部自包含）

早期版本按文件路径动态导入 Ecoscout 源码，现已全部收编为本仓库实现，不再要求 Ecoscout 目录：

| 能力 | 实现 | 接到哪里 | 开关 |
| --- | --- | --- | --- |
| **研判智能体**：`provider.review()`（规则兜底 + OpenAI 结构化输出） | `app/reasoning/agent_provider.py: get_judgment_provider()`（stub 规则 / openai 真 LLM） | `app/reasoning/agent.py: AgentReviewer`（实现本项目 `Reviewer`） | `REVIEWER=auto\|agent\|mock`、`AGENT_PROVIDER=stub\|openai\|local` |
| **VLM 图文核销**：`provider.verify_disposal()`（VLM 看图判处置） | 同上（`llm_vlm_model` 看图模型） | `AgentVlmVerifier` + `ChainedVerifier`（复检检测 + VLM 双通过才核销） | `VLM_VERIFY=1` |
| **分级冷却表**：垃圾 15min / 烟火 90s | `app/reasoning/cooldown.py` 内置 `_GRADED_TABLE` | `CooldownPolicy`（规则引擎按事件类型取冷却） | `COOLDOWN_MODE=graded\|builtin`、`COOLDOWN_SCALE` |
| **IoU 跟踪**：`TrackEngine` 分配 `track_id` | `app/perception/tracker.py` 内置贪心 IoU 匹配（同类降序匹配 + 寿命过期） | `IoUTracker`（挂在 `EdgeNode`，检测结果带 `track_id`） | `TRACKER_ENABLED` |
| **检测后处理规则**：火焰优先、溢出/落地垃圾关联最近桶体 | `app/pipeline.py` 的帧内后处理 | `Pipeline._enrich_detections`（同帧有火时抑制垃圾类；事件挂 `related_bin_type`） | 内置 |
| **统计口径**：24 小时分布 + 按类统计 | `app/storage/db.py` 的业务统计 | `Store.report_summary()` / `GET /reports/summary` | 内置 |

`GET /reviewer` 会同时返回 `reviewer` / `verifier` / `tracker` / `cooldown` 四段自述，答辩时可据此说明"现在到底用的是真模型还是规则兜底"。

Ecoscout 现在只剩一种联动：`DETECTOR_MODE=http` 时调用一个**正在运行的** Ecoscout 服务做检测（`POST /api/detect/base64`），属于服务间集成而非源码依赖。

---

## 4. 接口清单（`/api/v1`）

以下路径均省略 `/api/v1` 前缀。🆕 标出扩展功能；`{id}` 代表所在资源的站点、工单或用户 ID。

### 4.1 感知层 / 边缘层

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/stations` | 站点列表（在线状态、负荷率、ETA、未闭环数） |
| POST | `/stations` | 新增站点（名称/地址/经纬度/摄像头/边缘设备/三类责任人/初始负荷） |
| 🆕 GET | `/stations/{id}` | 站点详情（同列表项结构；越站 404） |
| 🆕 PATCH | `/stations/{id}` | 编辑站点（名称/坐标/设备/责任人/rtsp_url/disabled，未传字段不改动） |
| 🆕 DELETE | `/stations/{id}` | 停用站点（软删除 `disabled=1`，历史保留，PATCH `{"disabled":false}` 恢复） |
| 🆕 POST | `/stations/{id}/fill` | 人工满溢校准 `{fill_ratio, note?}`：写站点值 + `source='manual'` 采样进预测 |
| 🆕 GET | `/detector` | 检测引擎自述：`engine`（`hybrid(local+twin)`）、`loaded`、`onnx_loaded`、各模型（按 `MODEL_FILES` 集成，默认垃圾+烟火 2 个）的类别与映射、`errors`、本地阈值 `conf_threshold`/`iou_threshold` 与策略 `nms_mode`/`nms_sigma`、`twin` |
| 🆕 GET | `/samples` | 示例画面列表 `{samples:[{name,size}]}`（扫描 `samples/` 下的 jpg / jpeg / png） |
| 🆕 GET | `/samples/{name}` | 直接返回示例画面文件（`FileResponse`） |
| 🆕 POST | `/stations/{id}/samples/{name}` | **用自备样张走当前检测器**（看响应中的 `engine`），返回完整落库结果 + `sample` |
| POST | `/stations/{id}/frames` | 上传一帧（multipart：`file`、`forced_events`（逗号分隔）、`fill_ratio`、`phase`） |
| POST | `/detections` | JSON 送帧：`{station_id, image_base64?, fill_ratio?, phase?, forced_events?, forced_confidence?}` |
| GET | `/edge/status` | 各站点边缘节点：`fps`（按均值推理耗时折算）、`sample_fps`、`infer_ms_avg`、`backlog`、`last_frame_at` |
| POST | `/stations/{id}/edge/{offline\|online\|flush}` | 断网 / 恢复 / 补传本地缓存 |
| GET | `/frames` | 最近逐帧检测结果（`limit` 1–100，默认 20） |

> 在线站点的送帧类接口（`/stations/{id}/frames`、`/detections`、`/stations/{id}/samples/{name}`）的响应统一含：
> `cached`、`infer_ms`、`engine`（`onnx` / `http` / `twin` / `twin(http-degraded)`）、`bins[]`（桶体颜色与类型）、
> `detections[]`（事件类 + 桶体，桶体带 `bin_color` / `bin_type` / `bin_type_name`）、`decisions[]`、`cases[]`。
> 请求参数见运行中服务的 `/docs`；业务字段与调用示例见 [`docs/接口说明-正式版.md`](docs/接口说明-正式版.md)。

### 4.2 智能层

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/events` | 规则引擎状态机快照（`active`）+ 最近 15 帧 |
| GET | `/meta` | 分类学、等级、角色、SLA 目标、demo 参数、时间压缩说明 |
| 🆕 GET | `/reviewer` | 研判 / 核销 / 跟踪 / 冷却策略自述（当前用的是真 LLM 还是规则兜底） |

### 4.3 应用层

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/cases` | 工单列表；过滤 `status`（含 `open`）/`station_id`/`event_type`/`role`/`limit`(1–200, 默认 50) |
| GET | `/cases/ledger` | Web 台账：服务端搜索、游标翻页（默认 40 条）、各状态总数；可按 `case_id` 刷新单条 |
| GET | `/cases/export` | 按台账当前搜索与筛选条件导出 CSV（UTF-8 BOM + 公式注入防护，`limit` 上限 10000） |
| GET | `/cases/{id}` | 工单详情：`verdict`、`verify`、`workorder_body`、`timeline`、`pushes` |
| POST | `/cases/{id}/ack` | 接单（body 可省：`{operator?}`） |
| 🆕 POST | `/cases/{id}/photos` | 处置照片直传（multipart `file` + `?kind=before\|after`），返回 URL；配合 handle 的 `photo_url` 使用，base64 不进库 |
| POST | `/cases/{id}/handle` | **拍照回传 + 自动核销**：`{photo_base64 或 photo_url, note?, operator?, simulate_unresolved?}` |
| POST | `/cases/{id}/escalate` | 人工升级（等级 +1 并重新推送，body 可省：`{reason?}`） |
| GET | `/tasks?role=cleaner` | 角色待办（小程序视角：`cleaner` / `property` / `grid`，`admin` 亦合法） |
| GET | `/pushes` | 推送台账（通道、角色、接收人、状态、端到端时延）；可按 `case_id` 过滤 |
| 🆕 POST | `/push/ack` | 外部通道回执：`{push_id, status: delivered\|failed\|read, detail?}` 回写送达状态（admin/服务账号） |
| 🆕 GET | `/audit/logs` | 操作审计：站点写操作/工单流转/账号管理，`?limit=` 1–500（admin/property） |
| 🆕 GET | `/reports/summary` | 台账报表：24 小时分布、按事件类型统计、状态/等级分布、推送与核销汇总 |
| 🆕 GET | `/reports/digest` | 当日运营总结：总结 + 主要问题 + 处置建议（无 LLM 时走规则化） |

### 4.4 调度层

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/dispatch/predictions` | 满溢时间窗预测：`threshold`、`method`、各站点 `current_fill`/`slope_per_hour`/`eta_minutes`/`confidence` |
| POST | `/dispatch/plan` | OR-Tools CVRPTW 生成清运顺序；返回 `solver`、`stops`、总里程、预计耗时、基线、节省分钟 |
| GET | `/dispatch/plans` | 历史计划（`limit` 1–20，默认 5） |
| 🆕 GET | `/dispatch/series` | 各站点最近 N 个负荷采样（`limit` 5–200，默认 40），供 ECharts 画趋势 |

### 4.5 总览 / 演示

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/overview` | 控制台首屏聚合：站点 + 统计 + 工单 + 事件流 + 推送 + 帧 + 检测器/研判器/求解器自述 + 分类学 |
| GET | `/overview/dashboard` | Web 管理端总览：可见站点的未闭环总数、今日小时分布、激活事件及最近工单和推送 |
| GET | `/metrics` | 指标实测值（edge / intel / ops / latency / sensing）+ 申报目标 `sla_targets` |
| GET | `/health` | 健康检查：状态、版本、站点数、模拟器开关、研判器名 |
| POST | `/demo/scenario/{name}` | 一键剧本：`closed_loop` `fire_alert` `false_positive` `mixed_waste` `unresolved` `dispatch` |
| POST | `/demo/tick?ticks=n` | 手动推进模拟器（1–20 帧/站点），答辩逐帧演示 |
| POST | `/demo/reset` | 重置演示数据（清库 + 重置状态机，重新播种 8 站点） |

### 4.6 错误约定

| 状态码 | 场景 | 响应体 |
| --- | --- | --- |
| 400 | 未知角色 / 未带处置照片 / `edge/{action}` 非法 | `{"detail": "..."}` |
| 404 | 站点、工单、示例画面、剧本名不存在 | `{"detail": "..."}` |
| 409 | 工单已结束仍接单/处置 | `{"detail": "..."}` |
| 413 | 回传照片 base64 长度 > 8,000,000 | `{"detail": "照片过大，请压缩后重传"}` |
| 500 | 未捕获异常（如 OR-Tools 无解） | `{"error": "internal_error", "detail": "服务器内部错误..."}` |

业务调用示例见 [`docs/接口说明-正式版.md`](docs/接口说明-正式版.md)，含演示参数的请求模型见 `/docs`。

---

### 4.7 认证与授权 🆕

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/auth/jwt/login` | 表单登录（`username`=邮箱、`password`），返回 `access_token` |
| POST | `/auth/jwt/logout` | 登出（无状态 JWT，服务端仅记录） |
| 🆕 POST | `/auth/refresh` | 刷新 JWT：有效 token 换新（过期则 401 重新登录） |
| GET | `/auth/me` | 当前登录者：角色、社区、可见站点范围 |
| GET | `/auth/config` | 前端探测是否需要登录 + 演示账号列表 |
| 🆕 GET | `/users` | 账号列表（admin，仅本社区，含角色/绑定站点） |
| 🆕 POST | `/users` | 新建账号：email/password/role/station_ids（admin，community 强制=本社区） |
| 🆕 PATCH | `/users/{id}` | 更新账号：角色/绑定站点/停用/重置密码（admin，仅本社区） |

**开发态**：默认 `AUTH_ENABLED=0`，请求以开发管理员身份处理。§2 的启动示例仅监听电脑回环地址。

**隔离规则**（`AUTH_ENABLED=1` 生效）：访问受保护接口时未登录 401、越权 403；数据范围由 `user_stations` 强制收窄，跨站点/跨社区一律 404 或空列表。

> 受保护接口按权限与数据范围检查：送帧/检测与 `/frames`、`/events`、`/edge/status` 按站点范围收窄（越站 404、跨社区空列表）；`/overview`、`/metrics`、`/reports/*`、`/dispatch/*` 仅 admin/property；`/demo/*` 仅 admin。详见 [`接口说明-正式版.md`](docs/接口说明-正式版.md) §3.0。

演示账号：开启认证后，`GET /auth/config` 可查看演示邮箱与角色。种子账号在 `app/api/auth.py` 的 `SEED_USERS` 中定义；`JWT_SECRET` 应设置为部署环境独立生成的密钥。

### 4.8 实时拉流 🆕

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/streams` | 各站点拉流状态（state/frames/reader_fps/reconnects/last_error） |
| POST | `/stations/{id}/stream/{start\|stop}` | 启停拉流，可带 `?url=`（RTSP 或本地视频文件） |

```powershell
$env:FRAME_SOURCE="rtsp"
$env:RTSP_URLS="ST-A=rtsp://192.168.1.20:554/stream1"
python -m uvicorn app.main:app --port 8020
```

### 4.9 视觉反推满溢度 🆕

`FILL_SOURCE=vision` 时，站点负荷率不再由模拟器推进，而是由检测框几何反推：

| 证据 | 估计 | 置信度 |
| --- | --- | --- |
| overflow 框与桶框重叠 | 0.90 + 0.09×min(交叠面积 / 桶框面积 / 0.30, 1)，上限 0.99 | min(0.55 + 0.4×conf, 0.95) |
| 落地垃圾落在桶框附近（外扩 15%） | 0.80 | min(0.35 + 0.3×conf, 0.60) |
| 只有 overflow、没框到桶 | 0.92 | min(0.45 + 0.35×conf, 0.80) |
| 画面干净（只框到桶） | **不判断**，保留原值 | — |

只做“有证据才更新”，不用干净画面把负荷率压到 0——桶内不可见。融合模式 `fusion` 下低于 `FILL_MIN_CONFIDENCE` 只上报不覆盖。
送帧响应新增 `fill_estimate{value,confidence,method,evidence}` 与 `station_fill_ratio`。

### 4.10 Android 监控节点

| 环节 | 当前实现 | 接入要点 |
| --- | --- | --- |
| 启动 | Android Studio 打开 [Android 工程](mobile/android/)，JDK 17、compileSdk 34，设备 API 27+ | USB 调试连接手机，在电脑执行 `adb reverse tcp:8020 tcp:8020`；后端沿用 §2.2 的回环监听 |
| 送帧 | `MainActivity` → Camera2 → `FrameLoop` → `POST /detections` | 构建前在 [MainActivity](mobile/android/app/src/main/java/com/example/garbage/mobile/MainActivity.java) 将 `BASE_URL` 设为 `http://127.0.0.1:8020/api/v1`，`STATION_ID` 选已注册站点；取最新 JPEG，默认每轮发送后间隔 2 秒 |
| 工单联调 | `HuitongClient` 封装登录、待办、接单与回传 | 主界面当前是监控节点；入口默认直接启动送帧；开启认证时需先在同一客户端调用 `login` 取得令牌 |
| 端侧检测 | 工程内有 INT8 ONNX 权重、`YoloDetector` 与 `BoxCluster` | 当前送帧上传图片，由服务端检测立案；[端侧框接入补丁](mobile/server_edge_detections.patch) 尚未应用 |

### 4.11 手机端实时识别（Web 摄像头）

不装 App，手机浏览器直接开摄像头，画面上的检测框逐帧叠加。页面由服务本体托管，无需额外前端工程。

| 环节 | 实现 | 说明 |
| --- | --- | --- |
| 页面 | `GET /live` → [`app/templates/live.html`](app/templates/live.html) | 单文件 HTML，无构建链；`<video>` 取景 + `<canvas>` 叠框 |
| 取帧 | `getUserMedia` → `canvas.toBlob('image/jpeg', 0.72)` | 长边压到 **640**（与 YOLOv8 输入对齐，再大不增精度只增上行耗时） |
| 推理 | `POST /api/v1/live/detect?station_id=&conf=` | body 为 JPEG 原始字节；**只推理不落库**，不建单、不过规则引擎 |
| 叠框 | 归一化 `bbox` 按 `object-fit: contain` 内容区映射 | 横竖屏切换只重算映射，不重新请求；用帧序号丢弃过期响应 |
| 上报 | `POST /api/v1/stations/{id}/frames` | 「上报本帧」把当前画面送入业务闭环，才可能开单/推送 |
| 节流 | 单请求在飞 + 串行 `setTimeout` | 推理慢时自动降频，不做无界排队；`document.hidden` 时降到 0.6s |

**为什么单开 `/live/detect` 而不复用 `/detections`**：预览按 3~5 fps 连发，`/detections` 会逐帧进规则引擎并写 `frames` 台账，几秒内就能制造大量工单与 VLM 研判。两条通道的边界是「看」与「办」。

**启动（手机同局域网）**：

```powershell
.\start.ps1 -Lan -Tls          # 监听 0.0.0.0，HTTPS 8443；证书缺失时自动生成
```

```bash
python tools/gen_dev_cert.py   # 也可单独生成：certs/ca.pem + certs/server.pem（已 gitignore）
```

手机访问 `https://<电脑IP>:8443/live`。

**HTTPS 是硬前提**：`getUserMedia` 只在安全上下文可用（`localhost` 或受信任的 HTTPS）。局域网 `http://192.168.x.x` 属不安全来源，浏览器会直接禁用摄像头。

1. 把 `certs/ca.pem` 传到手机安装（iOS：描述文件；Android：用户证书）。
2. iOS 还需到 **设置 → 通用 → 关于本机 → 证书信任设置** 打开完全信任——iOS 的信任列表只认根证书，直接装自签叶证书不会生效，因此脚本生成的是「本地 CA + 服务端证书」两级链（与 mkcert 同一思路）。
3. 首次访问点「高级 → 继续访问」。

**降级矩阵**：

| 场景 | 实时模式 | 拍照识别 |
| --- | --- | --- |
| HTTPS（证书已信任） | ✅ | ✅ |
| HTTP 局域网 / 证书未信任 | ❌ 浏览器禁用 `getUserMedia` | ✅ `capture="environment"` 调系统相机，拍完上传同样出框 |
| 桌面浏览器 | ✅（`localhost` 即安全上下文） | ✅ |

页面会在非安全上下文自动提示，并把「拍照识别」作为兜底入口，答辩现场不必依赖证书配置成功。

---

## 5. 主链路时序：一帧从感知到核销

```text
感知层            边缘层                 智能层                应用层                   调度层
摄像头/模拟器/上传画面
  │ FramePacket
  ├──────────────▶ EdgeNode.infer
  │                  │ HybridDetector.detect
  │                  │   ├─ OnnxDetector（ONNX 真模型，按 MODEL_FILES 集成，默认 2 个）
  │                  │   ├─ EcoscoutHttpDetector（HTTP 模式）
  │                  │   └─ SimulatedDetector（数字孪生兜底）
  │                  ▼ EdgeResult(detections, infer_ms)
  │                           │ EventRuleEngine.feed
  │                           ▼ RuleDecision(open/sustain/close)
  │                           │ Pipeline._open_case → Reviewer.review
  │                           ▼ ReviewVerdict(confirm/suppress/merge, level)
  │                           │ DispatchService.dispatch
  │                           ▼ 推送台账 + 工单 pushed
  │                                                   │ 接单 ack
  │                                                   │ 拍照回传 handle
  │                                                   ▼ ReDetectVerifier.verify
  │                                                   ├─ 通过 → verified + 状态机 resolve
  │                                                   └─ 不通过 → rejected + 重新推送
  │                                         满溢时序 → EmaForecaster → OrtoolsRoutePlanner → 清运计划
```

| # | 步骤 | 触发 / 接口 | 落到哪个模块 | 产物 |
| --- | --- | --- | --- | --- |
| 1 | 取帧 | 模拟 tick（默认 2s）、RTSP 抽帧；或 `POST /stations/{id}/frames`、`POST /detections`、🆕 `POST /stations/{id}/samples/{name}` | `StationSimulator.tick` / `StreamManager` / `api.ingest_frame` / `api.detect_json` → `FramePacket` | 一帧 + 站点上下文（负荷率、昼夜 phase、`source=camera/upload`） |
| 2 | 边缘推理 | `Pipeline.ingest_frame` → `EdgeNode.infer` → `HybridDetector.detect` | `app/perception/edge.py`、`app/perception/edge_onnx.py` | `EdgeResult`：`detections[]`、`infer_ms`、`model`、`cached` |
| 3 | 帧落库 | `Store.add_frame` | `app/storage/db.py` → `edge_frames` | 逐帧检测记录（控制台"实时事件流"） |
| 4 | 规则判定 | `EventRuleEngine.feed(ctx, detections)` | `app/reasoning/rules.py` | `RuleDecision`：`open` / `sustain` / `close`（含 hits、平均置信度、持续秒数） |
| 5 | 立案 / 聚合 | `Pipeline._open_case`：`open_case_for` + `recent_same_type` | `app/pipeline.py`、`app/storage/db.py` → `cases`、`case_timeline` | 新工单 `C-XXXXXXXX`；若该站点该事件**仍有未闭环工单**则只累加 `duplicate_count`（`recent_same_type` 用于研判提级） |
| 6 | 二次研判 | `Reviewer.review(ReviewRequest)` | `app/reasoning/review.py`、`app/reasoning/agent.py` | `ReviewVerdict`：`confirm`/`suppress`/`merge`、等级、误报风险、处置建议、工单标题与正文 |
| 7 | 分级推送 | `DispatchService.dispatch(case, verdict)` | `app/analytics/ops.py` + `app/core/taxonomy.py` → `pushes` | 工单 `status=pushed`、`escalation_due_at=now+ESCALATION_SECONDS`；每条推送记通道/接收人/端到端时延 |
| 8 | 接单 | `POST /cases/{id}/ack` | `Pipeline.ack_case` | `status=acked`，时间线 `ack` |
| 9 | 处置回传 | `POST /cases/{id}/handle`（照片必填） | `api.handle_case` → `Pipeline.handle_case` | 构造 `after_frame`（复检帧），时间线 `verify` |
| 10 | 复检核销 | `ReDetectVerifier.verify`（同一检测器复检照片） | `app/analytics/ops.py` | `passed`/`score`/`reason`、`remaining[]` |
| 11 | 闭环或回退 | 通过：`status=verified` + `engine.resolve`；不通过：`status=rejected` + 重置升级计时 + 重新推送 | `app/pipeline.py` | 控制台工单详情、指标页核销通过率 |
| 12 | 超时升级 | APScheduler 升级扫描（每 `max(3s, 3×tick)`）→ `sweep_escalations`；或 `POST /cases/{id}/escalate` | `app/pipeline.py` + `taxonomy.next_level` | `P2→P1→P0`、`status=escalated`、按新等级角色重推（最多升 2 次） |

**分支语义**

- **误报抑制**：研判 `decision=suppress` → 工单 `status=suppressed`，不写推送，计入 `suppression_rate`。
- **聚合不刷单**：该站点该事件**仍有未闭环工单**时，重复触发只把 `duplicate_count` 加 1 并写聚合时间线；`AGGREGATE_WINDOW_SECONDS=300s` 的"近期同类计数"（`recent_same_type`）只用于研判提级与理由提示，不是合并的闸门。
- **离线缓存**：`EdgeNode` 离线时帧进 `backlog`（`cached=true`，不上云、不立案）；`flush` 时按顺序回放，补出工单（用测试 `test_edge_offline_caches_then_flushes` 验证）。
- **站点负荷更新**：模拟 tick、人工校准、清运处置可写负荷。`vision` / `fusion` 模式下，符合条件的视觉估计也会写入站点与时序表；没有视觉证据时保留原值。

---

## 6. 领域规则

### 6.1 事件分类与分级路由（对应申报表）

| 事件 | key | 等级 | 处置角色 | 推送 SLA | 通道 |
| --- | --- | --- | --- | --- | --- |
| 火情 | `fire` | P0 紧急 | 物业 + 网格员 | ≤5s | `inapp`（配置 `APPRISE_URLS` 后 + `apprise`） |
| 烟雾 | `smoke` | P0 紧急 | 物业 + 网格员 | ≤5s | 同上 |
| 垃圾桶满溢 | `overflow` | P1 高 | 保洁员 | ≤3s | `inapp` |
| 落地垃圾 | `litter` | P2 中 | 保洁员 | ≤3s | `inapp` |
| 混投错投 | `mixed_waste` | P2 中 | 社区网格员 | ≤3s | `inapp` |
| 人员违规投放 | `dumping` | P2 中 | 社区网格员 | ≤3s | `inapp` |

- 路由规则：**事件自带角色优先**（`taxonomy.roles_for`），等级只做兜底；"双通道"指 `inapp` + `apprise`，且**只有配置了 `APPRISE_URLS` 且（等级 P0 或事件为 fire/smoke）**才加第二通道。
- `LEVELS` 里的 `escalate_after`（P0 60s / P1 180s / P2 300s）只通过 `/meta` 暴露给前端，**实际升级计时用 `ESCALATION_SECONDS`**（默认 180s）。
- 工单状态：`new → pushed → acked → verified`；分支 `suppressed`、`rejected`、`escalated`、`closed`。

### 6.2 规则引擎参数（去抖 + 状态机 + 冷却）

| 参数 | 值 | 位置 |
| --- | --- | --- |
| 连续确认帧数 | fire 2、smoke 2、overflow 3、litter 3、mixed_waste 2、dumping 2 | `settings.edge_confirm_frames`，可用 `EDGE_CONFIRM_FRAMES` 覆盖 |
| 自动关闭 | 连续 `EDGE_CLOSE_MISSES=4` 帧无目标 → `close` | `rules._step` |
| 冷却期 | 默认分级冷却：垃圾 45s、烟火 4.5s；冷却内重新立案需 `N+2` 帧。`builtin` 模式统一使用 `EDGE_COOLDOWN_SECONDS` | `rules._step` / `CooldownPolicy` |
| 持续期内 | 只更新 `hit_frames` / `avg_confidence`（保留最近 30 个置信度），不重复建单 | `pipeline._apply_decision` |
| 升级阈值 | `ESCALATION_SECONDS=180s`（文档 30 分钟，演示压缩） | `app/core/config.py` |
| 聚合窗口 | `AGGREGATE_WINDOW_SECONDS=300s` | `app/core/config.py`（`recent_same_type` 的统计窗口，用于研判提级；合并闸门是"仍有未闭环工单"） |

> 状态机按 **（站点, 事件类型）** 维护：`candidate → active → closed`；核销通过时应用层回调 `engine.resolve()` 主动关闭并进入冷却，避免同一事件立刻重复立案。

[![事件与工单状态机：连续命中触发立案，事件关闭后工单仍待处置，照片复检通过后核销。](docs/images/state-machine.svg)](docs/images/state-machine.svg)

### 6.3 VLM 研判规则

**默认 `MockVlmReviewer`（`vlm-mock-1.0`，规则化、可复现、约 +90ms 模拟时延）**

| 事件族 | 条件 | 结论 | 误报风险 |
| --- | --- | --- | --- |
| fire / smoke | 平均置信度 < **0.62** | `suppress`（疑似反光/蒸汽） | 0.78 |
| fire / smoke | 命中 ≤ `SUPPRESS_FIRE_MIN_HITS`（默认 2）帧 且 置信度 <0.75 且 持续 <3s | `suppress`（单帧反光） | 0.58 |
| fire / smoke | 其余 | 确认，等级 **P0** | 0.15 |
| overflow | 平均置信度 < `SUPPRESS_MIN_CONFIDENCE=0.55` | `suppress`（桶面反光） | 0.66 |
| overflow | 站点负荷率 < 0.6（视觉与负荷矛盾） | `suppress`（转人工复核） | 0.55 |
| overflow | 持续 ≥600s 或窗口内同类 ≥2 次 | 确认，**提级 P0** | 0.15 |
| overflow | 其余 | 确认 **P1** | 0.15 |
| litter / mixed_waste / dumping | 窗口内同类 ≥2 次 | 确认，**提级 P1** | 0.15（混投有桶色证据时为 0.20） |
| litter / mixed_waste / dumping | 其余 | 确认 **P2** | 0.15（混投有桶色证据时为 0.20） |

另外：窗口内同类告警 ≥1 次会在研判理由里追加"已聚合到同一工单"；工单正文统一包含 `站点 / 事件 / 证据（命中帧数、平均置信度、持续秒数）/ 研判 / 处置要求 / 核销方式`。

**真实 VLM（`LlmReviewer`，`name` 取 `LLM_MODEL`）**

- 用 `openai.OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=LLM_TIMEOUT, max_retries=LLM_MAX_RETRIES)`，`temperature=LLM_TEMPERATURE`（默认 0.2）、`max_tokens=LLM_MAX_TOKENS`（默认 1024），System Prompt 要求**只输出 JSON**（`decision/level/false_positive_risk/reason/suggestion/workorder_title/workorder_body`）；
- 输入简报字段：`event_type/event_name/station/phase/hit_frames/duration_seconds/avg_confidence/station_fill_ratio/recent_same_type_cases`；
- 自动剥离 Markdown 的 JSON 代码围栏；任何异常 → 回退 Mock 并在 `reason` 前加 `LLM 调用失败(Type)，回退规则研判：`；
- `LLM_MAX_RETRIES` 默认 `0`：一次超时立刻降级，不在 SDK 里重试拖住研判；
- 连续失败 `LLM_BREAKER_THRESHOLD` 次后熔断，冷却 `LLM_BREAKER_COOLDOWN` 秒期间直接跳过调用（`GET /reviewer` 的 `provider_state.breaker` 可见 `failures/trips/open`）；
- `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` **三者齐全**才启用。

**VLM 的三段业务价值（对应申报表“语义聚合 / 等级评定 / 面向不同角色的处置提示语”）**

| 能力 | 实现 | 可见位置 |
| --- | --- | --- |
| 语义聚合（跨类型） | 同站点 300s 内、同事件族、且新事件等级不高于目标时，判定为同一起事件并**并入已有工单**；满溢 + 落地垃圾 → 「站点满溢外溢」 | 工单时间线 `review` / `aggregate`、`verdict.summary` |
| 一句话总结 | VLM 生成 `summary`（站点、事件、帧数、置信度、负荷、桶体、合并关系、建议） | 工单详情、日报、控制台 |
| 分角色提示语 | VLM 生成 `notifications{cleaner,property,grid}`，推送按角色取文案（不再全员同一段） | `/pushes` 的 `body`、小程序待办 |
| 当日总结 | `GET /reports/digest` 汇总当日统计，输出总结 + 问题 + 建议（无 LLM 走规则化） | 控制台「指标 → 今日总结」 |

> 开启图文核验后，真实 provider 可用时先做检测复检，再把事件上下文和处置照片交给 VLM。**"判为不合格"（`passed=false, degraded=false`）才退回整改**；VLM 调用异常/超时/未配置（`degraded=true`）属于"没法判"，按复检结论核销，响应里带 `degraded=true` 供前端提示。

### 6.4 自动核销语义（复检照片）

`POST /cases/{id}/handle` 的语义是"**处置后拍照回传，系统用同一边缘检测器复检这张照片**"，不是人工点"完成"：

1. **照片必填**：提交 `photo_base64` 或本工单照片直传返回的 `photo_url`；两者都缺 → 400，无效 URL → 400，图片 base64 长度 > 8,000,000 → 413。
2. 构造复检帧 `after_frame`：
   - `simulate_unresolved=false`（正常处置）：`overflow`/`litter` 视为已清运，复检帧 `fill_ratio=0.18`，`forced_events=()`；复检结束后写回该负荷并追加采样；
   - `simulate_unresolved=true`（演示开关）：保留站点原负荷，并把 `event_type` 作为强制命中注入 → 复检必然"仍检出目标"。
3. `ReDetectVerifier.verify`：把复检帧送进 `HybridDetector`（与检测同一套代码），取 `class_key == event_type` 且 `confidence ≥ SUPPRESS_MIN_CONFIDENCE(0.55)` 的检测为目标残留。
4. **通过**：`passed=true`，`score = 1 - 其他类最高置信度`，`status=verified`、写 `verified_at`、`engine.resolve()` 关闭状态机。
5. **不通过**：`passed=false`、`degraded=false`，`score=目标最高置信度`，`status=rejected`，重置 `escalation_due_at` 并**按原等级重新推送**（回退整改），可继续走升级链路。
6. 已结束工单（`verified`/`closed`/`suppressed`）再次处置 → 409。

> 开启 `VLM_VERIFY=1` 后，`ChainedVerifier` 在检测复检通过且 VLM 可用时追加图文核验；**VLM 不可用时 `degraded=true`，按复检结论核销且不重复派单**——否则一次网络抖动会把全站已完成的处置批量判成 `rejected`。可通过 `GET /reviewer` 查看当前核销器与熔断状态。

### 6.5 调度层算法

**A. 满溢预测 `EmaForecaster`（`ema+linear`）**

- 取该站点最近 `FORECAST_WINDOW=30` 个负荷采样；
- 当前值 = `max(EMA(alpha=0.4), 站点实时负荷率)`，保留 3 位小数；
- 斜率：对（小时, 负荷）做最小二乘，**负斜率截断为 0**，保留 3 位/小时；
- ETA：`current ≥ FILL_FORECAST_THRESHOLD(0.85)` → `0`；`slope ≤ 0.002/h` → `None`（不预测）；否则 `(0.85 - current) / slope × 60` 分钟；
- 置信度：基数 0.4；样本 ≥5 帧 +0.25；≥12 帧 +0.15；ETA ≤240 分钟 +0.1；上限 0.95；
- 输出 `predicted_full_at = now + eta`（`eta=None` 时为空）。

**B. 路线优化 `OrtoolsRoutePlanner`（`ortools-cvrptw`）**

| 项 | 取值 |
| --- | --- |
| 模型 | 单车带时间窗路线规划（`RoutingIndexManager(n, 1, 0)`，depot 为车库 `DEPOT_LAT/DEPOT_LNG`） |
| 需清运筛选 | `current_fill ≥ 0.6` 或 `eta == 0` 或 `eta ≤ 180 分钟` |
| 距离 | haversine（km），目标函数：**最小化总里程**（arc cost 单位米） |
| 时间维度 | `travel_min = round(里程 km / 车速 12 km/h × 60) + 6min（非车库出发加装卸）`；`slack=60`，`horizon=720` |
| 时间窗 | 每个清运点 `[0, min(720, max(60, eta+30))]`（`eta=None` 时按 240 分钟计）；车库发车 `[0,480]`，收车 `[0,720]` |
| 搜索 | `PATH_CHEAPEST_ARC` 初始解 + `GUIDED_LOCAL_SEARCH`，时间上限 **1500ms** |
| 输出 | `stops[]`（`order` 连续编号、到达时间 `eta_minutes`、单段里程 `distance_km`、紧急度 `urgency=current_fill`）、`total_distance_km`、`estimated_minutes = 里程/12×60 + 6×站点数` |
| 基线 | "定时定点、无差别跑遍全部站点"：车库 → 按 `code` 顺序遍历 → 同样 12km/h + 6min/站 |
| 节省 | `saved_minutes = max(基线 - 预计, 0)` |
| 边界 | 无站点需清运 → 空计划 + `note="当前无需清运"`；时间窗无解 → `RuntimeError`（全局 500，不返回假路线） |

---

## 7. 环境变量

全部定义在 `app/core/config.py: Settings`；配置项按功能分组见 [`.env.example`](.env.example)。在启动终端设置环境变量后重启，示例（PowerShell）：

```powershell
$env:SIM_ENABLED="1"
$env:MODEL_ENABLED="1"
# 需要外部推送时，在运行环境中配置 APPRISE_URLS
# 需要真实研判时，在运行环境中配置 LLM_BASE_URL、LLM_API_KEY 和 LLM_MODEL
$env:FRAME_SOURCE="sim"
$env:FILL_SOURCE="sim"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `HUITONG_DB` | `<demo>/data/huitong.db` | SQLite 文件路径 |
| `INFER_FPS_TARGET` | `12.0` | `/edge/status.target_fps` 与 `/meta`、`/metrics` 的帧率口径（文档目标 ≥10 FPS） |
| `EDGE_CLOSE_MISSES` | `4` | 连续无目标帧数达到即 `close` |
| `EDGE_COOLDOWN_SECONDS` | `45.0` | 事件关闭后的统一冷却期（`COOLDOWN_MODE=builtin`，冷却内重新立案需 N+2 帧） |
| `EDGE_CONFIRM_FRAMES` | `fire=2,smoke=2,overflow=3,litter=3,mixed_waste=2,dumping=2` | `key=value` 逗号分隔的逐事件确认帧数，只覆盖写出的键 |
| `ESCALATION_SECONDS` | `180.0` | 推送后未处置的升级阈值（文档 30 分钟，演示压缩；`1800` 即还原） |
| `AGGREGATE_WINDOW_SECONDS` | `300.0` | 研判用的"近期同类告警"统计窗口（`recent_same_type`）；同站点同类事件仍有未闭环工单时合并，不受此窗口限制 |
| `SUPPRESS_MIN_CONFIDENCE` | `0.55` | 研判/复检的最低置信度阈值（满溢抑制、残留判定） |
| `SUPPRESS_FIRE_MIN_HITS` | `2` | 高危类误报抑制的命中帧上限：`hit_frames ≤ 该值` 且置信度 <0.75 且持续 <3s → 抑制（`app/reasoning/review.py`） |
| `FILL_FORECAST_THRESHOLD` | `0.85` | 满溢阈值（预测与 `dispatch/predictions` 的 `threshold`） |
| `FORECAST_EMA_ALPHA` | `0.4` | EMA 平滑系数 |
| `FORECAST_WINDOW` | `30` | 最小二乘使用的采样窗口长度 |
| `DEPOT_LAT` / `DEPOT_LNG` | `23.4110` / `113.7300` | 清运车库坐标（OR-Tools 起点） |
| `SIM_ENABLED` | `1` | 是否启动 APScheduler 站点模拟器（`0/false/False` 关闭） |
| `SIM_TICK_SECONDS` | `2.0` | 模拟 tick 间隔（同时也是升级扫描的基准） |
| `SIM_FILL_RATE_PER_MIN` | `0.05` | 每站点每分钟负荷增长率（默认从 0.2 到 0.8 约 12 分钟；剧本会直接抬负荷） |
| `SIM_INFER_MS` | `60.0` | 数字孪生每帧 `sleep`，用于模拟端侧推理耗时 |
| `REVIEWER` | `auto` | `auto` 优先采用真实智能体 provider；`agent`（旧别名 `ecoscout`）也接受 stub；`mock` 跳过智能体选择，未配 `LLM_*` 时使用规则研判 |
| `AGENT_PROVIDER` | `stub` | 智能体 provider：`stub`（本地规则）/ `openai` / `local`（OpenAI 兼容接口） |
| `VLM_VERIFY` | `0` | 核销时是否叠加 VLM 图文核验（复检检测始终开启） |
| `COOLDOWN_MODE` | `graded` | 冷却策略：`graded`（或兼容别名 `ecoscout`，本地分级表）/ `builtin`（单一 `EDGE_COOLDOWN_SECONDS`） |
| `COOLDOWN_SCALE` | `0.05` | 冷却表缩放：0.05 → 垃圾 45s、烟火 4.5s；生产设 1.0 |
| `TRACKER_ENABLED` | `1` | 是否用 IoU 跟踪给检测分配 `track_id` |
| `LLM_VLM_MODEL` | 同 `LLM_MODEL` | VLM 图文核销用的模型（需支持图片输入） |
| `LLM_TEMPERATURE` / `LLM_MAX_TOKENS` | `0.2` / `1024` | 研判智能体的采样参数 |
| `MODEL_ENABLED` | `1` | 本地模式是否加载 ONNX 模型（`0` 时本地检测走数字孪生） |
| `DETECTOR_MODE` | `local` | 检测形态：`local` 本进程 ONNX / `http` 调 Ecoscout / `twin` 纯数字孪生 |
| `ECOSCOUT_API` | `http://127.0.0.1:8010` | `http` 模式的 Ecoscout 地址（调 `POST /api/detect/base64`） |
| `ECOSCOUT_API_TIMEOUT` | `2.5` | HTTP 检测超时（秒），超时即降级数字孪生 |
| `ECOSCOUT_PERSIST` | `0` | 调 Ecoscout 时是否让它落库/落图；`0`=只推理，台账只留 demo 一份 |
| `ECOSCOUT_WITH_IMAGE` | `0` | 是否让 Ecoscout 返回并保存绘制结果图（`0` 省带宽） |
| `BIN_COLOR_ENABLED` | `1` | 是否启用桶体颜色分类（ResNet18） |
| `BIN_COLOR_MODEL` | `./model/bin_color_resnet18.pt` | 桶体颜色权重路径 |
| `MODEL_DIR` | `./model` | ONNX 权重目录（Docker 里挂 `/app/model:ro`） |
| `MODEL_FILES` | `Garbage/best.onnx,fire_smoke_p2.onnx` | 逗号分隔、按序集成的模型列表（支持子目录相对路径；缺文件只记 `errors`，不阻断启动） |
| `MODEL_CONF` | `0.35` | 本地候选框分数门槛；Soft-NMS 衰减后的分数也必须高于此值 |
| `MODEL_IOU` | `0.45` | `hard` / `soft-linear` 的 IoU 阈值，或 `diou` 的 DIoU 阈值；高斯模式不使用 |
| `MODEL_NMS` | `hard` | 本地 ONNX 按业务类去重：`hard` 删除重叠框，`soft-linear` / `soft-gaussian` 降低重叠框分数，`diou` 按重叠与中心距离筛选 |
| `MODEL_NMS_SIGMA` | `0.5` | 仅用于 `soft-gaussian`；正数，越小则重叠框的分数衰减越快 |
| `ORT_INTRA_OP_THREADS` | `0` | 每个 ONNX session 的 intra-op 线程；`0` = 按 CPU/模型数自动均分（上限 4） |
| `ORT_INTER_OP_THREADS` | `1` | ONNX session 的 inter-op 线程 |
| `INGEST_MAX_DIM` | `1280` | 上传/安卓相机帧最长边上限；`0` = 不缩放 |
| `APPRISE_URLS` | 空 | 逗号分隔的 Apprise URL；空则只有站内通道 |
| `LLM_BASE_URL` | 空 | OpenAI 兼容接口地址 |
| `LLM_API_KEY` | 空 | API Key |
| `LLM_MODEL` | 空 | 模型名（同时作为研判器 `model` 字段） |
| `LLM_TIMEOUT` | `8.0` | OpenAI 客户端超时（秒），构造 `openai.OpenAI(timeout=...)` 时使用 |
| `LLM_MAX_RETRIES` | `0` | OpenAI SDK 层重试次数；默认 `0` 保证失败即降级，不让一次网络抖动拖住研判 |
| `LLM_BREAKER_THRESHOLD` | `3` | 连续失败达此次数后熔断，后续调用直接跳过并走规则兜底 |
| `LLM_BREAKER_COOLDOWN` | `60` | 熔断冷却秒数；期满放行一次试探，成功即清零 |
| `RETENTION_HOURS` | `24.0` | `edge_frames` / `fill_samples` / `audit_logs` 的保留窗口（小时），`0` = 不清理 |
| `RTSP_OPEN_TIMEOUT_MS` | `5000` | RTSP/视频源打开超时（毫秒，FFmpeg 后端），防止死地址阻塞拉流线程 |
| `FRAME_SOURCE` / `RTSP_URLS` | `sim` / 空 | `rtsp` 按站点拉流，URL 格式见 §4.8 |
| `RTSP_TARGET_FPS` / `RTSP_RECONNECT_SECONDS` | `2.0` / `3.0` | 拉流目标帧率 / 初始重连间隔（秒） |
| `RTSP_IO_TIMEOUT_MS` | `5000` | RTSP/TCP I/O 超时（毫秒），网络冻结时让 ffmpeg 自行退出 |
| `RTSP_READ_TIMEOUT_MS` | `0` | 单帧读超时（毫秒）；`0` = 按 `3/帧率` 自动，范围 5~30s |
| `RTSP_STALL_SECONDS` | `10` | 卡流判定阈值；实际取 `max(本值, 读超时+1s)` |
| `RTSP_USE_FFMPEG` | `1` | `1` = ffmpeg 低延迟解码，`0` = OpenCV |
| `RTSP_HWACCEL` | `auto` | `auto/cuda/qsv/d3d11va/vaapi/none` 等固定枚举；非法值告警并回退 `auto` |
| `RTSP_HWACCEL_RETRY_SECONDS` | `600` | 硬解失败记忆时长；期内重连直接走软解 |
| `RTSP_TRANSPORT` | `tcp` | `tcp/udp/udp_multicast` |
| `RTSP_WIDTH` / `RTSP_HEIGHT` | `0` / `0` | 已知分辨率可写死，省掉额外一路 RTSP 探测会话 |
| `RTSP_MAX_DIM` | `1280` | 自动探测时把 4K 源等比压到最长边上限；`0` = 不压 |
| `RTSP_PROBE_CACHE_SECONDS` | `600` | 尺寸探测缓存时长；`0` = 每次重连重新探测 |
| `RTSP_MAX_STREAMS` | `8` | 并发拉流上限；`0` = 不限制 |
| `FILL_OVERFLOW_FLOOR` / `FILL_LITTER_VALUE` | `0.90` / `0.80` | 桶框重叠溢出的负荷下限 / 桶旁落地垃圾的负荷估值 |
| `FILL_EMA_ALPHA` / `FILL_MIN_CONFIDENCE` | `0.5` / `0.5` | 视觉估计平滑系数 / 融合模式写入阈值 |
| `FILL_SOURCE` | `sim` | `vision` 用检测结果估算负荷，`fusion` 在达到 `FILL_MIN_CONFIDENCE` 时融合视觉估算 |
| `AUTH_ENABLED` / `JWT_LIFETIME_SECONDS` | `0` / `43200` | 开启认证后按角色、社区和站点授权，JWT 有效期按秒计 |
| `JWT_SECRET` | 开发用默认值 | 开启认证时配置独立签名密钥 |
| `AUTH_DB` | `<demo>/data/auth.db` | SQLite 认证库 |
| `UPLOAD_DIR` | `<demo>/data/uploads` | 工单照片目录；原 `/uploads/cases/{id}/{name}` 地址按工单读取权限访问。Docker 中默认 `/data/uploads` |

**非环境变量（代码固定）**

| 字段 | 值 |
| --- | --- |
| `app_name` | 慧瞳净界 —— 社区垃圾站点智能识别与预警系统 |
| `version` | `0.6.0-demo` |
| `api_prefix` | `/api/v1` |
| `samples_dir` | `<demo>/samples`（🆕 `/samples` 系列接口） |

---

## 8. 演示脚本

### 8.1 六个一键剧本（`POST /api/v1/demo/scenario/{name}`）

| 剧本 | 控制台按钮 | 做了什么 | 预期看点 |
| --- | --- | --- | --- |
| `closed_loop` | 一键：满溢闭环 | `ST-A` 负荷抬到 0.90 → 连续 3 帧检出满溢 → 立案 → VLM 确认 P1 → 推保洁员 | 工单 `P1/已推送`；接单 + 拍照后 `verified` |
| `fire_alert` | 烟火双通道 | `ST-B` 注入 6 帧 `fire@0.93` → 2 帧立案 → P0 → 物业 + 网格员 | 双角色推送；配置 `APPRISE_URLS` 时同时出现 `inapp` + `apprise`，时延对 5s SLA |
| `false_positive` | 误报抑制 | `ST-C` 注入 4 帧 `smoke@0.44` → 2 帧立案 → VLM 判反光/蒸汽 | 工单 `suppressed`、`false_positive_risk=0.78`、**零推送**，计入抑制率 |
| `mixed_waste` | 混投派单 | `ST-D` 注入 5 帧 `mixed_waste@0.74` | `P2` 路由到**社区网格员**（不是保洁员） |
| `unresolved` | 回退整改 | 先跑 `closed_loop`，再以 `simulate_unresolved=true` 回传照片 | 复检仍检出满溢 → `rejected` + 重新推送，时间线出现 `verify` |
| `dispatch` | （无按钮，用「清运调度 → 生成清运路线」，即 `POST /dispatch/plan`） | 近 30 个负荷采样 → EMA + 最小二乘 → OR-Tools CVRPTW | `solver=ortools-cvrptw`、`stops` 顺序、里程/预计耗时/较基线节省 |

剧本接口返回 `{scenario, title, steps[], case_ids[], detail?}`。表中等级、风险与推送结果对应默认规则研判和初始演示数据。

### 8.2 控制台 3 分钟版

| 时间 | 操作 | 讲什么 |
| --- | --- | --- |
| 0:00 | 打开 <http://127.0.0.1:8020/>（总览） | 8 站点在线、负荷率滚动、ECharts 趋势图、右侧逐帧事件流与推送台账；顶部显示研判引擎（`vlm-mock-1.0` 或 `vlm-llm`）与检测引擎（已加载时显示 `ONNX × N`，否则 `数字孪生`） |
| 0:25 | 点「一键：满溢闭环」 | 3 帧去抖 → 立案 → 研判 P1 → 推送保洁员；打开工单看时间线（edge → review → push） |
| 0:55 | 工单抽屉：接单 → 「模拟拍照」 | 复检照片送进同一边缘检测器 → 自动核销 `verified`，站点负荷写回 |
| 1:20 | 点「回退整改」（或勾选"模拟未整改"再回传） | 复检不通过 → `rejected` → 重新推送；再点「升级」演示 P1→P0 |
| 1:50 | 点「烟火双通道」 | P0、物业 + 网格员、5s SLA；未配 Apprise 时说明"站内通道 + 可插拔外部通道" |
| 2:10 | 点「误报抑制」 | 低置信烟雾被研判抑制、**不派单**；指标页看抑制率 |
| 2:25 | 「清运调度」→ 生成清运路线 | EMA 预测 ETA + OR-Tools 时间窗排线；对比"定时定点"基线的节省分钟 |
| 2:45 | 「指标」→「站点感知」 | 对照申报目标和本机实测值；已加载权重并放入样张时，点「用示例画面检测」，核对 `engine=onnx`、检测框和置信度 |

> 答辩小贴士：设置 `SIM_ENABLED=0` 后调用 `POST /demo/tick?ticks=1`，可单步演示规则链路。要展示真实推理，请上传图片或使用自备样张，并在该帧响应里确认 `engine=onnx` 或 `http`。

### 8.3 命令行验收

```powershell
python -m compileall -q app tools tests
python tools/check_requirements.py
python tools/check_business_doc.py
python -m pytest tests -q     # 全量收集 190 个用例，按本机资源跳过部分视觉用例
```

> 关于“复检”的口径：`tests/conftest.py` 用 Pillow 生成有效 PNG 作为处置照片。控制台「模拟拍照」生成示意照片；有真实模型时可上传现场照片复检。勾选「模拟未整改」会注入原事件，用于演示回退整改。

---

## 9. 分层叠加路线

按“接口先行、最小实现、逐层叠加”梳理当前主链路：

| 阶段 | 内容 | 状态 | 落点 |
| --- | --- | --- | --- |
| P0 | 接口契约 + 数据模型 + 存储骨架 | ✅ | `app/core/contracts.py` / `app/api/schemas.py` / `app/storage/db.py` |
| P1 | 最小闭环：一帧 → 检测 → 工单 → 列表 | ✅ | `app/pipeline.py` |
| P2 | 规则引擎：去抖、状态机、聚合、冷却 | ✅ | `app/reasoning/rules.py` |
| P3 | VLM 研判：误报抑制、等级、工单文案 | ✅ | `app/reasoning/review.py` |
| P4 | 分级推送 + 处置回传 + 自动核销 + 超时升级 | ✅ | `app/analytics/ops.py` / `app/pipeline.py` |
| P5 | 满溢预测 + 清运路线 | ✅ | `app/analytics/forecast.py`（OR-Tools） |
| P6 | 控制台、指标对照、断网补传、一键剧本 | ✅ | `app/templates/console.html` / `app/simulation/sim.py` |
| P7 | **开源件与真模型**：本地 YOLOv8 ONNX 推理与解码，Ecoscout HTTP 检测可选；调度、通知和图表的组件见 §3 | ✅ | `app/perception/edge_onnx.py`、`app/perception/yolo_backend.py`、`app/perception/edge_http.py` |
| 后续落地 | RTSP / 本地视频拉流、视觉负荷估算、VLM 图文核验 | 已实现 | `app/perception/rtsp.py`、`app/perception/fill_estimate.py`、`app/reasoning/agent.py` |
| 移动端 | Camera2 定时送帧；端侧 INT8 检测与聚类模块 | 送帧已接入，端侧框待联调 | `mobile/android/`、`mobile/server_edge_detections.patch` |

**下一步（同一套 Protocol 继续叠加，不动上层）**

1. **扩展视频源**：RTSP 与本地视频回放已接入；其他协议可沿用 `FramePacket` 与站点流水线。
2. **端侧检测框联调**：对齐手机检测框字段与服务端接收协议，验证端侧结果如何参与工单判断（当前接入状态见 §4.10）。
3. **WebSocket / SSE**：把控制台 2.5s 轮询换成服务端推送；`PushChannel` 再加企业微信/钉钉原生存量实现（Apprise 已覆盖大部分场景）。
4. **Postgres**：`Store` 单类封装了全部 SQL，替换为 Postgres 实现即可；再压 8 站点以上并发与多进程部署。
5. **小程序端**：直接消费 `/tasks?role=` 与 `/cases/{id}/handle` 两个接口；接单/拍照/核销语义已按移动端设计。

---

## 10. 已知边界与口径

1. **服务端 ONNX 与端侧 INT8**：服务端使用 CPU 推理，同帧按输入尺寸复用预处理，多个模型可并行计算；手机工程另含 INT8 模型（§4.10）。`/edge/status` 的 `fps` 按平均推理耗时估算处理能力，`sample_fps` 反映实际采样节奏；答辩时按所用设备与真实画面分别读数。
2. **数字孪生的适用范围**：无图帧、注入剧本以及无可用本地模型时，`HybridDetector` 使用模拟结果；远端检测失败会标记 `twin(http-degraded)`。`/detector` 可查模型加载情况，送帧响应的 `engine` 可确认该帧的实际执行路径。
3. **时间被压缩**：`ESCALATION_SECONDS=180s`（文档 30 分钟）、`SIM_TICK_SECONDS=2s`、模拟推理 `SIM_INFER_MS=60ms`；`/meta.demo_config` 与 `doc_note` 会把压缩口径返回给前端。
4. **单进程；鉴权默认关闭**：SQLite WAL + 进程内规则状态适合本机演示。`AUTH_ENABLED=1` 启用 JWT + Casbin，按角色、社区和站点约束业务操作（§4.7）；管理接口与权限矩阵见 [`接口说明-正式版.md`](docs/接口说明-正式版.md)。
5. **处置照片有两条存储路径**：传 `photo_base64` 时工单保存图片数据；先调 `/cases/{id}/photos` 直传再提交 `photo_url` 时，文件落在 `UPLOAD_DIR`，工单保存 URL。复检均使用实际图片内容。
6. **外部通道与 VLM 默认关闭**：不配 `APPRISE_URLS` 就只有站内通道；不配 `LLM_*` 就只有规则化 Mock 研判——这是刻意的降级设计，保证断网答辩也能跑完整链路。
7. **配置项均已接线**：`SUPPRESS_FIRE_MIN_HITS`（研判抑制帧上限）与 `LLM_TIMEOUT`（openai 客户端超时）都在运行路径上生效；原预留的 `PUSH_RETRY_LIMIT` 已移除，避免"配了不生效"。
8. **剧本可重复执行**：同一站点/事件重复触发会被聚合到同一未闭环工单（只累加 `duplicate_count` 并写聚合时间线，**不重复推送**）；需要干净演示态时调用 `POST /demo/reset`。
9. **站点、人员、坐标、剧本步骤均为演示数据**；`data/` 下 SQLite 文件不入库（`.gitignore`）。

---

## 11. 相关文档

- 完整接口在线调试（含演示参数）：启动后打开 <http://127.0.0.1:8020/docs>。
- **只含真实业务接口的正式版**：[`docs/接口说明-正式版.md`](docs/接口说明-正式版.md)（+ [`docs/openapi.business.json`](docs/openapi.business.json)）
- 五层数据流、模块职责、数据表与设计取舍：[`docs/架构说明.md`](docs/架构说明.md)
- 关键实现约束与测试背景：[`docs/设计决策说明.md`](docs/设计决策说明.md)
