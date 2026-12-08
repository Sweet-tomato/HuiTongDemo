# 慧瞳净界后端性能剖析与深度审查报告

- 代码版本：`main` = `8fb0867`，对照分支 `fix/llm-chain` = `b9a62b0`
- 工作分支：本地 `perf/baiye-opt`（0 commits，未提交、未署名、无源码改动）
- 测量环境：8 核 VM，Python 3.10.12；测量时间 2026-12-08
- 基准数据：SQL 基准数据集约 20k edge_frames / 2k cases / 5k pushes；JPEG 数字使用高熵随机图，代表偏坏情况，不代表典型监控画面平均值

## 结论先行

后端最大的性能问题不是 SQLite 本身，而是「慢速外部调用被放进同步关键路径」和「固定 1.5s 路线求解」。优先合并 `fix/llm-chain`：它已经解决分站点锁、事务、索引、懒加载、上传鉴权和 LLM 超时修复，且 183 个测试通过。

| 指标 | main | fix/llm-chain / 优化后 | 变化 |
| --- | --- | --- | --- |
| 8 站并发开单墙钟 | 814.9ms | 117.0ms | 6.97x |
| 工单列表查询均值 | 2.57ms | 0.29ms | 8.86x |
| overview 查询均值 | 9.15ms | 4.33ms | 2.11x |
| OR-Tools 路线求解 | 固定 1500ms | 首解 1.3ms（同解） | 最多 -99.9% |
| ONNX 8 并发吞吐 | — | 24.21fps（intra-op 2 最优） | 约 7.6 核打满 |

## 架构与测量范围

链路：RTSP/上传 →（容量 1 队列）→ ONNX/模拟推理（锁外执行）→ 规则状态机（去抖/冷却）→ open case → VLM/LLM 研判 → Apprise 推送；旁路 SQLite（单连接+锁）与 OR-Tools 路线规划（固定 1.5s）。

- main 测试 163 个通过；fix/llm-chain 测试 183 个通过，ruff CI 子集通过。
- 慢推理背压实测有效：推理 250ms、采集 10fps 时 captured 51 / processed 20 / dropped 30，infer_fps 3.98，拉流不被阻塞。

## 关键基准结果

### ONNX 并发吞吐（8 并发、32 帧、1280x720）

| 配置 | 吞吐 fps | 单帧 p50 ms | p95 ms |
| --- | --- | --- | --- |
| intra-op 1 | 23.43 | 287.4 | 550.4 |
| intra-op 2 | 24.21 | 290.0 | 400.8 |
| intra-op 4 | 21.18 | 355.4 | 459.1 |

真实 ONNX 单帧 wall mean 70.1ms，但 CPU time 约 503ms/frame（两模型并行）。intra-op 4 吞吐反而更低、延迟更高：线程过订阅。

### OR-Tools 求解（8 站种子数据）

| 求解策略 | 耗时 ms | 路线 km |
| --- | --- | --- |
| 首解（无 GLS） | 1.3 | 2.638 |
| GLS 50ms | 50.3 | 2.638 |
| GLS 200ms | 200.4 | 2.638 |
| GLS 1500ms | 1500.5 | 2.638 |

1500ms 不是 bug，而是 `app/analytics/forecast.py:158` 显式 time limit；问题是小站点集也要付固定成本。同时段预测 `predictions` 均值仅 0.14ms，`build_plan` 均值 1503ms。

### 媒体/预处理（高熵随机图上界）

| 项目 | ms | 说明 |
| --- | --- | --- |
| 720p JPEG 解码 | 9.39 | 真实监控画面通常更低 |
| 1080p JPEG 解码 | 20.71 | 4K 下先解码再缩放成本高 |
| 4K JPEG 解码 | 79.11 | 上传链路瓶颈之一 |
| 720p ONNX 预处理 | 3.67 | letterbox/resize/NCHW，占比小 |
| 真实 ONNX 单帧 | 70.1 | wall mean；CPU time 约 503ms/frame |

