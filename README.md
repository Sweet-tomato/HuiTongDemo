# 慧瞳净界 —— 社区垃圾站点智能识别与预警系统（Demo）

> **一句话定位**：按《第十九届"挑战杯"广东大学生课外学术科技作品竞赛 · 参赛作品申报表》实现的**可运行五层 Demo**——摄像头一帧画面进来，经边缘 YOLOv8 检测、规则引擎去抖立案、VLM 二次研判、分级推送、拍照回传复检核销，最后用满溢预测 + OR-Tools 排清运路线，全流程在 `http://127.0.0.1:8020` 的控制台上可看可点。

| 项 | 值 |
| --- | --- |
| 版本 | `0.6.0-demo`（`app/config.py: settings.version`） |
| 后端 | FastAPI + SQLite（单进程、零外部服务） |
| 控制台 | `/` 与 `/console`（单文件原生 JS，无构建步骤） |
| 接口 | 全部挂在 `/api/v1` 下，共 **39** 个操作（38 个路径）；`/docs` 为自动生成的 OpenAPI |
| 端口 | `8020` |
| 测试 | 全量用例 **52** 个（其中 `tests/test_flow.py` 32 个；未放权重时 ONNX 用例自动 skip） |
| 演示数据 | 8 个站点（`ST-A`…`ST-H`）、6 类事件、6 个一键剧本 |

**文档地图**

| 文件 | 内容 |
| --- | --- |
| `README.md`（本文） | 定位、架构、快速开始、开源件表、接口清单、主链路、规则、环境变量、演示脚本、边界 |
| `docs/接口说明.md` | 从本文抽出的完整接口表 + 逐接口请求/响应示例（**含演示接口**，联调用） |
| `docs/接口说明-正式版.md` | **只含真实业务接口**（32 路径 / 33 操作）：不含 `/demo/*`、`/samples*`，也不含 `forced_*`、`simulate_unresolved` 等演示字段；附生产配置与待补接口 |
| `docs/openapi.business.json` | 过滤后的机器可读规范（可生成前端 TS 类型），由 `tools/export_business_openapi.py` 导出 |
| `docs/架构说明.md` | 五层数据流、模块职责、数据表、关键设计取舍 |
| `docs/申报表原文.txt` | 申报表 OCR 原文（只读参考，未改动） |

---

## 1. 五层架构

申报表定义的「感知层 → 边缘层 → 智能层 → 应用层 → 调度层」，在本 demo 中各自落成**可替换的 Protocol + 一个默认实现**：

| 层 | 职责 | 实现 | 文件 |
| --- | --- | --- | --- |
| 感知层 | 站点注册、7×24 取帧（模拟器 / 上传画面 / 数据集样张） | `StationSimulator`（APScheduler 每 2s 为每个在线站点产一帧） | `app/sim.py`、`app/api.py`、`app/db.py` |
| 边缘层 | 本地 YOLOv8 推理、低时延、断网缓存与补传 | `HybridDetector`（`OnnxDetector` 真模型 + `SimulatedDetector` 数字孪生）+ `EdgeNode`（帧率/时延/backlog） | `app/edge_onnx.py`、`app/edge.py` |
| 智能层 | 规则引擎去抖 + 事件状态机；VLM 二次研判、聚合、误报抑制、等级评定、工单文案 | `EventRuleEngine` + `Reviewer`（`MockVlmReviewer` / `LlmReviewer`） | `app/rules.py`、`app/review.py`、`app/taxonomy.py` |
| 应用层 | 分级推送（站内 + Apprise 外部通道）、接单、拍照回传、复检自动核销、超时升级 | `DispatchService`（`InAppChannel`/`AppriseChannel`）+ `ReDetectVerifier` | `app/ops.py`、`app/pipeline.py` |
| 调度层 | 满溢时序预测 + 清运顺序与路线优化 | `EmaForecaster`（EMA + 最小二乘）+ `OrtoolsRoutePlanner`（CVRPTW） | `app/forecast.py` |
| 编排 | 一帧从检测到工单闭环的流水线、总览与指标 | `Pipeline` / `AppContext` | `app/pipeline.py`、`app/context.py`、`app/main.py` |

层与层之间**只通过 `app/contracts.py` 的 Protocol 通信**（`Detector`、`Reviewer`、`PushChannel`、`DispositionVerifier`、`Forecaster`、`RoutePlanner`、`FrameSource`），换实现不动上层。

### 1.1 目录

```text
HuiTongDemo/
├─ app/
│  ├─ config.py       # 全部可调参数（环境变量 + 默认值）
│  ├─ taxonomy.py     # 事件类型 / 等级 / 角色 / 路由 / SLA / 话术
│  ├─ contracts.py    # ★ 7 个接口契约（Protocol）+ 跨层数据结构
│  ├─ schemas.py      # API 请求/响应模型（Pydantic v2）
│  ├─ db.py           # SQLite 存储（7 张表）+ 种子站点
│  ├─ edge.py         # SimulatedDetector（数字孪生）+ EdgeNode（帧率/离线缓存）
│  ├─ edge_onnx.py    # OnnxDetector（YOLOv8 权重 + 自包含解码）+ HybridDetector
│  ├─ yolo_backend.py # 自包含 ONNX 后端（letterbox/解码/NMS）
│  ├─ rules.py        # 事件规则引擎：连续 N 帧、冷却、状态机
│  ├─ review.py       # MockVlmReviewer（规则化）/ LlmReviewer（openai SDK）
│  ├─ ops.py          # 分级推送 + 复检核销
│  ├─ forecast.py     # EMA + 最小二乘预测；OR-Tools CVRPTW 路线
│  ├─ sim.py          # APScheduler 站点模拟器 + 6 个一键剧本
│  ├─ pipeline.py     # 编排层（检测→事件→研判→推送→处置→核销→升级）
│  ├─ auth.py         # 认证与授权（fastapi-users + Casbin）
│  ├─ security/       # Casbin model.conf / policy.csv
│  ├─ api.py          # REST 路由（36 个路径）
│  ├─ main.py         # FastAPI 入口 + 控制台 / 静态资源托管
│  ├─ context.py      # 进程内单例装配
│  ├─ utils.py        # 时间/ID/球面距离/p95
│  ├─ static/echarts.min.js     # Apache ECharts 5.6.0（本地内置，离线可用）
│  └─ templates/console.html    # 单页控制台（7 个 Tab，2.5s 轮询）
├─ samples/           # 两张真实样张（station-sample-1/2.jpg）
├─ tests/             # conftest.py + test_flow/test_fill/test_ops_api/test_admin_api/test_auth（81 用例）
├─ tools/             # acceptance.py（HTTP 全量验收）、screenshot.py（Playwright 截图）
├─ shots/             # 控制台截图（01-overview … 09-plan，共 9 张）
├─ docs/              # 申报表原文、接口说明、架构说明
├─ data/              # SQLite 库与上传目录（.gitignore）
├─ requirements.txt
└─ start.ps1 / start.bat
```

