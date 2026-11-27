# 汇通 · 端侧巡检（huitong_edge）

把 HuiTongDemo 的手机端「浏览器开 localhost 看叠框」换成一个原生 Flutter App：
**相机取流、YOLOv8-INT8 推理、叠框全部在手机本地完成**，只有「上报」时才与调度中心通信。

浏览器方案的问题是确定的：一个 Chromium WebView 实例常驻 150–300 MB，
再叠上 `getUserMedia` 的解码缓冲与 JS 堆，中端机上剩余内存不足以让相机稳定跑满帧率；
而且每隔几百毫秒一次的上行 POST 会把推理结果再送回服务端算一遍，链路里最贵的部分重复了两次。

## 与 HuiTongDemo 的关系

| 维度 | HuiTongDemo（Python 服务端 + 浏览器） | 本 App |
| --- | --- | --- |
| 推理位置 | 服务端 `/live/detect` | **手机本地 ONNX Runtime** |
| 模型 | `model/garbage_v5_int8.onnx` | 同一份文件，随 APK 打包 |
| 后处理口径 | `mobile/*.java`（YOLO 解码 + BoxCluster） | Kotlin 逐条复刻，参数一致 |
| 叠框绘制 | Canvas 2D | Flutter `CustomPainter` |
| 上报 | `POST /stations/{id}/frames` | 同一接口，multipart |
| 工单 | 小程序 / 控制台 | App 内 `/tasks` + `/cases` |

算法口径完全沿用 `mobile/android/.../YoloDetector.java`：
letterbox 到 640（114 灰边）、RGB/255、CHW、候选 0.02、三类阈值 0.10/0.25/0.25、
top-300、NMS IoU 0.70、**不重复做 sigmoid**。
唯一的改动是不再生成中间 Bitmap——NV21 按 letterbox 反查直接采样写入 CHW 数组，
省掉「YUV→RGB Bitmap → 缩放 Bitmap → getPixels」三次全图拷贝。

## 架构

```
┌──────────────────────── Flutter (Dart) ────────────────────────┐
│  LivePage / TasksPage / SettingsPage  —  Material 3 深色界面     │
│  AppState (ChangeNotifier + SharedPreferences)                  │
│  ApiClient  —  http / multipart，401 自动 refresh 一次           │
└───────────────┬────────────────────────────────────────────────┘
                │ MethodChannel  huitong/edge（只传 NV21 字节 + 元数据）
┌───────────────▼──────────────── Android (Kotlin) ───────────────┐
│  MainActivity  —  单线程 executor + 忙则丢帧                     │
│  YoloEngine    —  ORT 1.32 / XNNPACK → NNAPI → CPU 三级回退      │
│  BoxCluster    —  散落框贪心聚类（IoU>0.3 / gap<0.04 / 紧凑比<2.2）│
└─────────────────────────────────────────────────────────────────┘
```

关键边界：**检测结果不回传服务端**。
逐帧回传是网页方案的妥协（浏览器没有模型），端侧出框后再传一遍既费流量又没有意义。
App 里只有「上报当前画面」会写入业务流水线，产生工单与派单。

## 目录

```
lib/
  main.dart                 根路由（无地址则进接入页）、底部导航
  theme/app_theme.dart      设计令牌：深色底、荧光绿主色、三类目标固定色
  data/models.dart          服务端契约的 Dart 镜像
  data/api_client.dart      7 个端点 + 地址归一化 + 401 重试
  data/app_state.dart       持久化会话、站点、阈值、自动上报
  edge/edge_engine.dart     MethodChannel 门面、NV21 兜底拼装、旋转角换算
  ui/live_page.dart         预览 + 叠框 + 指标 + 上报（核心页）
  ui/tasks_page.dart        工单列表、详情时间轴、接单与拍照处置
  ui/settings_page.dart     链路自检、站点切换、推理参数、模型信息
  ui/onboarding_page.dart   服务端地址探测与登录
  ui/widgets.dart           面板、胶囊、指标块、空态、呼吸点
android/app/src/main/kotlin/com/huitong/edge/
  MainActivity.kt           平台通道
  YoloEngine.kt             预处理 + 推理 + 解码 + NMS
  BoxCluster.kt             空间聚类
assets/models/garbage_v5_int8.onnx
```

## 构建

```bash
flutter pub get
flutter build apk --release --target-platform android-arm64
# 产物 build/app/outputs/flutter-apk/app-release.apk（单 ABI 约 55 MB）
```