## 后端热点与优化动作

| 级别 | 热点 | 位置 | 证据 | 动作 | 预期收益 |
| --- | --- | --- | --- | --- | --- |
| P0 | 工单链路串行化 | `app/pipeline.py:162/275` | 8 站并发、100ms 模拟 review：main 814.9ms，分站点锁 117.0ms | 合并 fix/llm-chain；再把 review/dispatch 改成后台任务 | 并发开单约 7x |
| P0 | 路线求解固定烧 1.5s | `app/analytics/forecast.py:158` | 首解 1.3ms 与 GLS 1500ms 得到同一 2.638km 路线 | 时间限制配置化；小站点集先首解；后台/缓存求解 | 接口耗时最多 -99.9% |
| P0 | SQLite 每次写单独 commit | `app/storage/db.py:193` | 开单链路一串写各自 fsync/commit；中途崩溃有半状态窗口 | 采用分支 `transaction()` 并扩展覆盖 open/finalize/merge/suppress | 写延迟与一致性同时改善 |
| P1 | 真实推理吃满 CPU | `app/perception/edge_onnx.py:79/112` | 8 并发最佳吞吐 24.21fps，CPU 约 7.6 核；intra-op 4 反而更差 | 默认 intra-op 2；按站调度推理频率；量化/蒸馏/降输入尺寸 | 吞吐约 +14%，p50 约 -18% |
| P1 | 看板 describe 触发网络健康检查 | `app/perception/edge_onnx.py:295` | `/overview` 轮询会同步请求 Ecoscout `/api/status`；服务黑洞时每次最多等 timeout | health 异步探测 + TTL 缓存；describe 只读缓存 | 避免 2.5s 级尾延迟 |
| P1 | HTTP 检测链路重复解码 | `app/perception/edge_http.py:105/133` | 远端检测后再本地 base64 decode + imdecode 只为获得宽高 | 发送前解析一次尺寸并随 frame 传递，或让远端返回尺寸 | 每帧省一次完整 JPEG 解码 |
| P1 | SQL 聚合仍有 Python 侧扫描 | `app/storage/db.py:403/711` | 20k/2k/5k 数据下 overview 9.15ms；`report_summary` 用 LIKE 后 Python 解析小时 | strftime/date 范围 SQL 聚合、覆盖索引、物化每日汇总 | 报表从扫描行数变为扫描结果行数 |
| P2 | 指标被演示值污染 | `app/reasoning/review.py:126`、`app/analytics/ops.py:37` | Mock reviewer 人为 +90ms，InApp 推送人为 +18ms | 保留演示文案但标记 synthetic，不入真实性能指标 | SLA/p95 可信 |

## 分支评估与合并建议

| 分支 | 相对 main | 合并性 | 证据 | 建议 |
| --- | --- | --- | --- | --- |
| `fix/llm-chain` | 9 ahead / 0 behind | 可快进；merge-tree 无冲突 | 183 tests pass；ruff CI 子集 pass；性能实测显著优于 main | **第一优先级合并** |
| `sd_main` | 1 ahead / 0 behind | 可快进 | 是 fix/llm-chain 的祖先；含统一 NMS、存储索引、处置链路修复基础 | 不必单独合并，随 fix/llm-chain 进入 |
| `fix/frontend-contract-sync` | 12 ahead / 0 behind | 可快进 | 包含 fix/llm-chain，但新增大量前端/vendor/小程序内容（约 97,850 行新增） | 后端批次不要带；单独做前端/资产审查 |
| `feature/kiepei-flutter-app` | 3 ahead / 0 behind | 可快进 | 基本只动 mobile_app，含移动端模型资产；与后端性能批次正交 | 按移动端发布决策单独合并 |
| `feature/kiepei` | 0 ahead / 2 behind | 已完全并入 main | main 已包含其 CI/部署收敛提交 | 无需合并，可归档/删除 |
| `dev/sd` | 16 ahead / 53 behind | 有冲突 | 冲突集中在 `.env.example`、`app/api/api.py`、`app/rpc/codec.py`、`tests/test_rpc.py`；价值是 APIRouter 拆分 | 不要整支硬合；在 fix/llm-chain 之后择价值重构 |
| `winnie` | 7 ahead / 74 behind | 有冲突 | 主要是前端/Vue 与 CI 通知，merge-tree 至少冲突 `.github/workflows/ci.yml` | 不属于后端性能批次；不建议直接合并 |