---

## 2. 快速开始

### 2.1 环境

- Windows / macOS / Linux，Python **3.10+**（`start.ps1` 的检查口径）
- 纯 CPU 即可；ONNX 推理用 `onnxruntime` 的 `CPUExecutionProvider`

### 2.2 安装与启动

```powershell
cd HuiTongDemo
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```

打开：

- 控制台 <http://127.0.0.1:8020/>（同内容别名 `/console`）
- 接口文档 <http://127.0.0.1:8020/docs>（OpenAPI；路径/参数与本文接口表一致，响应字段见 `docs/接口说明.md`）

Windows 一键：双击 `start.bat`（内部调 `start.ps1`：检查依赖 → 打开浏览器 → 起 uvicorn）。

### 2.3 依赖与真实模型

`requirements.txt` 分五组：

- **Web**：`fastapi` / `uvicorn[standard]` / `python-multipart` / `pydantic` / `httpx`
- **认证**：`fastapi-users[sqlalchemy]` / `casbin` / `sqlalchemy` / `aiosqlite`
- **边缘检测**：`onnxruntime` / `opencv-python-headless` / `numpy`
- **业务**：`torch`+`torchvision`（桶体颜色，可关）/ `ortools` / `apscheduler` / `apprise` / `openai`
- **测试**：`pytest` / `Pillow`；截图工具另需 `playwright`（可选，注释在文件末尾）

真实 ONNX 推理只需把权重放进 `model/`（已 gitignore，属本机资产）：

```text
HuiTongDemo/
├─ model/
│  ├─ Garbage/best.onnx       # 垃圾检测 (Garbage/GarbageBin/Overflow; best_int8 为量化备选)
│  ├─ fire_smoke_p2.onnx      # 烟火检测 (tools/export_onnx.py 从 .pt 导出)
│  └─ bin_color_resnet18.pt   # 桶体颜色分类 (torch, 可关)
└─ samples/                   # 示例画面 (jpg/png, 控制台可直接跑)
```

解码与桶色推理均为本仓库自包含实现（`app/yolo_backend.py` / `app/bin_color.py`），不再要求 Ecoscout 同级目录。权重缺失时不会阻断启动，`GET /api/v1/detector` 的 `errors` 会说明原因，主链路自动只走数字孪生。Docker 运行时挂载：`-v ./model:/app/model:ro`。

### 2.4 验证

```powershell
# 健康检查
curl http://127.0.0.1:8020/api/v1/health

# 全流程 HTTP 验收（会重置数据，跑 6 个剧本 + 指标）
python tools/acceptance.py

# 端到端测试（独立临时库、关闭模拟线程、SIM_INFER_MS=0）
python -m pytest tests -q
```

### 2.5 常用开关

| 目的 | 做法 |
| --- | --- |
| 关闭后台模拟器，只手动送帧 | `$env:SIM_ENABLED="0"` 后重启 |
| 关闭真实模型，只走数字孪生 | `$env:MODEL_ENABLED="0"` |
| 恢复文档口径的 30 分钟升级 | `$env:ESCALATION_SECONDS="1800"` |
| 清空演示数据 | 控制台「重置演示数据」或 `POST /api/v1/demo/reset` |

所有变量见 §7。

---

## 3. 开源件使用表

> 设计原则：**能直接用开源件的地方不手写**，且每个开源件都落在一个 Protocol 边界后面——不可用时自动降级，链路不断。

| 组件 | 用途 | 替代了什么手写实现 | 代码位置 |
| --- | --- | --- | --- |
| **FastAPI** + uvicorn + Pydantic v2 + python-multipart | REST 路由、请求校验、OpenAPI、静态资源与控制台托管 | 手写 `http.server` 路由表、手写参数解析与校验、手写 Swagger | `app/main.py`、`app/api.py`、`app/schemas.py`、`requirements.txt` |
| **SQLite**（stdlib `sqlite3`，WAL 模式） | 站点 / 帧 / 工单 / 时间线 / 推送 / 满溢时序 / 计划 共 7 张表 | 自研文件存储或进程内字典（重启即丢） | `app/db.py` |
| **onnxruntime**（CPU）+ **opencv-python-headless** | YOLOv8 ONNX 推理；base64 图像解码（`cv2.imdecode`） | 手写推理后端、手写解码 | `app/edge_onnx.py: OnnxDetector.detect/_decode` |
| **本仓库 YOLOv8 解码**（`app/yolo_backend.py: YoloOnnxBackend`） | letterbox 预处理、YOLOv8 输出解码、按类 NMS | 原本要复用外部工程的推理代码 | `app/edge_onnx.py: OnnxDetector`、`YoloOnnxBackend.names`（读 ONNX 元数据 `names`）、`_NAME_TO_KEY` 类别映射、`_merge()` 多模型去重 |
| **桶体颜色分类**（`bin_color_resnet18.pt` + `app/bin_color.py` 自包含推理） | 桶体裁剪后跑 ResNet18，补 `bin_color` / `bin_type`（蓝可回收 / 绿厨余 / 红有害 / 灰其他），作为混投研判证据 | 手写颜色阈值判定（受光照影响大） | `app/bin_color.py: BinColorService/_ResNet18Classifier`、`app/edge_onnx.py` 桶体分支、`app/review.py` 证据链 |
| **Ecoscout HTTP 服务**（`POST /api/detect/base64`） | 检测下沉到独立进程：进程/版本解耦、多机部署，超时或不可用自动降级数字孪生 | 进程内 import 的强耦合（模型升级要重启 demo） | `app/edge_http.py: EcoscoutHttpDetector`、`app/edge_onnx.py: HybridDetector(mode="http")` |
| **Google OR-Tools**（`ortools.constraint_solver`） | CVRPTW 清运路线：以预测满溢时间为最迟到达时间窗，最小化总里程 | 手写"最近邻贪心 + 排序"（旧实现） | `app/forecast.py: OrtoolsRoutePlanner.plan()` |
| **APScheduler**（`BackgroundScheduler`） | ① 站点模拟 tick（`SIM_TICK_SECONDS`）② 超时升级扫描（`max(3s, 3×tick)`） | 手写 `threading.Timer` 循环 / 自建调度器 | `app/sim.py: StationSimulator.start()` |
| **Apprise** | 企业微信 / 钉钉 / 邮件 / 短信 / Telegram 等上百种推送通道，多 URL 一次下发 | 为每家平台各写一套 webhook 适配 | `app/ops.py: AppriseChannel`（`settings.apprise_urls`） |
| **Apache ECharts 5.6.0**（本地 `app/static/echarts.min.js`，非 CDN） | 总览页「站点负荷趋势」折线图、指标页「事件分布」环形饼图 | 手写 canvas/SVG 图表 | `app/templates/console.html: refreshTrend()/renderTypeChart()`、`app/static/echarts.min.js` |
| **openai 官方 SDK** | VLM 研判走 OpenAI 兼容接口（DeepSeek / Qwen / vLLM 均可） | 手写 HTTP 请求 + JSON 解析 + 重试 | `app/review.py: LlmReviewer` |
| **fastapi-users**（JWT 认证） | 用户表、argon2 密码哈希、`/auth/jwt/login` 登录与 Token 校验 | 手写登录接口、密码哈希、Token 签发/过期 | `app/auth.py`、`app/main.py` |
| **Casbin**（RBAC 策略） | 角色 × 社区 × 资源 × 动作的授权判定（`model.conf` + `policy.csv`） | 手写 if/else 权限判断 | `app/auth.py`、`app/security/` |
| **Pillow / httpx**（测试侧） | 验收与测试依赖 | — | `requirements.txt`、`tools/acceptance.py` |

