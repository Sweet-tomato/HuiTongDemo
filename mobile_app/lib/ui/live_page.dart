import 'dart:async';
import 'dart:io';
import 'dart:math' as math;

import 'package:camera/camera.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../core/api_client.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../edge/edge_engine.dart';
import '../theme/app_theme.dart';
import 'widgets.dart';

/// 实时监控页：相机预览 + 端侧叠框 + 指标 + 上报。
///
/// 这里有一条贯穿全局的边界：**检测结果只活在本地**。
/// 逐帧回传服务端是网页版的做法（走 `/live/detect`，服务端再跑一次模型），
/// 换成端侧推理后这条路既费流量又无意义——叠框只需画在本机画布上。
/// 只有「上报」按钮会真正写入业务流水线，产生工单与派单。
class LivePage extends StatefulWidget {
  const LivePage({super.key, this.isActive = true});

  /// 由 HomeShell 传入：IndexedStack 会保留所有页面，切到工单页时
  /// 相机若不主动停流，会在后台持续解码与推理，白烧电量和内存。
  final bool isActive;

  @override
  State<LivePage> createState() => _LivePageState();
}

class _LivePageState extends State<LivePage> with WidgetsBindingObserver {
  CameraController? _controller;
  List<CameraDescription> _cameras = const [];
  int _cameraIndex = 0;

  bool _initializing = true;
  bool _streaming = false;
  bool _inferBusy = false;
  String? _cameraError;
  String? _engineError;

  FrameResult _result = FrameResult.empty;
  final List<double> _frameStamps = [];
  double _fps = 0;
  int _framesTotal = 0;
  DateTime? _lastInferAt;

  bool _reporting = false;
  bool _modelReady = false;