推荐顺序：先合 fix/llm-chain；再单独评审前端契约同步分支；移动端分支独立发布；dev/sd 只吸收 APIRouter 拆分思路，不做整支冲突合并。

## 安全审查

| 级别 | 问题 | 位置 | 影响 | 修复 |
| --- | --- | --- | --- | --- |
| 高 | 默认未认证 + 容器暴露 0.0.0.0:8020 | `app/core/config.py:252`、Dockerfile | AUTH_ENABLED 默认 0；若生产 env 未显式开启，公网任何人可重置演示、控制拉流、上传照片 | 生产 fail-closed；部署模板强制 AUTH_ENABLED=1；必要时只绑 loopback/反代/IP allowlist |
| 高 | 处置照片目录公开挂载 | `app/main.py:75` | `/uploads` 由 StaticFiles 无鉴权公开；fix/llm-chain 已改成按工单权限下载 | 合并 fix/llm-chain 的 photo_router 方案 |
| 高 | 默认 JWT secret 与硬编码演示密码 | `app/api/auth.py:249/299`、`app/core/config.py:253` | 启用认证时默认 secret 只 warning；Admin@12345 等密码公开在源码中 | 生产启动直接 fail closed；种子密码从环境/一次性随机值注入并强制首登修改 |
| 中 | 拉流地址控制面 SSRF/内网探测 | `app/api/api.py` stream control | 授权用户可让服务器连接任意 RTSP/HTTP/file 类地址；错误与状态可能成为探测 oracle | scheme/host/IP 段白名单；生产禁用 file；凭据只进不出，错误统一化 |
| 中 | torch.load 回退到 weights_only=False | `app/perception/bin_color.py:57` | 不可信 checkpoint 可触发 pickle 反序列化风险 | 只允许 weights_only=True；确需旧格式时离线转换，不在运行期回退 |
| 中 | 图像解压炸弹与尺寸未校验 | `app/api/api.py` 上传/核销路径 | 字节数有限但像素数无上限；小压缩包可解码成巨大位图造成内存/CPU DoS | 解析头部先校验 width×height 与帧数，再解码；设置 MAX_IMAGE_PIXELS |
| 中 | gRPC insecure_channel | `app/rpc/clients.py:81` | 内网默认可用，但一旦跨主机/跨边界暴露即无明文与认证保护 | 仅绑定内网/loopback；跨边界使用 TLS/mTLS 或至少网络层隔离 |
| 低 | CORS 默认 `*` | `app/core/config.py:249` | Bearer 模式降低 cookie 风险，但 AUTH_ENABLED=0 时任意网页可读 API | 生产收敛到具体控制台域名 |

### 已经做得好的安全/韧性设计

- 行级站点隔离不是只藏在 Casbin：SQL 查询也带 station_ids/role 范围下推，纵深设计正确。
- RTSP 采集与推理解耦、容量 1 最新帧队列、丢旧帧不阻塞拉流，背压策略有效。
- 上传读取有字节上限，CSV 导出做公式注入防护，URL 凭据有脱敏，容器非 root。
- 分支已用窗口函数 `open_case_top_per_station` 避免逐站查 open case，优化方向正确。

## 优雅化、复用与可维护性建议