### 3.1 降级矩阵（答辩现场最关心）

| 缺什么 | 系统行为 | 看哪里 |
| --- | --- | --- |
| 缺 ONNX 权重 | `OnnxDetector.loaded=False`，`HybridDetector` 全走数字孪生；`/detector` 返回 `errors` | `app/edge_onnx.py` |
| 未配置 `APPRISE_URLS` | 只有站内通道 `inapp`；高危事件也不会有第二通道 | `app/ops.py: channels_for()` |
| 未配置 `LLM_*`（三者任一为空） | 走 `MockVlmReviewer`，结果可复现；配齐后自动切 `LlmReviewer`，调用异常再回退 Mock | `app/review.py: build_reviewer()` |
| 未装 OR-Tools | `/dispatch/plan` 在 `import ortools` 处失败 → 全局 500（不会静默给错方案） | `app/forecast.py` |
| 控制台图表库缺失 | 图表区留白，主流程不受影响（`refreshTrend` 内 try/catch） | `app/templates/console.html` |
| 未装 torch / 缺颜色权重 | `BinColorService.loaded=False`，桶体仍输出检测框但没有 `bin_type`；`/detector.bin_color.errors` 说明原因 | `app/bin_color.py` |
| HTTP 模式下 Ecoscout 未启动/超时 | 该帧 `engine=twin(http-degraded)`，`/detector.http` 里累计 `errors` 与 `last_error`；主链路继续 | `app/edge_http.py`、`app/edge_onnx.py: HybridDetector.detect` |

### 3.2 与 Ecoscout 的两种联动模式

```powershell
# 模式 1（默认）：本进程直接跑 ONNX，权重在 ./model，解码与颜色分类自包含
$env:DETECTOR_MODE="local"

# 模式 2：检测下沉到独立 Ecoscout 服务（先把它跑起来）
cd ..\Ecoscout
$env:UPLOADS_DIR="C:\ecoscout_uploads"      # 非 ASCII 路径下 cv2.imwrite 会失败，必须指向纯英文目录
python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
cd ..\HuiTongDemo
$env:DETECTOR_MODE="http"
$env:ECOSCOUT_API="http://127.0.0.1:8010"
$env:ECOSCOUT_API_TIMEOUT="2.5"
```

| | `local` | `http` |
| --- | --- | --- |
| 依赖 | 只读 `./model` 下的权重 | Ecoscout 服务在线（8010） |
| 延迟 | 进程内 ~0.8–1s/帧（默认 2 模型并行 CPU 推理，实测见 `tools/bench_onnx.py`） | 多一跳 HTTP（本机 ~10ms + 对端推理） |
| 解耦 | 模型升级需重启 demo | Ecoscout 可独立升级/重启，demo 无感 |
| 副作用 | 无 | 默认 `ECOSCOUT_PERSIST=0`：调 Ecoscout 时带 `persist=false&with_image=false`，**只推理不落库**；不会产生第二份台账 |
| 失败行为 | 缺权重 → 数字孪生 | 超时/拒连 → 该帧 `twin(http-degraded)`，`/detector.http.errors` 计数 |

> **台账唯一权威**：demo 的 `cases` 是事件生命周期（状态机/聚合/升级/核销），Ecoscout 的 `alert_records` 只是逐帧流水。因此 http 模式默认让 Ecoscout「只推理不落库」；只有把 `ECOSCOUT_PERSIST=1` 显式打开才会双写（启动时会打 warning）。Ecoscout 侧对应参数：`POST /api/detect/{image,base64}?persist=false&with_image=false`（默认 `true`，保持它自己的页面行为不变）。

两种模式下，桶体颜色都会输出（`local` 用本进程 ResNet18，`http` 直接用 Ecoscout 返回的 `bin_color/bin_type_name`），并在研判与工单文案里作为「混投证据链」出现。


### 3.3 智能层实现（全部自包含）

早期版本按文件路径动态导入 Ecoscout 源码，现已全部收编为本仓库实现，不再要求 Ecoscout 目录：

