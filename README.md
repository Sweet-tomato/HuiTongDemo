# 慧瞳净界 —— 社区垃圾站点智能识别与预警系统（Demo）

慧瞳净界是面向「挑战杯」的社区垃圾站点演示项目。摄像头画面进入边缘检测器后，系统用连续多帧确认异常，按角色派发工单。工作人员接单并拍照回传，系统复检后核销或退回整改。调度端用各站点的满溢趋势预测清运时间，再用 OR-Tools 规划路线。

## 1. 快速开始

在仓库根目录、已激活的 Python 虚拟环境中执行。CI 和 Docker 镜像使用 Python 3.11。

```sh
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8020
```

打开 [Web 控制台](http://127.0.0.1:8020/) 或 [Swagger 接口文档](http://127.0.0.1:8020/docs)。首次启动会创建 SQLite 库，初始化 `ST-A` 至 `ST-H` 八个站点。默认每两秒生成模拟帧，用规则研判，演示工单流程无需摄像头、服务端模型权重或外部 API 密钥。

**体验一次满溢处置**。在「总览」点击「一键：满溢闭环」，打开生成的工单，先点「接单」，再点「模拟拍照」。在工单时间线查看检测、推送和复检结果。到「清运调度」点击「生成清运路线」，可查看停靠顺序、预计耗时和全站巡回基线。

Windows 可双击 [start.bat](start.bat)。需要脚本安装依赖时，在 PowerShell 执行 `.\start.ps1 -Install`。使用 Docker 可跳过本地 Python 安装，以下精简镜像适合演示，数据卷保存业务库、认证库和直传照片。

```sh
docker build --build-arg INSTALL_TORCH=0 -t huitong-demo .
docker run --rm -p 127.0.0.1:8020:8020 -v huitong-data:/data huitong-demo
```

## 2. 五层架构与代码入口

[FastAPI 入口](app/main.py) 管理服务生命周期，[应用上下文](app/context.py) 装配存储、流水线、模拟器、拉流器和后台调度器。[Pipeline](app/pipeline.py) 将一次送帧串到工单和台账。

| 层 | 职责 | 代码入口 |
| --- | --- | --- |
| 感知层 | 模拟站点、接收上传画面，或按站点从 RTSP / 本地视频取帧 | [模拟器与剧本](app/simulation/sim.py)、[视频流管理](app/perception/rtsp.py)、[HTTP 接口](app/api/api.py) |
| 边缘层 | 本地 ONNX、Ecoscout HTTP 或模拟检测，桶色分类、IoU 跟踪、离线缓存补传 | [检测器选择](app/perception/edge_onnx.py)、[边缘节点](app/perception/edge.py)、[推理与视觉估算](app/perception/) |
| 智能层 | 连续帧确认、冷却、误报抑制、关联工单、分级研判 | [事件规则](app/reasoning/rules.py)、[研判器](app/reasoning/review.py)、[智能体与 VLM 核验](app/reasoning/agent.py) |
| 应用层 | 分级推送、角色待办、接单、照片回传、复检核销和超时升级 | [推送与复检](app/analytics/ops.py)、[流水线](app/pipeline.py)、[Web 控制台](app/templates/console.html) |
| 调度层 | 负荷预测、清运站点筛选、带时间窗的路线规划 | [预测与求解器](app/analytics/forecast.py) |

接口契约和事件分类在 [app/core/](app/core/)，SQLite 表、迁移和种子数据在 [app/storage/](app/storage/)。后端采用单进程运行，规则状态、跟踪器和待补传队列保存在内存中。

## 3. 接入真实画面

| 画面来源 | 接入方式 |
| --- | --- |
| 图片 | 在「站点感知」上传图片，或将 JPG、JPEG、PNG 放入 [samples/](samples/) 后选择样张。仓库只提供样张目录。 |
| RTSP / 本地视频 | 在启动前设置 `FRAME_SOURCE=rtsp`，用 `RTSP_URLS` 指定站点与视频源，如 `ST-A=rtsp://192.168.1.20:554/stream1`。服务启动时打开已配置的站点，通过 `GET /api/v1/streams` 查看取帧、重连和错误信息。 |
| Android | 用手机摄像头向站点送帧，接入步骤见第 9 节。 |

默认 `DETECTOR_MODE=local`。服务端从 `model/Garbage/best.onnx` 和 `model/fire_smoke_p2.onnx` 加载垃圾及烟火模型，可用 `MODEL_DIR`、`MODEL_FILES` 改写。桶色分类另需 PyTorch 和 `model/bin_color_resnet18.pt`。这些服务端权重需自行提供。容器可用只读卷挂载到 `/app/model`，需要桶色分类时用默认构建参数安装 PyTorch。

`DETECTOR_MODE=http` 将图片发给 `ECOSCOUT_API` 指向的 Ecoscout 服务，默认只做推理。`DETECTOR_MODE=twin` 使用模拟检测器。无图帧和剧本注入走模拟检测，本地模型未加载或 HTTP 检测失败也会回退。用 `GET /api/v1/detector` 查看加载状态，用在线送帧响应的 `engine` 判断该帧实际走了 `onnx`、`http`、`twin` 或 `twin(http-degraded)`。

## 4. 接口与联调

业务和演示路由使用 `/api/v1` 前缀。运行中的 `/docs` 和 `/openapi.json` 包含所有操作。前端联调可使用剔除了演示路由和演示字段的 [正式业务接口说明](docs/接口说明-正式版.md) 和 [OpenAPI JSON](docs/openapi.business.json)。

下列路径均省略 `/api/v1`。

### 4.1 采集与检测

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/stations` | 查看站点及负荷 |
| POST | `/stations/{station_id}/frames` | multipart 上传图片，文件字段为 `file` |
| POST | `/detections` | JSON 送帧，传 `station_id` 和 `image_base64`，可附 `phase`、`fill_ratio` |
| GET | `/edge/status` | 查看检测耗时、采样帧率与离线积压 |
| POST | `/stations/{station_id}/fill` | 人工校准负荷并写入预测采样 |

### 4.2 研判与报表

`GET /events` 可查看活跃事件和最近帧，`GET /reviewer` 可查看研判、核销、跟踪和冷却策略。`GET /reports/summary` 提供统计，`GET /reports/digest` 提供当日总结。

### 4.3 派单与处置

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/tasks?role=cleaner` | 获取保洁员待办 |
| GET | `/cases/{case_id}` | 查看研判结果、工单时间线与推送记录 |
| POST | `/cases/{case_id}/ack` | 接单 |
| POST | `/cases/{case_id}/photos` | multipart 直传照片，返回本工单的 `photo_url` |
| POST | `/cases/{case_id}/handle` | 用直传的 `photo_url` 或 `photo_base64` 提交处置照片并复检 |
| POST | `/cases/{case_id}/escalate` | 手动升级并重新推送 |

### 4.4 清运调度

`GET /dispatch/predictions` 返回各站点预计满溢时间。`POST /dispatch/plan` 生成清运路线，`GET /dispatch/plans` 查询历史计划。

### 4.5 演示接口

```sh
curl http://127.0.0.1:8020/api/v1/health
curl -X POST http://127.0.0.1:8020/api/v1/demo/scenario/closed_loop
```

健康检查返回 `status`、`version` 和 `stations` 等字段。剧本返回的 `case_ids` 可用于查询工单详情。`POST /demo/reset` 会清空并重建演示业务数据。

### 4.6 常见响应

工单已结束时再次处置返回 `409`，照片超过接口大小限制返回 `413`，通过 URL 提交其他工单的照片返回 `400`。

### 4.7 认证与授权

默认 `AUTH_ENABLED=0` 适合本机演示，请求以开发管理员身份处理。启用认证时设置 `AUTH_ENABLED=1` 和独立的 `JWT_SECRET` 并重启。`POST /auth/jwt/login` 以表单字段 `username`（邮箱）、`password` 登录。业务请求使用 `Authorization: Bearer <token>`，`GET /auth/me` 返回角色和可见站点。资源权限由 [Casbin 策略](app/security/policy.csv) 控制，服务端按社区和站点过滤数据。

## 5. 一帧如何变成工单

1. 站点收到画面后，检测器输出目标与置信度。规则引擎按站点和事件类型累计命中帧。默认满溢、落地垃圾需连续 3 帧，其余四类需 2 帧。边缘节点离线时，结果进入待补传队列。
2. 达到确认条件后，系统检查有无同站同类的未闭环工单。有则更新重复次数，新工单则进入研判。研判器可确认、抑制或合并相关告警。确认后按角色推送，未处置的工单按 `ESCALATION_SECONDS` 升级，演示默认 180 秒。
3. 接单人拍照回传，系统用同一检测器复检目标。复检通过时标记 `verified`，清运类工单同时更新站点负荷；仍检出目标时标记 `rejected` 并重新推送。配置 `VLM_VERIFY=1` 且真实 provider 可用时，复检通过后再用视觉模型核验处置照片。

## 6. 事件规则与清运算法

### 6.1 默认事件等级与路由

| 事件 | key | 默认等级 | 处置角色 | 推送时限目标 | 通道 |
| --- | --- | --- | --- | --- | --- |
| 火情 | `fire` | P0 紧急 | 物业 + 网格员 | ≤5s | `inapp`（配置 `APPRISE_URLS` 后 + `apprise`） |
| 烟雾 | `smoke` | P0 紧急 | 物业 + 网格员 | ≤5s | 同上 |
| 垃圾桶满溢 | `overflow` | P1 高 | 保洁员 | ≤3s | `inapp` |
| 落地垃圾 | `litter` | P2 中 | 保洁员 | ≤3s | `inapp` |
| 混投错投 | `mixed_waste` | P2 中 | 社区网格员 | ≤3s | `inapp` |
| 人员违规投放 | `dumping` | P2 中 | 社区网格员 | ≤3s | `inapp` |

### 6.2 规则研判

默认的 `MockVlmReviewer` 可离线演示。下面是默认配置下的判定规则，同一站点的近期相关告警还可触发跨类型合并。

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

### 6.3 满溢预测与清运路线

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
| 模型 | 带到站时间窗的单车路线规划。起终点为车库（`DEPOT_LAT`、`DEPOT_LNG`） |
| 需清运筛选 | `current_fill ≥ 0.6` 或 `eta == 0` 或 `eta ≤ 180 分钟` |
| 距离 | haversine（km），目标函数：**最小化总里程**（arc cost 单位米） |
| 行程时间 | 按 12 km/h 换算行驶分钟数，每个清运站点另计 6 分钟装卸。规划时域为 720 分钟 |
| 时间窗 | 每个清运点 `[0, min(720, max(60, eta+30))]`（`eta=None` 时按 240 分钟计）；车库发车 `[0,480]`，收车 `[0,720]` |
| 搜索 | `PATH_CHEAPEST_ARC` 初始解 + `GUIDED_LOCAL_SEARCH`，时间上限 **1500ms** |
| 输出 | `stops[]`（`order` 连续编号、到达时间 `eta_minutes`、单段里程 `distance_km`、紧急度 `urgency=current_fill`）、`total_distance_km`、`estimated_minutes = 里程/12×60 + 6×站点数` |
| 基线 | "定时定点、无差别跑遍全部站点"：车库 → 按 `code` 顺序遍历 → 同样 12km/h + 6min/站 |
| 节省 | `saved_minutes = max(基线 - 预计, 0)` |
| 边界 | 无站点需清运 → 空计划 + `note="当前无需清运"`；时间窗无解 → `RuntimeError`（全局 500，不返回假路线） |

## 7. 常用配置

在启动服务的终端设置环境变量，再启动或重启进程。应用通过 `os.environ` 读取配置。[配置示例](.env.example) 按功能列出变量，[Settings](app/core/config.py) 给出了实际默认值。

| 目的 | 设置与效果 |
| --- | --- |
| 手动送帧 | 在默认 `FRAME_SOURCE=sim` 下设 `SIM_ENABLED=0`。后台模拟与定时扫描均停止，可通过 `/demo/tick` 单步推进。 |
| 视觉估算负荷 | `FILL_SOURCE=vision` 按溢出与桶框、桶边落地垃圾等证据更新负荷。`fusion` 在模拟负荷上融合足够可信的视觉估算。仅检出桶时保留原值。 |
| 设置冷却 | 默认 `COOLDOWN_MODE=graded`、`COOLDOWN_SCALE=0.05`，垃圾类冷却 45 秒，烟火类 4.5 秒。`builtin` 使用统一的 `EDGE_COOLDOWN_SECONDS`。 |
| 接入大模型 | 设置 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL`。通过 `AGENT_PROVIDER=openai` 启用 OpenAI 兼容的智能体，图文核验使用支持图片的 `LLM_VLM_MODEL`。 |
| 外部通知 | `APPRISE_URLS` 可配置多个 Apprise 通道。默认只记站内推送，配置后高危告警可同时外发。 |
| 持久化 | `HUITONG_DB`、`AUTH_DB` 和 `UPLOAD_DIR` 分别控制业务库、认证库和直传照片目录。`RETENTION_HOURS` 默认 24，控制逐帧记录、负荷采样及审计日志的保留窗口。 |

## 8. 演示剧本与验证

| 剧本名 | 可观察结果 |
| --- | --- |
| `closed_loop` | ST-A 抬升负荷、产生满溢工单，随后可接单、拍照核销 |
| `fire_alert` | ST-B 明火告警，P0 推送至物业和网格员 |
| `false_positive` | ST-C 的低置信度烟雾被抑制 |
| `mixed_waste` | ST-D 混投告警派给社区网格员 |
| `unresolved` | 模拟未整改，复检失败后退回并再次提醒 |
| `dispatch` | 根据当前负荷生成清运计划 |

在仓库根目录运行与 [CI](.github/workflows/ci.yml) 对应的检查。测试使用临时数据库，部分模型与视觉用例会按本地权重和样张的可用性跳过。

```sh
python -m compileall -q app tools tests
python tools/check_requirements.py
python -m pytest -q tests
python tools/check_business_doc.py
```

接口文档校验优先读取已运行服务的 OpenAPI，服务未启动时从应用对象生成。

## 9. Android 监控节点

用 Android Studio 打开 [mobile/android](mobile/android/)，使用 JDK 17、Android SDK 34，在 Android 8.1（API 27）及以上设备运行。用 USB 连接手机，开启并授权 USB 调试。按第 1 节在电脑上启动后端，再在电脑上执行 `adb reverse tcp:8020 tcp:8020`，将手机的 8020 端口转发到电脑的回环端口。

将 [MainActivity](mobile/android/app/src/main/java/com/example/garbage/mobile/MainActivity.java) 中的 `BASE_URL` 设为 `http://127.0.0.1:8020/api/v1`，`STATION_ID` 设为已注册站点（例如 `ST-A`），然后构建并运行应用。

授权摄像头后，Camera2 采集 JPEG，程序每两秒把最新画面发往 `POST /api/v1/detections`。[客户端](mobile/android/app/src/main/java/com/example/garbage/mobile/HuitongClient.java) 也封装了登录、待办、接单和处置接口。当前监控入口直接开始送帧，启用后端认证时需先调用登录方法。

Android 工程包含 INT8 ONNX 权重、[端侧检测器](mobile/android/app/src/main/java/com/example/garbage/mobile/YoloDetector.java) 和 [检测框聚类](mobile/android/app/src/main/java/com/example/garbage/mobile/BoxCluster.java)。当前送帧循环上传图片，由服务端检测并立案。将端侧检测框纳入工单判断的改动保存在[服务端补丁草案](mobile/server_edge_detections.patch)中。

## 10. 演示边界与参考资料

站点、负荷和剧本是演示数据。评估真实模型时，可上传有标注的现场画面，并核对每帧返回的 `engine`。`/edge/status` 中的 `fps` 按推理耗时估算处理能力，`sample_fps` 记录实际采样节奏。

- [架构说明](docs/架构说明.md)记录五层数据流和设计取舍。
- [设计决策说明](docs/设计决策说明.md)记录实现约束与测试背景。
- [贡献指南](CONTRIBUTING.md)说明分支、提交和 PR 流程。