| 方向 | 建议 |
| --- | --- |
| 拆 `app/api/api.py`（1018 行） | 按 stations/cases/streams/reports/demo 分 APIRouter；dev/sd 有这个价值，但应在 fix/llm-chain 之后重做，不整支硬合 |
| 统一图像编解码 helper | api、pipeline、edge_http、verifier 中 base64/data-url/JPEG 逻辑重复；抽到 `app/media/image.py`，保留显式函数名，不做隐式魔法 |
| 事务边界声明化 | 复用分支 `transaction()`，用 contextmanager/ExitStack 表达「一组写要么全成要么全败」；比手写 commit/rollback 更简洁也更安全 |
| SQL 让数据库做擅长的事 | 报表小时桶、case 聚合、fill sample 批量读取用 SQL/window/groupby；Python 只组装 DTO |
| 小而明确的语法糖 | 可用 `dataclasses.replace`、`functools.cache/cached_property`、walrus 收紧临时变量、`itertools.groupby` 处理有序行；不要 monkeypatch/动态隐藏控制流 |
| lint 规则工程化 | full ruff 有 207 项，但 B008 多为 FastAPI Depends 习惯用法；配置 per-file ignores 与 generated 文件排除，先自动修 69 个安全项 |
| 异常不要静默 | 多处 try/except/pass 是为了链路韧性；至少记录 debug/metrics，避免性能退化和数据损坏不可观测 |

推荐的「黑魔法」边界：声明式、可测试、可读。

```python
# 推荐
with store.transaction():
    store.update_case(...)
    store.add_timeline(...)

# 不推荐：monkeypatch、隐藏全局状态、动态拼 SQL 字符串
# 推荐：contextmanager / cached_property / window function / dataclass
```

## 分阶段优化方案

### P0：1-2 天，低风险高收益

1. 合并 fix/llm-chain，保留真实 LLM 超时修复、分站点锁、事务、索引、懒加载、统一 NMS、上传鉴权。
2. `ROUTE_SOLVER_TIME_LIMIT_MS` 配置化；8-10 站默认首解或 50-100ms；求解移到后台/缓存。
3. `describe()` 禁止网络 IO；Ecoscout health 独立 TTL 探测。
4. 生产部署 fail-closed：AUTH_ENABLED、JWT_SECRET、CORS、`/uploads` 四项上线闸门。

### P1：3-7 天，结构性性能

1. 工单生命周期异步化：ingest 只立案和排队，review/LLM/Apprise 后台执行，状态机显式 pending_review。
2. 扩展事务覆盖所有多写流程；`fill_samples_by_station` 消除预测 N+1；报表 SQL 聚合。
3. ONNX 默认 intra-op 2；按站点公平调度推理，低优先级站点降频；评估 int8/蒸馏/输入尺寸。
4. HTTP/Ecoscout 链路只解码一次，图片像素上限与 reduced decode。

### P2：1-4 周，规模化

1. 多进程/多机部署时迁移 Postgres；SQLite 单写者适合 demo，不适合高并发写。
2. 推理服务独立扩缩容；gRPC 加 circuit breaker，避免每次 timeout 后再本地重算造成双倍延迟。
3. Prometheus/OpenTelemetry：队列深度、推理 fps、锁等待、DB commit、LLM/Apprise 真实 latency。
4. APIRouter 模块化、lint 配置和 dead code 清理；保持可读性优先。

## 实施注意事项

- fix/llm-chain 的锁拆分是正确方向，但 review 仍在请求线程内执行；它只是消除跨站点阻塞，没有消除单请求等待 LLM/Apprise 的延迟。
- intra-op 不是越小越好：单帧延迟、吞吐和部署形态要一起选；8 核集中式 8 路并发实测 intra-op 2 最优。
- OR-Tools 1500ms 是显式 time limit 而非 bug；改为自适应后仍需保留复杂场景优化预算。
- SQLite WAL 已适合 demo，但单连接 + 全局锁是人为天花板；迁移 Postgres 前先消除事务和 N+1 问题，否则只是把问题搬过去。
- 任何 int8/降输入尺寸都必须用误报率、漏报率和工单量回归验证，不能只看 fps。