- 环境：Flutter 3.50.1 / Dart 3.14、JDK 21、Android SDK 36、NDK 28.2、Gradle 9.5
- `minSdk 26`（`camera` 0.12 与 `onnxruntime-android` 的下限取高值）
- release 走 debug 签名，仅用于内部分发；上架需自备 keystore

### Windows 上的四个坑（都踩过，按顺序处理）
1. **工程路径必须是纯 ASCII。**
   Dart 的 AOT 快照器拿到中文路径会按 GBK 解码成乱码，报
   `Unable to read file: D:\????С??ר?\...\app.dill`，`flutter build` 直接失败。
   这不是编码设置能绕过的，唯一可靠做法是把工程放到英文路径构建：

   ```bash
   robocopy .\mobile_app D:\ht_edge_build /E /XD build .dart_tool .gradle .kotlin .idea
   cd /d D:\ht_edge_build && flutter build apk --release --target-platform android-arm64
   ```

2. **AGP 默认拒绝非 ASCII 路径**，需在 `android/gradle.properties` 里
   `android.overridePathCheck=true`。本项目没有 `externalNativeBuild`，
   引擎与 ONNX Runtime 都是预编译 `.so`，关掉这项检查是安全的。

3. **Kotlin 增量编译在中文路径下失败**（`Could not close incremental caches`），
   已置 `kotlin.incremental=false`。代价是全量编译，单次约 2 分钟。

4. **系统 PATH 上的 JDK 若是 25，AGP 9 不接受**，已在 `gradle.properties`
   用 `org.gradle.java.home` 钉到 JDK 21。

依赖下载走阿里云镜像（`settings.gradle.kts` / `build.gradle.kts`）与腾讯 Gradle 镜像
（`gradle-wrapper.properties`），国内网络下比直连快一个数量级。

### release 必须关掉 R8（真机验证过的坑）

AGP 9 默认给 release 打开 R8。onnxruntime 的 JNI 层在 `session.run()` 里用
`GetMethodID` 反射取 `OnnxTensor` 的方法，混淆后 `java_class` 为 `null`，
应用在首帧推理时直接 `SIGABRT`：

```
JNI DETECTED ERROR IN APPLICATION: java_class == null
  ... (convertToTensorInfo+628)
  ... (Java_ai_onnxruntime_OrtSession_run+836)
```

已在 `android/app/build.gradle.kts` 的 release 里显式 `isMinifyEnabled = false`。
若将来要开混淆，必须给 ORT 加 keep 规则并重新做真机验证。

### 真机验证记录（MEY-AN00 / Android 17 / arm64）

| 项 | 实测 |
| --- | --- |
| 相机取流 | 正常，1080p 预览下稳定出帧 |
| 推理帧率 | 4.9–8.3 FPS（受目标数影响，10 FPS 上限内） |
| 单帧耗时 | 78–176 ms（含预处理与解码） |
| 叠框 | 位置准确；"合并 N 框"可见，说明 BoxCluster 生效 |
| 服务端 | `/stations`、`/tasks` 均 200，站点与 16 条工单正常展示 |
| 上报接口 | `POST /stations/{id}/frames` 返回 200、`image_received: true` |

`/tasks` 按工单归属角色过滤，切错角色会看到空列表——设置页已提供保洁/网格/物业/管理员切换。

## 接入配置

首次启动填 `http://<局域网 IP>:8020`（会自动补 `/api/v1`）。
`AUTH_ENABLED=false` 时探测接口会直接跳过登录。

默认演示账号沿用仓库口径：`admin@demo.local / huitong123`。

## 已知限制

1. **未在真机验证**：本机构建环境无 Android 设备，`adb devices` 为空。
   APK 可编译安装，但帧率、XNNPACK 实际提速、NNAPI 回退行为需要在目标机上实测。
2. **像素仍过一次 PlatformChannel**：`camera` 插件把 NV21 交给 Dart 再转给原生，
   720p 下约 1.3 MB/帧的拷贝。进一步优化应改成原生 CameraX + `SurfaceProducer` 纹理，
   让像素完全不经过 Dart 堆——代价是要自己管 `Preview` 用例与生命周期，收益约 3–5 ms/帧。
3. **只做了竖屏**：叠框映射按竖屏像素推导，横屏需要重算比例，收益不抵复杂度。
4. **未接 VLM 研判**：服务端的 `/cases/{id}` 已返回 `verdict`，App 只展示摘要，
   没有做多轮问答式研判界面。