  Timer? _autoTimer;
  int _autoInterval = 0;
  AppState? _state;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _boot();
  }

  @override
  void didUpdateWidget(covariant LivePage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.isActive == oldWidget.isActive) return;
    if (widget.isActive) {
      _startStream();
    } else {
      _stopStream();
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final s = context.read<AppState>();
    if (!identical(s, _state)) {
      _state?.removeListener(_onStateChanged);
      _state = s..addListener(_onStateChanged);
      _syncAutoReport();
    }
  }

  @override
  void dispose() {
    _state?.removeListener(_onStateChanged);
    _autoTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    _controller?.dispose();
    super.dispose();
  }

  void _onStateChanged() {
    // notifyListeners 可能发生在 build 期间，延后一帧再动定时器
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _syncAutoReport();
    });
  }

  /// 自动上报的定时器只在「开关打开 + 间隔变化 + 正在取流」时重建。
  /// 不用 Timer.periodic 直接抓拍是因为抓拍本身是异步的：
  /// 上一张还没传完又触发下一张，会堆出一串并发请求。
  void _syncAutoReport() {
    final s = _state;
    if (s == null) return;
    final wanted = s.autoReport && s.reportInterval > 0;
    if (!wanted) {
      _autoTimer?.cancel();
      _autoTimer = null;
      _autoInterval = 0;
      return;
    }
    if (_autoTimer != null && _autoInterval == s.reportInterval) return;
    _autoTimer?.cancel();
    _autoInterval = s.reportInterval;
    _autoTimer = Timer.periodic(Duration(seconds: s.reportInterval), (_) {
      if (!mounted || !_streaming || _reporting) return;
      _report();
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // 后台必须停流：CameraX 在后台继续出帧会持续占 CPU，
    // 系统还可能直接回收 Surface 导致回前台黑屏。
    if (state == AppLifecycleState.inactive || state == AppLifecycleState.paused) {
      _stopStream();
    } else if (state == AppLifecycleState.resumed && _controller != null && !_streaming) {
      _startStream();
    }
  }

  Future<void> _boot() async {
    // 冷启动直接进监控页时补一次站点列表，否则会一直显示「未选择站点」，
    // 上报按钮也会因为拿不到 station_id 而不可用。
    final state = context.read<AppState>();
    if (state.hasServer && state.stations.isEmpty) {
      unawaited(state.refreshStations());
    }
    await _initEngine();
    await _initCamera();
  }

  Future<void> _initEngine() async {
    try {
      await EdgeEngine.instance.ensureLoaded();
      if (!mounted) return;
      setState(() {
        _modelReady = true;
        _engineError = null;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() => _engineError = e.toString());
    }
  }

  Future<void> _initCamera() async {
    setState(() {
      _initializing = true;
      _cameraError = null;
    });
    try {
      if (_cameras.isEmpty) {
        _cameras = await availableCameras();
      }
      if (_cameras.isEmpty) {
        throw StateError('未发现可用摄像头');
      }
      final desc = _cameras[_cameraIndex % _cameras.length];
      final controller = CameraController(
        desc,
        // medium(480p) 足够：模型输入只有 640，更高分辨率只会把上行带宽
        // 和 YUV 转换时间花在会被下采样掉的信息上。
        ResolutionPreset.medium,
        enableAudio: false,
        imageFormatGroup: ImageFormatGroup.nv21,
      );
      await controller.initialize();
      if (!mounted) {
        await controller.dispose();
        return;
      }
      await _controller?.dispose();
      _controller = controller;
      setState(() => _initializing = false);
      await _startStream();
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _initializing = false;
        _cameraError = _readableCameraError(e);
      });
    }
  }

  String _readableCameraError(Object e) {
    final text = e.toString();
    if (text.contains('CameraAccessDenied')) return '相机权限被拒绝，请在系统设置中开启';
    if (text.contains('cameraPermission')) return '相机权限被拒绝，请在系统设置中开启';
    return '相机启动失败：$text';
  }

  Future<void> _startStream() async {
    final c = _controller;
    if (c == null || _streaming || !c.value.isInitialized) return;
    try {
      await c.startImageStream(_onFrame);
      if (!mounted) return;
      setState(() => _streaming = true);
    } catch (e) {
      if (!mounted) return;
      setState(() => _cameraError = '取流失败：$e');
    }
  }

  Future<void> _stopStream() async {
    final c = _controller;
    if (c == null || !_streaming) return;
    try {
      await c.stopImageStream();
    } catch (_) {
      // 停流失败不影响后续重建，忽略
    }
    if (!mounted) return;
    setState(() {
      _streaming = false;
      _fps = 0;
    });
  }

  /// 每帧回调。三处节流缺一不可：
  /// 1) 目标帧率上限——模型只有 8~12 FPS 的吞吐，多送的帧只会在原生端被丢弃；
  /// 2) 推理互斥——上一帧没回来就跳过，避免排队导致叠框滞后；
  /// 3) 未就绪直接返回——相机刚起流时引擎可能还在加载。
  Future<void> _onFrame(CameraImage image) async {
    if (!mounted || !widget.isActive || !_modelReady || _inferBusy) return;
    final state = context.read<AppState>();
    final minInterval = Duration(milliseconds: (1000 / state.targetFps).round());
    final now = DateTime.now();
    if (_lastInferAt != null && now.difference(_lastInferAt!) < minInterval) return;

    _inferBusy = true;
    _lastInferAt = now;
    try {
      final rotation = rotationForFrame(
        _controller?.value.deviceOrientation ?? DeviceOrientation.portraitUp,
        _controller?.description.sensorOrientation ?? 90,
      );
      final result = await EdgeEngine.instance.detect(
        image,
        rotation: rotation,
        minConf: state.minConf,
      );
      if (!mounted) return;
      if (result != null) {
        _framesTotal++;
        _frameStamps.add(DateTime.now().microsecondsSinceEpoch / 1000.0);
        if (_frameStamps.length > 12) _frameStamps.removeAt(0);
        setState(() {
          _result = result;
          _fps = _computeFps();
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() => _engineError = e.toString());
      await _stopStream();
    } finally {
      _inferBusy = false;
    }
  }

  double _computeFps() {
    if (_frameStamps.length < 2) return 0;
    final span = _frameStamps.last - _frameStamps.first;
    if (span <= 0) return 0;
    return (_frameStamps.length - 1) * 1000 / span;
  }

  Future<void> _report() async {
    final state = context.read<AppState>();
    final stationId = state.effectiveStationId;
    if (stationId.isEmpty) {
      showToast(context, '请先在设置里选择站点', error: true);
      return;
    }
    final cam = _controller;
    if (cam == null || !cam.value.isInitialized) {
      showToast(context, '相机未就绪', error: true);
      return;
    }
    setState(() => _reporting = true);
    // 取流与拍照在部分机型上互斥（CameraX 的 ImageCapture 会抢 Session），
    // 先停流再拍最稳，代价是约 200 ms 的黑屏，比 requestFailed 好。
    final wasStreaming = _streaming;
    try {
      if (wasStreaming) await _stopStream();
      final shot = await cam.takePicture();
      final bytes = await File(shot.path).readAsBytes();
      final resp = await state.api.reportFrame(
        stationId,
        bytes,
        phase: state.phase,
        fillRatio: state.station?.fillRatio,
      );
      if (!mounted) return;
      // 服务端的 cases 里混着「新建」和「延续已有工单」两类，action 字段区分：
      // pushed/merged 是本次新产生的，sustain/aggregate 只是给已有工单累加。
      // 一律说成「新建」会让人以为工单数涨了，实际并没有。
      final rawCases = (resp['cases'] as List?) ?? const [];
      int countWhere(Set<String> actions) => rawCases
          .whereType<Map>()
          .where((e) => actions.contains(e['action']?.toString()))
          .length;
      final created = countWhere({'pushed', 'merged'});
      final sustained = countWhere({'sustain', 'aggregate'});
      final dets = (resp['detections'] as List?)?.length ?? 0;
      final decisions = (resp['decisions'] as List?)?.length ?? 0;

      final message = switch ((created, sustained, decisions)) {
        (> 0, _, _) => '已上报：新建 $created 张工单（命中 $decisions 条规则）',
        (_, > 0, _) => '已上报：延续 $sustained 张已有工单',
        (_, _, > 0) => '已上报：命中 $decisions 条规则，未新建工单',
        _ => '已上报：检出 $dets 个目标，未达建单条件',
      };
      showToast(context, message);
    } on ApiException catch (e) {
      if (mounted) showToast(context, e.message, error: true);
    } catch (e) {
      if (mounted) showToast(context, '上报失败：$e', error: true);
    } finally {
      if (mounted) setState(() => _reporting = false);
      if (wasStreaming && mounted) await _startStream();
    }
  }

  Future<void> _switchCamera() async {
    if (_cameras.length < 2) return;
    await _stopStream();
    _cameraIndex = (_cameraIndex + 1) % _cameras.length;
    await _initCamera();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            Expanded(
              child: ListView(
                padding: const EdgeInsets.fromLTRB(16, 6, 16, 12),
                children: [
                  _header(state),
                  const SizedBox(height: 16),
                  _cameraCard(state),
                  const SizedBox(height: 16),
                  _metrics(state),
                  const SizedBox(height: 14),
                  _breakdown(state),
                ],
              ),
            ),
            // 上报是核心动作，必须常驻可见：目标一多，列表会把按钮挤出屏幕，
            // 用户得先滚动才能上报，这在巡检场景里是不能接受的。
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
              child: _controls(state),
            ),
          ],
        ),
      ),
    );
  }

  Widget _header(AppState state) {
    final station = state.station;
    return Row(
      children: [
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Text(
                  '端侧巡检',
                  style: TextStyle(
                    fontSize: 21,
                    fontWeight: FontWeight.w700,
                    letterSpacing: -0.6,
                    color: AppColors.textPrimary,
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                  decoration: BoxDecoration(
                    color: AppColors.primary.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: const Text(
                    'EDGE',
                    style: TextStyle(
                      fontSize: 9,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 0.8,
                      color: AppColors.primary,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 3),
            Text(
              station == null ? '未选择站点' : '${station.name} · ${station.online ? "在线" : "离线"}',
              style: const TextStyle(fontSize: 12, color: AppColors.textTertiary),
            ),
          ],
        ),
        const Spacer(),
        if (_streaming)
          Pill(label: 'LIVE', color: AppColors.danger, filled: true, icon: Icons.circle)
        else
          const Pill(label: '暂停', color: AppColors.textTertiary),
      ],
    );
  }

  Widget _cameraCard(AppState state) {
    final c = _controller;
    final aspect = _previewAspect;
    return ClipRRect(
      borderRadius: BorderRadius.circular(24),
      child: Container(
        height: math.min(MediaQuery.of(context).size.height * 0.46, 420),
        color: AppColors.surface,
        child: Stack(
          fit: StackFit.expand,
          children: [
            if (c != null && c.value.isInitialized)
              _coverPreview(c, aspect)
            else
              _placeholder(),
            // 叠框层：与预览同尺寸，按 BoxFit.cover 的变换反算坐标
            if (c != null && c.value.isInitialized && _result.boxes.isNotEmpty)
              CustomPaint(
                painter: _BoxPainter(
                  boxes: _result.boxes,
                  imageAspect: aspect,
                ),
                isComplex: true,
              ),
            if (_streaming) const _ScanLine(),
            // 上下渐隐，保证叠框标签与统计条在浅色画面上也读得清
            IgnorePointer(
              child: DecoratedBox(
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment.topCenter,
                    end: Alignment.bottomCenter,
                    colors: [
                      Colors.black.withValues(alpha: 0.45),
                      Colors.transparent,
                      Colors.black.withValues(alpha: 0.62),
                    ],
                    stops: const [0, 0.42, 1],
                  ),
                ),
              ),
            ),
            Positioned(
              top: 12,
              left: 12,
              right: 12,
              child: Row(
                children: [
                  if (_modelReady)
                    Pill(
                      label: state.station?.camera.isNotEmpty == true ? state.station!.camera : '端侧推理',
                      icon: Icons.memory_rounded,
                      color: AppColors.textPrimary,
                    ),
                  const Spacer(),
                  if (_streaming)
                    Pill(
                      label: '${_fps.toStringAsFixed(1)} FPS',
                      color: _fps >= 8 ? AppColors.primary : AppColors.warn,
                      filled: true,
                    ),
                ],
              ),
            ),
            Positioned(
              left: 14,
              right: 14,
              bottom: 12,
              child: Row(
                children: [
                  _miniStat('推理', '${_result.inferMs.toStringAsFixed(0)} ms'),
                  const SizedBox(width: 18),
                  _miniStat('目标', '${_result.boxes.length}'),
                  const Spacer(),
                  Text(
                    _framesTotal == 0 ? '等待首帧' : '已处理 $_framesTotal 帧',
                    style: TextStyle(
                      fontSize: 10.5,
                      color: Colors.white.withValues(alpha: 0.62),
                    ),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  /// 竖屏下预览框的宽高比。CameraImage 的原始缓冲是横向的，
  /// 模型按 sensorOrientation 转正后得到的就是这个比例，叠框可直接映射。
  double get _previewAspect {
    final size = _controller?.value.previewSize;
    if (size == null || size.width == 0) return 3 / 4;
    return size.height / size.width;
  }

  /// 预览铺满卡片。BoxFit.cover 会裁掉两侧或上下，
  /// 叠框坐标必须按同一套变换换算，否则框会整体偏移。
  ///
  /// 这里不能直接给 SizedBox 填 previewSize：CameraPreview 内部已经用
  /// AspectRatio 处理了竖屏旋转，外层再按横向尺寸约束会把画面转错。
  /// 正确做法是给它一个「与自身 AspectRatio 同比例」的盒子，让 FittedBox 做缩放。
  Widget _coverPreview(CameraController c, double aspect) {
    return FittedBox(
      fit: BoxFit.cover,
      clipBehavior: Clip.hardEdge,
      child: SizedBox(
        width: aspect * 1000,
        height: 1000,
        child: CameraPreview(c),
      ),
    );
  }

  Widget _placeholder() {
    return Container(
      color: AppColors.surfaceAlt,
      child: Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 28),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (_initializing)
                const SizedBox(
                  width: 26,
                  height: 26,
                  child: CircularProgressIndicator(strokeWidth: 2.2, color: AppColors.primary),
                )
              else
                const Icon(Icons.videocam_off_rounded, size: 30, color: AppColors.textTertiary),
              const SizedBox(height: 12),
              Text(
                _initializing
                    ? '正在启动相机…'
                    : (_cameraError ?? _engineError ?? '相机未就绪'),
                textAlign: TextAlign.center,
                style: const TextStyle(fontSize: 12.5, height: 1.5, color: AppColors.textSecondary),
              ),
              if (!_initializing && (_cameraError != null || _engineError != null)) ...[
                const SizedBox(height: 14),
                OutlinedButton(
                  onPressed: _engineError != null && !_modelReady ? _initEngine : _initCamera,
                  child: const Text('重试'),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }

  Widget _miniStat(String label, String value) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.baseline,
      textBaseline: TextBaseline.alphabetic,
      children: [
        Text(
          value,
          style: const TextStyle(
            fontSize: 15,
            fontWeight: FontWeight.w700,
            color: Colors.white,
            fontFeatures: [FontFeature.tabularFigures()],
          ),
        ),
        const SizedBox(width: 4),
        Text(label, style: TextStyle(fontSize: 10.5, color: Colors.white.withValues(alpha: 0.7))),
      ],
    );
  }

  Widget _metrics(AppState state) {
    final litter = _result.countOf(0);
    final bin = _result.countOf(1);
    final overflow = _result.countOf(2);
    return Panel(
      padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 16),
      child: Row(
        children: [
          Expanded(
            child: StatTile(
              label: '散落垃圾',
              value: '$litter',
              unit: '个',
              color: litter > 0 ? AppColors.litter : AppColors.textPrimary,
            ),
          ),
          _divider(),
          Expanded(
            child: StatTile(
              label: '垃圾桶',
              value: '$bin',
              unit: '个',
              color: bin > 0 ? AppColors.bin : AppColors.textPrimary,
            ),
          ),
          _divider(),
          Expanded(
            child: StatTile(
              label: '溢出',
              value: '$overflow',
              unit: '处',
              color: overflow > 0 ? AppColors.overflow : AppColors.textPrimary,
            ),
          ),
        ],
      ),
    );
  }

  Widget _divider() => Container(
        width: 1,
        height: 30,
        margin: const EdgeInsets.symmetric(horizontal: 10),
        color: AppColors.border,
      );

  Widget _breakdown(AppState state) {
    final boxes = [..._result.boxes]..sort((a, b) => b.conf.compareTo(a.conf));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SectionHeader(
          title: '当前画面目标',
          trailing: Text(
            '阈值 ${(state.minConf * 100).toStringAsFixed(0)}%',
            style: const TextStyle(fontSize: 11, color: AppColors.textTertiary),
          ),
        ),
        if (boxes.isEmpty)
          Panel(
            padding: const EdgeInsets.symmetric(vertical: 26),
            child: Center(
              child: Column(
                children: [
                  Icon(
                    _streaming ? Icons.search_rounded : Icons.pause_circle_outline_rounded,
                    size: 22,
                    color: AppColors.textTertiary,
                  ),
                  const SizedBox(height: 8),
                  Text(
                    _streaming ? '画面中暂无目标' : '预览已暂停',
                    style: const TextStyle(fontSize: 12.5, color: AppColors.textSecondary),
                  ),
                ],
              ),
            ),
          )
        else
          Panel(
            padding: const EdgeInsets.symmetric(vertical: 4),
            child: Column(
              children: [
                for (var i = 0; i < math.min(boxes.length, 5); i++) ...[
                  _detectionRow(boxes[i]),
                  if (i != math.min(boxes.length, 5) - 1)
                    const Divider(height: 1, indent: 16, endIndent: 16),
                ],
                if (boxes.length > 5)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 10),
                    child: Text(
                      '另有 ${boxes.length - 5} 个目标未列出',
                      style: const TextStyle(fontSize: 11, color: AppColors.textTertiary),
                    ),
                  ),
              ],
            ),
          ),
      ],
    );
  }

  Widget _detectionRow(EdgeDetection d) {
    final color = AppColors.forClass(d.cls);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 11),
      child: Row(
        children: [
          Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(2.5)),
          ),
          const SizedBox(width: 11),
          Text(
            d.label,
            style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
          ),
          if (d.members > 1) ...[
            const SizedBox(width: 6),
            Text(
              '合并 ${d.members} 框',
              style: const TextStyle(fontSize: 10.5, color: AppColors.textTertiary),
            ),
          ],
          const Spacer(),
          // 置信度条：比纯数字更快判断「这个框靠不靠得住」
          SizedBox(
            width: 58,
            height: 4,
            child: ClipRRect(
              borderRadius: BorderRadius.circular(2),
              child: LinearProgressIndicator(
                value: d.conf.clamp(0.0, 1.0),
                backgroundColor: AppColors.surfaceHigh,
                valueColor: AlwaysStoppedAnimation(color),
              ),
            ),
          ),
          const SizedBox(width: 8),
          SizedBox(
            width: 38,
            child: Text(
              '${(d.conf * 100).toStringAsFixed(0)}%',
              textAlign: TextAlign.right,
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w600,
                color: color,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _controls(AppState state) {
    return Row(
      children: [
        _roundButton(
          icon: _streaming ? Icons.pause_rounded : Icons.play_arrow_rounded,
          color: _streaming ? AppColors.surfaceHigh : AppColors.primary,
          fg: _streaming ? AppColors.textPrimary : const Color(0xFF04231A),
          onTap: _initializing
              ? null
              : () async {
                  if (_streaming) {
                    await _stopStream();
                  } else {
                    await _startStream();
                  }
                },
        ),
        const SizedBox(width: 10),
        _roundButton(
          icon: Icons.cameraswitch_rounded,
          color: AppColors.surface,
          fg: AppColors.textSecondary,
          onTap: _cameras.length > 1 ? _switchCamera : null,
        ),
        const SizedBox(width: 12),
        Expanded(
          child: SizedBox(
            height: 52,
            child: FilledButton.icon(
              onPressed: _reporting || !_modelReady ? null : _report,
              icon: _reporting
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF04231A)),
                    )
                  : const Icon(Icons.upload_rounded, size: 19),
              label: Text(_reporting ? '上报中…' : '上报当前画面'),
            ),
          ),
        ),
      ],
    );
  }

  Widget _roundButton({
    required IconData icon,
    required Color color,
    required Color fg,
    VoidCallback? onTap,
  }) {
    return Material(
      color: color,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: color == AppColors.surface ? AppColors.border : Colors.transparent),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(16),
        onTap: onTap,
        child: SizedBox(
          width: 52,
          height: 52,
          child: Icon(icon, size: 22, color: onTap == null ? AppColors.textTertiary : fg),
        ),
      ),
    );
  }
}