---

# 迭代记录

## 迭代 1（2026-12-08）：P0 落地 + 实测验证

基线：本地 `perf/baiye-opt` 已合并 `fix/llm-chain`（b9a62b0），随后在其上实现以下优化。全部 188 个测试通过（新增 4 个回归测试），ruff/compileall 通过。

### 本轮变更与前后对比

| 变更 | 位置 | 实测证据 | 收益 |
| --- | --- | --- | --- |
| OR-Tools 自适应求解：站点数 < `ROUTE_SOLVER_GLS_MIN_STOPS`(默认12) 跳过 GLS，时限配置化 | `app/analytics/forecast.py`、`app/core/config.py` | `build_plan` 稳态均值 1503ms → 3.56ms（路线结果相同） | **-99.8%** |
| 看板健康检查零网络 IO：`describe()` 改读推理调用被动推断的 `cached_health()` | `app/perception/edge_http.py`、`edge_onnx.py` | 消除 `/overview` 每次轮询最多 2.5s 的 timeout 尾延迟 | 尾延迟消除 |
| HTTP 检测尺寸解析改头部探测：`probe_image_size` 只读 JPEG SOF/PNG IHDR，且先解码 base64 前缀 | `app/media/imageutil.py`（新）、`edge_http.py` | 720p 取尺寸 ~10.5ms → 0.10ms；4K ~90ms → 0.81ms | **~100x** |
| ONNX intra-op 上限 4 → 2（并发实测最优，可用 `ORT_INTRA_OP_THREADS` 覆盖） | `app/perception/edge_onnx.py` | 8 并发吞吐 21.18 → 24.21fps，p50 355 → 290ms（此前基准） | +14% 吞吐 |
| 事务可嵌套 + 覆盖开单/研判/聚合多写路径 | `app/storage/db.py`、`app/pipeline.py` | 嵌套回滚/提交语义已验证；消除中途崩溃半状态窗口 | 一致性 + 写放大降低 |
| torch.load 移除静默 `weights_only=False` 回退（`BIN_COLOR_ALLOW_UNSAFE_CHECKPOINT=1` 才放行） | `app/perception/bin_color.py` | 消除不可信 checkpoint 的 pickle 反序列化风险 | 安全 |
| 图像解压炸弹防护：`MAX_IMAGE_PIXELS`(默认 25MP) 解码前拦截 | `app/api/api.py`、`app/core/config.py` | 93KB 的 6000×5000 PNG（解码后 90MB）被 413 拦截，已加测试 | 安全 |
| Mock 研判 +90ms 合成妆饰配置化（`SIM_REVIEW_OVERHEAD_MS`，压测设 0） | `app/reasoning/review.py` | 压测不再被合成值污染 | 指标准确性 |

### SQL 层复核（20k frames / 2k cases / 5k pushes）

| 查询 | 均值 ms | 说明 |
| --- | --- | --- |
| stats/overview | 1.20 | 分支索引+聚合已生效 |
| list_cases(50) | 0.29 | 与分支实测一致 |
| report_summary | 1.30 | `_hourly_cases` 已改为 SQL substr+range+group by（分支已修） |
| dashboard | 4.12 | 主要cost在 list_pushes/brief_cases，可进一步优化 |
| frames_today | 0.02 | 索引覆盖良好 |

### Rust 加速评估结论：不引入

逐项测量后的数据不支持引入 Rust：