| 能力 | 实现 | 接到哪里 | 开关 |
| --- | --- | --- | --- |
| **研判智能体**：`provider.review()`（规则兜底 + OpenAI 结构化输出） | `app/agent_provider.py: get_judgment_provider()`（stub 规则 / openai 真 LLM） | `app/agent.py: AgentReviewer`（实现本项目 `Reviewer`） | `REVIEWER=auto\|agent\|mock`、`AGENT_PROVIDER=stub\|openai\|local` |
| **VLM 图文核销**：`provider.verify_disposal()`（VLM 看图判处置） | 同上（`llm_vlm_model` 看图模型） | `AgentVlmVerifier` + `ChainedVerifier`（复检检测 + VLM 双通过才核销） | `VLM_VERIFY=1` |
| **分级冷却表**：垃圾 15min / 烟火 90s | `app/cooldown.py` 内置 `_GRADED_TABLE` | `CooldownPolicy`（规则引擎按事件类型取冷却） | `COOLDOWN_MODE=graded\|builtin`、`COOLDOWN_SCALE` |
| **IoU 跟踪**：`TrackEngine` 分配 `track_id` | `app/tracker.py` 内置贪心 IoU 匹配（同类降序匹配 + 寿命过期） | `IoUTracker`（挂在 `EdgeNode`，检测结果带 `track_id`） | `TRACKER_ENABLED` |
| **检测后处理规则**：火焰优先、溢出/落地垃圾关联最近桶体 | 借鉴 Ecoscout `detection_service.py` 的思路 | `Pipeline._enrich_detections`（同帧有火时抑制垃圾类；事件挂 `related_bin_type`） | 内置 |
| **统计口径**：24 小时分布 + 按类统计 | 借鉴 Ecoscout `record_service.py` | `Store.report_summary()` / `GET /reports/summary` | 内置 |

`GET /reviewer` 会同时返回 `reviewer` / `verifier` / `tracker` / `cooldown` 四段自述，答辩时可据此说明"现在到底用的是真模型还是规则兜底"。

Ecoscout 现在只剩一种联动：`DETECTOR_MODE=http` 时调用一个**正在运行的** Ecoscout 服务做检测（`POST /api/detect/base64`），属于服务间集成而非源码依赖。

---

## 4. 接口清单（`/api/v1`）

标记 🆕 的是本轮"直接复用开源件 + 真模型"升级时新增的接口。表中 `{id}` 为可读性简写，代码里的占位名是 `{station_id}` / `{case_id}`，实际 URL 结构一致。