/// 叠框绘制。颜色按类别固定，标签贴框顶部、超出画面时自动翻到框内，
/// 避免贴边目标的名字被裁掉。
class _BoxPainter extends CustomPainter {
  _BoxPainter({required this.boxes, required this.imageAspect});

  final List<EdgeDetection> boxes;
  final double imageAspect;

  @override
  void paint(Canvas canvas, Size size) {
    // BoxFit.cover 的正向变换：先按较大比例铺满，再居中裁切
    final scale = math.max(size.width / imageAspect, size.height);
    final drawW = imageAspect * scale;
    final drawH = scale;
    final dx = (size.width - drawW) / 2;
    final dy = (size.height - drawH) / 2;

    for (final b in boxes) {
      final rect = Rect.fromLTRB(
        dx + b.x1 * drawW,
        dy + b.y1 * drawH,
        dx + b.x2 * drawW,
        dy + b.y2 * drawH,
      );
      if (rect.width < 2 || rect.height < 2) continue;
      final color = AppColors.forClass(b.cls);

      canvas.drawRRect(
        RRect.fromRectAndRadius(rect, const Radius.circular(7)),
        Paint()..color = color.withValues(alpha: 0.12),
      );
      canvas.drawRRect(
        RRect.fromRectAndRadius(rect, const Radius.circular(7)),
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.9
          ..color = color.withValues(alpha: 0.95),
      );

      _label(canvas, size, rect, '${b.label} ${(b.conf * 100).toStringAsFixed(0)}%', color);
    }
  }