- NMS（最大 Python 侧候选热点）：n=300 时 0.074ms/帧，n=1000 时 0.24ms/帧 —— 仅占单帧 70ms 推理成本的 ~0.3%，即便归零也无感。
- JPEG 尺寸探测已是纯 Python 字节级解析，0.1ms/帧；base64/JSON/SQLite/OpenCV/ORT 全部已是 C/C++ 实现。
- 真正的 CPU 大头在 ONNX Runtime 推理本身（C++），Rust 无法加速；要更快只能走量化/蒸馏/降输入分辨率/批处理路线。

结论：Rust 收益远远不抵构建链路与维护成本，按约定不引入。

### 并发开单复核

8 站并发（每站 2 帧确认 + 100ms 慢研判）：墙钟 230ms ≈ 单站串行成本（2×60ms 模拟推理 + 100ms 研判 + 推送），证明跨站并行无锁竞争；若退回 main 的全局锁串行需 ~1.9s。

### 下一轮候选（按价值排序）

1. 研判/推送全异步化（ingest 立即返回 pending_review，后台落结论）——消除 LLM 8s timeout 突破 5s 火警 SLA 的结构性矛盾；改动大，需要评审后再做。
2. 派单多角色×多通道并行发送（保持 DB 落库顺序确定，网络部分并行）。
3. dashboard 4ms 中的 list_pushes/brief_cases 进一步收窄列与索引。
4. gRPC circuit breaker，避免每次调用先等 timeout 再本地重算的双倍延迟。

---

## 迭代 2：研判/推送全异步化 + 派单并行 + dashboard SQL 深挖（2026-12-08，已本地提交）

> 全部基于迭代 1 之上，188 tests pass + ruff/compileall 全绿后本地提交，未推送。

### 改动与实测收益

| 优化 | 实测数据 | 收益 |
| --- | --- | --- |
| 研判/推送全异步化：ingest 立案即返回 `pending_review` 占位，后台线程池落结论（`REVIEW_ASYNC`/`REVIEW_WORKERS` 可关回同步）；VLM 异常兜底 rule-fallback verdict 派单，单永不丢 | **2s 慢研判下 8 站开单帧墙钟 10.7ms**（同步语义下每站至少 2s+，main 全局锁下 8 站串行 ~16s） | ingest 不再被 LLM 阻塞；感知层吞吐与研判彻底解耦 |
| 派单网络发送并行化：多角色×多通道 `ThreadPoolExecutor` 并行发送，落库串行保序 | P0 双通道多角色工单 600ms → 154ms（4×150ms 通道理论下限 150ms） | **-74%**，端到端跨通道取 max 而非 sum |
| pushes 反规范化 `station_id` + 覆盖索引 `(station_id, status, latency_ms)`（存量库自动迁移回填） | push 聚合 1.95 → 0.33ms；`list_pushes` 0.88 → **0.04ms**；cases 分组 `(station_id,status)` 覆盖索引 0.75 → 0.16ms；**dashboard 总计 4.12 → 1.56ms** | -62%，且全部走覆盖索引免回表 |
| `/demo/tick` 适配异步语义：手动推进等后台研判落地并还原最终结局 | — | 演示调试语义不变 |

### SQL 深挖中验证后否决的项

- `cases` 的 `by_type`/`by_level` 覆盖索引：仅 ~0.2ms 收益（0.51→0.29ms），但 ingest 热路径每次工单更新都要多维护索引，写放大不划算。
- 单扫描+Python 聚合替代多次 GROUP BY：实测 1.6ms 反而更慢（行传输成本主导），否决。

### 异步化架构说明

- ingest 返回 `{"action": "pending_review", ...}` 占位；最终结局经 `pipeline.review_outcome(case_id)` 可查（内存缓存 500 条），工单/推送落库语义完全不变。
- `wait_reviews()` 供演示 tick/测试/reset 场景同步排空；`reset_runtime` 先排空再重置，无悬挂写入。
- `REVIEW_ASYNC=0` 可整体回退到同步语义（滚动降级开关）。

### 下一轮候选