### 4.1 感知层 / 边缘层

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/stations` | 站点列表（在线状态、负荷率、ETA、未闭环数） |
| POST | `/stations` | 新增站点（名称/地址/经纬度/摄像头/边缘设备/三类责任人/初始负荷） |
| 🆕 GET | `/stations/{id}` | 站点详情（同列表项结构；越站 404） |
| 🆕 PATCH | `/stations/{id}` | 编辑站点（名称/坐标/设备/责任人/rtsp_url/disabled，未传字段不改动） |
| 🆕 DELETE | `/stations/{id}` | 停用站点（软删除 `disabled=1`，历史保留，PATCH `{"disabled":false}` 恢复） |
| 🆕 POST | `/stations/{id}/fill` | 人工满溢校准 `{fill_ratio, note?}`：写站点值 + `source='manual'` 采样进预测 |
| 🆕 GET | `/detector` | 检测引擎自述：`engine`（`hybrid(local+twin)`）、`loaded`、`onnx_loaded`、各模型（按 `MODEL_FILES` 集成，默认垃圾+烟火 2 个）的类别与映射、`errors`、`conf_threshold`/`iou_threshold`、`twin` |
| 🆕 GET | `/samples` | 示例画面列表 `{samples:[{name,size}]}`（扫描 `samples/` 下的 jpg / jpeg / png） |
| 🆕 GET | `/samples/{name}` | 直接返回示例画面文件（`FileResponse`） |
| 🆕 POST | `/stations/{id}/samples/{name}` | **用示例画面跑一次真实 ONNX 推理**，返回完整落库结果 + `sample` |
| POST | `/stations/{id}/frames` | 上传一帧（multipart：`file`、`forced_events`（逗号分隔）、`fill_ratio`、`phase`） |
| POST | `/detections` | JSON 送帧：`{station_id, image_base64?, fill_ratio?, phase?, forced_events?, forced_confidence?}` |
| GET | `/edge/status` | 各站点边缘节点：`fps`（按均值推理耗时折算）、`sample_fps`、`infer_ms_avg`、`backlog`、`last_frame_at` |
| POST | `/stations/{id}/edge/{offline\|online\|flush}` | 断网 / 恢复 / 补传本地缓存 |
| GET | `/frames` | 最近逐帧检测结果（`limit` 1–100，默认 20） |

> 送帧类接口（`/stations/{id}/frames`、`/detections`、`/stations/{id}/samples/{name}`）的响应统一含：
> `cached`、`infer_ms`、`engine`（`onnx` / `http` / `twin` / `twin(http-degraded)`）、`bins[]`（桶体颜色与类型）、
> `detections[]`（事件类 + 桶体，桶体带 `bin_color` / `bin_type` / `bin_type_name`）、`decisions[]`、`cases[]`。
> 字段级示例见 [`docs/接口说明.md`](docs/接口说明.md)。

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
| 🆕 GET | `/cases/export` | 台账导出 CSV（UTF-8 BOM + 公式注入防护，`?limit=` 上限 10000） |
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
| GET | `/metrics` | 指标实测值（edge / intel / ops）+ 申报目标 `sla_targets` |
| GET | `/health` | 健康检查：状态、版本、站点数、模拟器开关、研判器名、DB 路径 |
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

逐接口的请求/响应示例见 [`docs/接口说明.md`](docs/接口说明.md)。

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

**隔离规则**（`AUTH_ENABLED=1` 生效）：未登录 401、越权 403；数据范围由 `user_stations` 强制收窄，跨站点/跨社区一律 404 或空列表。

> 以上规则对全部业务接口生效：送帧/检测与 `/frames`、`/events`、`/edge/status` 按站点范围收窄（越站 404、跨社区空列表）；`/overview`、`/metrics`、`/reports/*`、`/dispatch/*` 仅 admin/property；`/demo/*` 仅 admin。详见 [`接口说明-正式版.md`](docs/接口说明-正式版.md) §3.0。

演示账号：`admin@demo.local / Admin@12345`、`property@demo.local / Property@123`、`cleaner@demo.local / Cleaner@123`、`grid@demo.local / Grid@123`。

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
| overflow 框与桶框重叠 | 0.90 + 0.09×min(外露/桶框, 1)，上限 0.99 | 0.55 + 0.4×conf |
| 落地垃圾落在桶框附近（外扩 15%） | 0.80 | 0.35 + 0.3×conf |
| 只有 overflow、没框到桶 | 0.92 | 0.45 + 0.35×conf |
| 画面干净（只框到桶） | **不判断**，保留原值 | — |

只做“有证据才更新”，不用干净画面把负荷率压到 0——桶内不可见。融合模式 `fusion` 下低于 `FILL_MIN_CONFIDENCE` 只上报不覆盖。
送帧响应新增 `fill_estimate{value,confidence,method,evidence}` 与 `station_fill_ratio`。

## 5. 主链路时序：一帧从感知到核销

```text
感知层            边缘层                 智能层                应用层                   调度层
摄像头/模拟器
  │ FramePacket
  ├──────────────▶ EdgeNode.infer
  │                  │ HybridDetector.detect
  │                  │   ├─ OnnxDetector（ONNX 真模型，按 MODEL_FILES 集成，默认 2 个）
  │                  │   └─ SimulatedDetector（数字孪生兜底）
  │                  ▼ EdgeResult(detections, infer_ms)
  │                           │ EventRuleEngine.feed
  │                           ▼ RuleDecision(open/sustain/close)
  │                           │ Pipeline._open_case → Reviewer.review
  │                           ▼ ReviewVerdict(confirm/suppress, level)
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
| 1 | 取帧 | APScheduler 每 `SIM_TICK_SECONDS=2s`；或 `POST /stations/{id}/frames`、`POST /detections`、🆕 `POST /stations/{id}/samples/{name}` | `sim.StationSimulator.tick` / `api.ingest_frame` → `FramePacket` | 一帧 + 站点上下文（负荷率、昼夜 phase、`source=camera/upload`） |
| 2 | 边缘推理 | `Pipeline.ingest_frame` → `EdgeNode.infer` → `HybridDetector.detect` | `app/edge.py`、`app/edge_onnx.py` | `EdgeResult`：`detections[]`、`infer_ms`、`model`、`cached` |
| 3 | 帧落库 | `Store.add_frame` | `app/db.py` → `edge_frames` | 逐帧检测记录（控制台"实时事件流"） |
| 4 | 规则判定 | `EventRuleEngine.feed(ctx, detections)` | `app/rules.py` | `RuleDecision`：`open` / `sustain` / `close`（含 hits、平均置信度、持续秒数） |
| 5 | 立案 / 聚合 | `Pipeline._open_case`：`open_case_for` + `recent_same_type` | `app/pipeline.py`、`app/db.py` → `cases`、`case_timeline` | 新工单 `C-XXXXXXXX`；若该站点该事件**仍有未闭环工单**则只累加 `duplicate_count`（`recent_same_type` 用于研判提级） |
| 6 | 二次研判 | `Reviewer.review(ReviewRequest)` | `app/review.py` | `ReviewVerdict`：`confirm`/`suppress`、等级、误报风险、处置建议、工单标题与正文 |
| 7 | 分级推送 | `DispatchService.dispatch(case, verdict)` | `app/ops.py` + `app/taxonomy.py` → `pushes` | 工单 `status=pushed`、`escalation_due_at=now+ESCALATION_SECONDS`；每条推送记通道/接收人/端到端时延 |
| 8 | 接单 | `POST /cases/{id}/ack` | `Pipeline.ack_case` | `status=acked`，时间线 `ack` |
| 9 | 处置回传 | `POST /cases/{id}/handle`（照片必填） | `api.handle_case` → `Pipeline.handle_case` | 构造 `after_frame`（复检帧），时间线 `verify` |
| 10 | 复检核销 | `ReDetectVerifier.verify`（同一检测器复检照片） | `app/ops.py` | `passed`/`score`/`reason`、`remaining[]` |
| 11 | 闭环或回退 | 通过：`status=verified` + `engine.resolve` + `overflow/litter` 站点负荷写回 0.18；不通过：`status=rejected` + 重置升级计时 + 重新推送 | `app/pipeline.py` | 控制台工单详情、指标页核销通过率 |
| 12 | 超时升级 | APScheduler 升级扫描（每 `max(3s, 3×tick)`）→ `sweep_escalations`；或 `POST /cases/{id}/escalate` | `app/pipeline.py` + `taxonomy.next_level` | `P2→P1→P0`、`status=escalated`、按新等级角色重推（最多升 2 次） |

**分支语义**

- **误报抑制**：研判 `decision=suppress` → 工单 `status=suppressed`，不写推送，计入 `suppression_rate`。
- **聚合不刷单**：该站点该事件**仍有未闭环工单**时，重复触发只把 `duplicate_count` 加 1 并写聚合时间线；`AGGREGATE_WINDOW_SECONDS=300s` 的"近期同类计数"（`recent_same_type`）只用于研判提级与理由提示，不是合并的闸门。
- **离线缓存**：`EdgeNode` 离线时帧进 `backlog`（`cached=true`，不上云、不立案）；`flush` 时按顺序回放，补出工单（用测试 `test_edge_offline_caches_then_flushes` 验证）。
- **单帧不写回站点负荷**：`ingest_frame` 只刷新 `last_seen`；站点负荷的唯一写入方是模拟器 tick 与清运核销，避免"检测一帧就把负荷抹平"。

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
| 冷却期 | 关闭后 `EDGE_COOLDOWN_SECONDS=45s` 内重新立案需 `N+2` 帧 | `rules._step` |
| 持续期内 | 只更新 `hit_frames` / `avg_confidence`（保留最近 30 个置信度），不重复建单 | `pipeline._apply_decision` |
| 升级阈值 | `ESCALATION_SECONDS=180s`（文档 30 分钟，演示压缩） | `config.py` |
| 聚合窗口 | `AGGREGATE_WINDOW_SECONDS=300s` | `config.py`（`recent_same_type` 的统计窗口，用于研判提级；合并闸门是"仍有未闭环工单"） |

> 状态机按 **（站点, 事件类型）** 维护：`candidate → active → closed`；核销通过时应用层回调 `engine.resolve()` 主动关闭并进入冷却，避免同一事件立刻重复立案。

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
| litter / mixed_waste / dumping | 窗口内同类 ≥2 次 | 确认，**提级 P1** | 0.15 |
| litter / mixed_waste / dumping | 其余 | 确认 **P2** | 0.15 |

另外：窗口内同类告警 ≥1 次会在研判理由里追加"已聚合到同一工单"；工单正文统一包含 `站点 / 事件 / 证据（命中帧数、平均置信度、持续秒数）/ 研判 / 处置要求 / 核销方式`。

**真实 VLM（`LlmReviewer`，`name` 取 `LLM_MODEL`）**

- 用 `openai.OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=LLM_TIMEOUT)`，`temperature=LLM_TEMPERATURE`（默认 0.2）、`max_tokens=LLM_MAX_TOKENS`（默认 1024），System Prompt 要求**只输出 JSON**（`decision/level/false_positive_risk/reason/suggestion/workorder_title/workorder_body`）；
- 输入简报字段：`event_type/event_name/station/phase/hit_frames/duration_seconds/avg_confidence/station_fill_ratio/recent_same_type_cases`；
- 自动剥离 ```json 代码块；任何异常 → 回退 Mock 并在 `reason` 前加 `LLM 调用失败(Type)，回退规则研判：`；
- `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` **三者齐全**才启用。

**VLM 的三段业务价值（对应申报表“语义聚合 / 等级评定 / 面向不同角色的处置提示语”）**

| 能力 | 实现 | 可见位置 |
| --- | --- | --- |
| 语义聚合（跨类型） | 同站点 300s 内、同事件族、且新事件等级不高于目标时，判定为同一起事件并**并入已有工单**；满溢 + 落地垃圾 → 「站点满溢外溢」 | 工单时间线 `review` / `aggregate`、`verdict.summary` |
| 一句话总结 | VLM 生成 `summary`（站点、事件、帧数、置信度、负荷、桶体、合并关系、建议） | 工单详情、日报、控制台 |
| 分角色提示语 | VLM 生成 `notifications{cleaner,property,grid}`，推送按角色取文案（不再全员同一段） | `/pushes` 的 `body`、小程序待办 |
| 当日总结 | `GET /reports/digest` 汇总当日统计，输出总结 + 问题 + 建议（无 LLM 走规则化） | 控制台「指标 → 今日总结」 |

> 核销侧同步修了三处：①VLM 带事件上下文（`event_type`/`event_name`/`station_name`）；②强制 JSON 输出；③**fail-closed**——模型不可用或输出不可解析时判“转人工复核”，不再因“有照片”自动放行。

### 6.4 自动核销语义（复检照片）

`POST /cases/{id}/handle` 的语义是"**处置后拍照回传，系统用同一边缘检测器复检这张照片**"，不是人工点"完成"：

1. **照片必填**：`photo_base64` 为空 → 400；长度 > 8,000,000 → 413。
2. 构造复检帧 `after_frame`：
   - `simulate_unresolved=false`（正常处置）：`overflow`/`litter` 视为已清运，复检帧 `fill_ratio=0.18`，`forced_events=()`；
   - `simulate_unresolved=true`（演示开关）：保留站点原负荷，并把 `event_type` 作为强制命中注入 → 复检必然"仍检出目标"。
3. `ReDetectVerifier.verify`：把复检帧送进 `HybridDetector`（与检测同一套代码），取 `class_key == event_type` 且 `confidence ≥ SUPPRESS_MIN_CONFIDENCE(0.55)` 的检测为目标残留。
4. **通过**：`passed=true`，`score = 1 - 其他类最高置信度`，`status=verified`、写 `verified_at`、`engine.resolve()` 关闭状态机；`overflow`/`litter` 另把站点负荷写回 0.18 并追加一条满溢采样（烟火/行为类不改负荷）。
5. **不通过**：`passed=false`，`score=目标最高置信度`，`status=rejected`，重置 `escalation_due_at` 并**按原等级重新推送**（回退整改），可继续走升级链路。
6. 已结束工单（`verified`/`closed`/`suppressed`）再次处置 → 409。

> 真实环境把 `DispositionVerifier` 换成"VLM 图文比对前后画面"即可，接口不变（`VerifyRequest` / `VerifyOutcome`）。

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
| 模型 | 单车 CVRPTW（`RoutingIndexManager(n, 1, 0)`，depot 为车库 `DEPOT_LAT/DEPOT_LNG`） |
| 需清运筛选 | `current_fill ≥ 0.6` 或 `eta == 0` 或 `eta ≤ 180 分钟` |
| 距离 | haversine（km），目标函数：**最小化总里程**（arc cost 单位米） |
| 时间维度 | `travel_min = round(km / 12km·h × 60) + 6min（非车库出发加装卸）`；`slack=60`，`horizon=720` |
| 时间窗 | 每个清运点 `[0, min(720, max(60, eta+30))]`（`eta=None` 时按 240 分钟计）；车库发车 `[0,480]`，收车 `[0,720]` |
| 搜索 | `PATH_CHEAPEST_ARC` 初始解 + `GUIDED_LOCAL_SEARCH`，时间上限 **1500ms** |
| 输出 | `stops[]`（`order` 连续编号、到达时间 `eta_minutes`、单段里程 `distance_km`、紧急度 `urgency=current_fill`）、`total_distance_km`、`estimated_minutes = 里程/12×60 + 6×站点数` |
| 基线 | "定时定点、无差别跑遍全部站点"：车库 → 按 `code` 顺序遍历 → 同样 12km/h + 6min/站 |
| 节省 | `saved_minutes = max(基线 - 预计, 0)` |
| 边界 | 无站点需清运 → 空计划 + `note="当前无需清运"`；时间窗无解 → `RuntimeError`（全局 500，不返回假路线） |

---

## 7. 环境变量

全部定义在 `app/config.py: Settings`；示例（PowerShell）：

```powershell
$env:SIM_ENABLED="1"
$env:MODEL_ENABLED="1"
$env:APPRISE_URLS="wecom://KEY,mailto://user:pass@gmail.com"
$env:LLM_BASE_URL="https://api.deepseek.com/v1"
$env:LLM_API_KEY="sk-..."
$env:LLM_MODEL="deepseek-chat"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `HUITONG_DB` | `<demo>/data/huitong.db` | SQLite 文件路径 |
| `INFER_FPS_TARGET` | `12.0` | `/edge/status.target_fps` 与 `/meta`、`/metrics` 的帧率口径（文档目标 ≥10 FPS） |
| `EDGE_CLOSE_MISSES` | `4` | 连续无目标帧数达到即 `close` |
| `EDGE_COOLDOWN_SECONDS` | `45.0` | 事件关闭后的冷却期（冷却内重新立案需 N+2 帧） |
| `EDGE_CONFIRM_FRAMES` | `fire=2,smoke=2,overflow=3,litter=3,mixed_waste=2,dumping=2` | `key=value` 逗号分隔的逐事件确认帧数，只覆盖写出的键 |
| `ESCALATION_SECONDS` | `180.0` | 推送后未处置的升级阈值（文档 30 分钟，演示压缩；`1800` 即还原） |
| `AGGREGATE_WINDOW_SECONDS` | `300.0` | 研判用的"近期同类告警"统计窗口（`recent_same_type`）；同站点同类事件仍有未闭环工单时合并，不受此窗口限制 |
| `SUPPRESS_MIN_CONFIDENCE` | `0.55` | 研判/复检的最低置信度阈值（满溢抑制、残留判定） |
| `SUPPRESS_FIRE_MIN_HITS` | `2` | 高危类误报抑制的命中帧上限：`hit_frames ≤ 该值` 且置信度 <0.75 且持续 <3s → 抑制（`review.py`） |
| `FILL_FORECAST_THRESHOLD` | `0.85` | 满溢阈值（预测与 `dispatch/predictions` 的 `threshold`） |
| `FORECAST_EMA_ALPHA` | `0.4` | EMA 平滑系数 |
| `FORECAST_WINDOW` | `30` | 最小二乘使用的采样窗口长度 |
| `DEPOT_LAT` / `DEPOT_LNG` | `23.4110` / `113.7300` | 清运车库坐标（OR-Tools 起点） |
| `SIM_ENABLED` | `1` | 是否启动 APScheduler 站点模拟器（`0/false/False` 关闭） |
| `SIM_TICK_SECONDS` | `2.0` | 模拟 tick 间隔（同时也是升级扫描的基准） |
| `SIM_FILL_RATE_PER_MIN` | `0.05` | 每站点每分钟负荷增长率（默认从 0.2 到 0.8 约 12 分钟；剧本会直接抬负荷） |
| `SIM_INFER_MS` | `60.0` | 数字孪生每帧 `sleep`，用于模拟端侧推理耗时 |
| `REVIEWER` | `auto` | 研判实现：`mock` 规则 / `agent`（或兼容别名 `ecoscout`）强制用智能体 / `auto` 配了真 LLM 才接 |
| `AGENT_PROVIDER` | `stub` | 智能体 provider：`stub`（本地规则）/ `openai` / `local`（OpenAI 兼容接口） |
| `VLM_VERIFY` | `0` | 核销时是否叠加 VLM 图文核验（复检检测始终开启） |
| `COOLDOWN_MODE` | `ecoscout` | 冷却策略：`graded`（或兼容别名 `ecoscout`，本地分级表）/ `builtin`（单一 `EDGE_COOLDOWN_SECONDS`） |
| `COOLDOWN_SCALE` | `0.05` | 冷却表缩放：0.05 → 垃圾 45s、烟火 4.5s；生产设 1.0 |
| `TRACKER_ENABLED` | `1` | 是否用 IoU 跟踪给检测分配 `track_id` |
| `LLM_VLM_MODEL` | 同 `LLM_MODEL` | VLM 图文核销用的模型（需支持图片输入） |
| `LLM_TEMPERATURE` / `LLM_MAX_TOKENS` | `0.2` / `1024` | 研判智能体的采样参数 |
| `MODEL_ENABLED` | `1` | 是否加载 ONNX 模型（`0` → 纯数字孪生） |
| `DETECTOR_MODE` | `local` | 检测形态：`local` 本进程 ONNX / `http` 调 Ecoscout / `twin` 纯数字孪生 |
| `ECOSCOUT_API` | `http://127.0.0.1:8010` | `http` 模式的 Ecoscout 地址（调 `POST /api/detect/base64`） |
| `ECOSCOUT_API_TIMEOUT` | `2.5` | HTTP 检测超时（秒），超时即降级数字孪生 |
| `ECOSCOUT_PERSIST` | `0` | 调 Ecoscout 时是否让它落库/落图；`0`=只推理，台账只留 demo 一份 |
| `ECOSCOUT_WITH_IMAGE` | `0` | 是否让 Ecoscout 返回并保存绘制结果图（`0` 省带宽） |
| `BIN_COLOR_ENABLED` | `1` | 是否启用桶体颜色分类（ResNet18） |
| `BIN_COLOR_MODEL` | `./model/bin_color_resnet18.pt` | 桶体颜色权重路径 |
| `MODEL_DIR` | `./model` | ONNX 权重目录（Docker 里挂 `/app/model:ro`） |
| `MODEL_FILES` | `Garbage/best.onnx,fire_smoke_p2.onnx` | 逗号分隔、按序集成的模型列表（支持子目录相对路径；缺文件只记 `errors`，不阻断启动） |
| `MODEL_CONF` | `0.35` | 检测置信度阈值 |
| `MODEL_IOU` | `0.45` | NMS 的 IOU 阈值 |
| `APPRISE_URLS` | 空 | 逗号分隔的 Apprise URL；空则只有站内通道 |
| `LLM_BASE_URL` | 空 | OpenAI 兼容接口地址 |
| `LLM_API_KEY` | 空 | API Key |
| `LLM_MODEL` | 空 | 模型名（同时作为研判器 `model` 字段） |
| `LLM_TIMEOUT` | `8.0` | OpenAI 客户端超时（秒），构造 `openai.OpenAI(timeout=...)` 时使用 |
| `RETENTION_HOURS` | `24.0` | `edge_frames` / `fill_samples` 的保留窗口（小时），`0` = 不清理 |
| `RTSP_OPEN_TIMEOUT_MS` | `5000` | RTSP/视频源打开超时（毫秒，FFmpeg 后端），防止死地址阻塞拉流线程 |

**非环境变量（代码固定）**

| 字段 | 值 |
| --- | --- |
| `app_name` | 慧瞳净界 —— 社区垃圾站点智能识别与预警系统 |
| `version` | `0.6.0-demo` |
| `api_prefix` | `/api/v1` |
| `upload_dir` | `<demo>/data/uploads`（挂载在 `/uploads`） |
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

每个剧本返回 `{scenario, title, steps[], case_ids[], detail?}`；`steps` 会同步显示在控制台 toast/抽屉里。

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
| 2:45 | 「指标」→「站点感知」 | 申报指标 ⇄ demo 实测对照；在站点感知页选一张示例画面点「用示例画面检测」，展示真实 ONNX 输出（检测框、置信度、模型文件名） |

> 答辩小贴士：真实模型每帧约 0.8–1s，逐帧演示建议用「示例画面检测」或 `POST /demo/tick?ticks=1` 单步，不要和 2s 模拟器抢帧。

### 8.3 命令行验收

```powershell
python tools/acceptance.py    # 重置 → 6 个剧本 → 断网补传 → 指标，逐行打印
python -m pytest tests -q     # 全量用例（当前 52 个）
```

> 关于"复检"的口径：`tools/acceptance.py` 与 `tests/conftest.py` 都用 Pillow 现场生成合法 PNG 作为处置照片，走真实 ONNX 解码路径；控制台「模拟拍照」生成 480×320 示意照片。复检结论取决于这张照片是否还能被模型检出目标事件——想演示"复检不通过"，勾选「模拟未整改」或上传仍含目标的真实照片。

---

## 9. 分层叠加路线

按"接口先行、最小实现、逐层叠加"完成 P0–P6：

| 阶段 | 内容 | 状态 | 落点 |
| --- | --- | --- | --- |
| P0 | 接口契约 + 数据模型 + 存储骨架 | ✅ | `contracts.py` / `schemas.py` / `db.py` |
| P1 | 最小闭环：一帧 → 检测 → 工单 → 列表 | ✅ | `pipeline.py` |
| P2 | 规则引擎：去抖、状态机、聚合、冷却 | ✅ | `rules.py` |
| P3 | VLM 研判：误报抑制、等级、工单文案 | ✅ | `review.py` |
| P4 | 分级推送 + 处置回传 + 自动核销 + 超时升级 | ✅ | `ops.py` / `pipeline.py` |
| P5 | 满溢预测 + 清运路线 | ✅ | `forecast.py`（OR-Tools） |
| P6 | 控制台、指标对照、断网补传、一键剧本 | ✅ | `console.html` / `sim.py` |
| P7（本轮） | **直接复用开源件与真模型**：Ecoscout ONNX + 解码、OR-Tools、APScheduler、Apprise、ECharts、openai SDK；新增 `/detector`、`/samples`、`/samples/{name}`、`/stations/{id}/samples/{name}`、`/dispatch/series` | ✅ | `edge_onnx.py`、`forecast.py`、`sim.py`、`ops.py`、`review.py`、`console.html` |

**下一步（同一套 Protocol 继续叠加，不动上层）**

1. **接 cam 实时流**：把 `StationSimulator.tick` 换成 RTSP/GB28181 取帧（`FrameSource` 已定义），`ffmpeg` 抽帧 → `FramePacket(source="camera")`；`EdgeNode` 的 fps/backlog 逻辑可直接复用。
2. **VLM 图文核销**：实现新的 `DispositionVerifier`，把处置前后两张图一起送多模态模型比对（现在只是用检测器复检单张照片）。
3. **WebSocket / SSE**：把控制台 2.5s 轮询换成服务端推送；`PushChannel` 再加企业微信/钉钉原生存量实现（Apprise 已覆盖大部分场景）。
4. **Postgres**：`Store` 单类封装了全部 SQL，替换为 Postgres 实现即可；再压 8 站点以上并发与多进程部署。
5. **小程序端**：直接消费 `/tasks?role=` 与 `/cases/{id}/handle` 两个接口；接单/拍照/核销语义已按移动端设计。

---

## 10. 已知边界与口径

1. **真实模型是 FP32 CPU 推理**：`MODEL_FILES` 各 ONNX（默认垃圾检测 + 烟火共两个）共享一份 letterbox 预处理并**并行** `session.run`（实测 ~1.4×，见 `tools/bench_onnx.py`），桶体颜色分类为批量前向，答辩机型实测约 **0.8–1 s/帧**；推理不持全局锁——`EdgeNode` 按站点加锁（同站保序、跨站并行），`Pipeline._lock` 只守规则引擎与台账写入。8 站点 × 2s 的节拍在真模型下受 CPU 核数约束，现场演示请用数字孪生或单张样张检测。申报表的"INT8 量化 / ≥10 FPS"是部署目标，不是本 demo 的实测值；`/edge/status.fps` 是按平均推理耗时折算的**理论上限**，另有 `sample_fps` 反映实际采样率。
2. **数字孪生只用于模拟帧**：`HybridDetector` 仅在"无 `image_b64`"或"有 `forced_events` 剧本注入"时走 `SimulatedDetector`；它按站点负荷率与随机种子生成检测结果，**不评估模型精度**，`/detector` 的 `onnx_loaded`/`loaded`/`models` 与控制台检测引擎徽标会说明当前到底跑的是哪套。
3. **时间被压缩**：`ESCALATION_SECONDS=180s`（文档 30 分钟）、`SIM_TICK_SECONDS=2s`、模拟推理 `SIM_INFER_MS=60ms`；`/meta.demo_config` 与 `doc_note` 会把压缩口径返回给前端。
4. **单进程；鉴权默认关闭**：SQLite WAL + 进程内 `RLock`，适合 8 站点演示。`AUTH_ENABLED=1` 时启用 JWT + Casbin（登录 `/auth/jwt/login`、当前用户 `/auth/me`，见 §4.7），全部业务接口已挂鉴权并按社区/站点做行级过滤；账号侧的刷新令牌、`/users` 管理、站点编辑停用、照片直传、审计台账、通道回执、台账导出与人工满溢校准均已补齐，原生产缺口清单（[`接口说明-正式版.md`](docs/接口说明-正式版.md) §7）已清零。
5. **图片不落盘**：回传照片以 base64 存在 `cases.photo_after` 字段，`data/uploads` 仅作为静态挂载目录；单张上限 8,000,000 字符（超限 413）。
6. **外部通道与 VLM 默认关闭**：不配 `APPRISE_URLS` 就只有站内通道；不配 `LLM_*` 就只有规则化 Mock 研判——这是刻意的降级设计，保证断网答辩也能跑完整链路。
7. **配置项均已接线**：`SUPPRESS_FIRE_MIN_HITS`（研判抑制帧上限）与 `LLM_TIMEOUT`（openai 客户端超时）都在运行路径上生效；原预留的 `PUSH_RETRY_LIMIT` 已移除，避免"配了不生效"。
8. **剧本可重复执行**：同一站点/事件重复触发会被聚合到同一未闭环工单（只累加 `duplicate_count` 并写聚合时间线，**不重复推送**）；需要干净演示态时调用 `POST /demo/reset`。
9. **站点、人员、坐标、剧本步骤均为演示数据**；`data/` 下 SQLite 文件不入库（`.gitignore`）。

---

## 11. 相关文档

- 逐接口请求/响应示例：[`docs/接口说明.md`](docs/接口说明.md)
- **只含真实业务接口的正式版**：[`docs/接口说明-正式版.md`](docs/接口说明-正式版.md)（+ [`docs/openapi.business.json`](docs/openapi.business.json)）
- 五层数据流、模块职责、数据表与设计取舍：[`docs/架构说明.md`](docs/架构说明.md)
- 申报表原文（OCR，未改动）：[`docs/申报表原文.txt`](docs/申报表原文.txt)