  void _label(Canvas canvas, Size size, Rect rect, String text, Color color) {
    final tp = TextPainter(
      text: TextSpan(
        text: text,
        style: const TextStyle(
          fontSize: 10.5,
          fontWeight: FontWeight.w700,
          color: Color(0xFF06090D),
          letterSpacing: 0.1,
        ),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    const padH = 6.0;
    const padV = 3.0;
    final w = tp.width + padH * 2;
    final h = tp.height + padV * 2;
    var left = rect.left;
    var top = rect.top - h - 3;
    if (top < 0) top = rect.top + 3;
    if (left + w > size.width) left = size.width - w - 2;
    if (left < 2) left = 2;
    final bg = RRect.fromRectAndRadius(
      Rect.fromLTWH(left, top, w, h),
      const Radius.circular(5),
    );
    canvas.drawRRect(bg, Paint()..color = color);
    tp.paint(canvas, Offset(left + padH, top + padV));
  }

  @override
  bool shouldRepaint(covariant _BoxPainter old) =>
      old.boxes != boxes || old.imageAspect != imageAspect;
}

/// 扫描线：纯视觉提示「正在推理」，比一个转圈图标更贴合监控场景。
class _ScanLine extends StatefulWidget {
  const _ScanLine();

  @override
  State<_ScanLine> createState() => _ScanLineState();
}

class _ScanLineState extends State<_ScanLine> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 2600),
  )..repeat();

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return IgnorePointer(
      child: AnimatedBuilder(
        animation: _c,
        builder: (context, _) => LayoutBuilder(
          builder: (context, constraints) => Stack(
            children: [
              Positioned(
                top: _c.value * constraints.maxHeight,
                left: 0,
                right: 0,
                child: Container(
                  height: 46,
                  decoration: BoxDecoration(
                    gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: [
                        AppColors.primary.withValues(alpha: 0),
                        AppColors.primary.withValues(alpha: 0.10),
                        AppColors.primary.withValues(alpha: 0),
                      ],
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