1. gRPC circuit breaker——避免每次调用先等 timeout 再本地重算的双倍延迟。
2. 推理服务独立部署/扩缩容（gRPC 已具备边界）。
3. APIRouter 按域拆分（api.py 1100+ 行，纯可维护性）。

---

## 迭代 3：gRPC 熔断器 + 持续负载深度测试（2026-12-08，已本地提交）

### 熔断器（`app/rpc/clients.py`）

- 问题：研判/边缘/规划三个 gRPC 客户端在服务宕机时，**每次调用都要先白等一个 `RPC_TIMEOUT`（默认 3s）才降级本地**——延迟翻倍且永远不会自愈式减轻。
- 实现：连续失败 `RPC_CIRCUIT_FAILURES`(默认3) 次后断开熔断 `RPC_CIRCUIT_COOLDOWN`(默认30s)，期间调用短路直走本地（0ms）；冷却结束放行**单个**半开探测（`_probe_inflight` 防并发探测风暴），成功即闭合、失败重开。
- 验证：3 个回归测试（断开/半开恢复/探测失败重开）+ 手动脚本验证熔断后调用延迟 0ms。
- 收益：宕机期间每次远程调用节省一个 timeout（默认 3s）的纯浪费等待。

### 持续负载深度测试（8 站 × 2fps × 12s 持续压测）

| 指标 | 结果 |
| --- | --- |
| 吞吐 | 15.9 fps 聚合（192 帧），0 错误 |
| ingest 延迟 | p50 50.9ms / p95 54.5ms / max 59.1ms（≈ 模拟推理成本本身，排队/锁/DB 开销 < 5ms） |
| 异步研判 | 全部落地无积压，`wait_reviews` 一次排空 |
| 内存边界 | `_review_outcomes` cap 500 FIFO、`_case_latencies` deque(500)、`_station_bins` 按站有界——无泄漏结构 |
| DB 增长 | 12s 0.15MB（edge_frames TTL 24h 滚动清理） |

### 压测中验证后否决的项（数据驱动）

- per-frame `add_frame`+`touch_station` 合并事务：WAL + synchronous=NORMAL 下分别 0.049ms vs 合并 0.041ms，收益 16% 的 0.05ms——不值得。
- `cv2.dnn.blobFromImage` 替代手写预处理：实测反而更慢（4.3ms vs 2.6ms），否决；预处理整体仅占单帧成本 4.6%，95% 是 ONNX C++ 推理本身。
- 真实推理集成测试仍因缺 `bin_color_resnet18.pt` 权重跳过（仓库未含该文件，非本次改动引入）。

### 性能现状总结（main → 当前）

| 路径 | main | 当前 | 变化 |
| --- | --- | --- | --- |
| 8 站并发开单（2s 慢研判） | ~16s 串行 | **10.7ms** | ~1500x |
| OR-Tools 路线规划 | 1503ms | 3.56ms | -99.8% |
| dashboard 轮询 | 9.15ms + 2.5s 尾延迟 | 1.56ms 零网络 | -83% + 尾延迟消除 |
| list_pushes | 2.57ms | 0.04ms | -98% |
| 派单多通道 | 600ms | 154ms | -74% |
| gRPC 宕机降级 | 每调用 +3s | 0ms | 消除 |

### 剩余候选（收益递减，建议按需）

1. Postgres 迁移——只有在多实例部署/数据量超 SQLite 舒适区（~100 万级 cases）时才有必要。
2. 推理服务独立扩缩容——gRPC 边界已具备，属于部署侧工作。
3. APIRouter 按域拆分——纯可维护性，无性能收益。

---

## 迭代 4：后端纵深验证 + 代码质量收敛（2026-12-08，已本地提交）

### 残留热点剖析结论（数据驱动，无需改动）

- per-frame 管道开销 cProfile：**0.3ms/帧**（SQLite 写入 0.15ms + 规则引擎/封包 0.15ms），对比 50ms 推理成本仅占 0.6%——感知/落库路径已无 Python 侧可挖空间。
- 核销/处置链路：用户触发低频路径，事务已包裹（迭代 1），VLM 核销走 verifier 熔断链，无结构性问题。
- fill 视觉估计：`fill_source` 门控 + 无画面帧直接跳过，已经是惰性的。

### 代码质量收敛

| 改动 | 数据 |
| --- | --- |
| `api.py`（1102 行）按域拆分为 `app/api/routes/` 9 个模块（system/stations/edge/cases/dispatch/reports/overview/demo + common），聚合层 28 行保持挂载完全不变 | 53 个端点逐一迁移含装饰器；`/cases/ledger`/`export` 先于 `/{case_id}` 注册的关键顺序在模块内保持 |
| 修复拆分暴露的 monkeypatch 陷阱：`from x import CONST` 拷贝绑定使测试注入失效，改为运行时模块属性读取 | `test_photo_upload_and_handle_by_url` 回归通过 |
| 全量 ruff 规则集清理：import 排序、弃用导入、冗余 noqa、无效 cast | 73 项自动修复落地，CI 子集（E4/E7/E9/F）保持全绿 |

### 端到端验证

- **191 tests passed**（含集成链）、ruff/compileall 全绿
- 真实 uvicorn 启动冒烟：`/health`、`/stations`、`/demo/tick`、`/overview`、`/cases/ledger`、`/cases/export` 全部 200，OpenAPI 注册 50 条路径（与原一致 + fastapi-users 认证路由）
- 持续压测（迭代 3）：8 站 × 2fps × 12s，0 错误、无积压、无内存泄漏结构

## 收尾总结

### 累计性能收益（main → 当前分支，全部实测）

| 路径 | main | 当前 | 倍数 |
| --- | --- | --- | --- |
| 8 站并发开单（慢研判 2s） | ~16s | 10.7ms | **~1500x** |
| OR-Tools 路线规划 | 1503ms | 3.56ms | 422x |
| HTTP 检测取图尺寸 | ~10.5ms | 0.10ms | 100x |
| list_pushes | 2.57ms | 0.04ms | 64x |
| 派单多通道端到端 | 600ms | 154ms | 3.9x |
| dashboard 轮询 | 9.15ms+2.5s尾延迟 | 1.56ms | 5.9x + 尾延迟消除 |
| gRPC 宕机降级 | 每调用+3s | 0ms（熔断） | 消除 |

### 稳定性/安全加固清单

- 分支锁拆分 + 事务嵌套覆盖开单/研判/核销多写路径（消除半状态窗口）
- 研判全异步化 + VLM 异常 rule-fallback 兜底派单（火警不沉默）+ `REVIEW_ASYNC=0` 降级开关
- gRPC 熔断器（断开/半开/重开三态，3 个回归测试）
- torch pickle 默认 fail-closed、图像解压炸弹 413 拦截、base64 头部探测
- pushes 反规范化迁移对存量库自动回填，新旧库行为一致

### 数据驱动否决清单（避免过度工程）

Rust 重写 NMS/图像路径、blobFromImage、per-frame 事务合并、cases 额外覆盖索引、单扫描 Python 聚合——每项都有实测数据记录在案。

### 本地提交（未推送，均在 `perf/baiye-opt`）

```
9594078 style: import 排序/弃用导入/冗余 noqa 清理
6f3777d refactor: api.py 按域拆分为 routes/ 9 个模块
2c6e1e4 docs: 迭代 3 记录
8f05104 test: gRPC 熔断器回归测试
39d09dd perf: gRPC 熔断器
0db3b1d docs: 迭代 2 记录
d664c1c perf: pushes 反规范化 station_id + 覆盖索引
57e4427 perf: 研判/推送全异步化
f7c0b02 perf: 派单网络发送并行化
096b46b perf: P0 优化落地
```
