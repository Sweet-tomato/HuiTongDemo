import 'dart:async';
import 'dart:io';

import 'package:camera/camera.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

import '../core/models.dart';

/// 端侧推理的 Dart 门面。
///
/// 为什么自己写 MethodChannel 而不用现成插件：模型输入是 `[1,3,640,640]` float32
/// （每次 4.9 MB），走插件的通用张量封装会多两次整体拷贝；这里只传 NV21 原始字节
/// （720p 约 1.3 MB），转换与 letterbox 全在原生侧一次完成。
class EdgeEngine {
  EdgeEngine._();

  static final EdgeEngine instance = EdgeEngine._();

  static const _channel = MethodChannel('huitong/edge');
  static const _assetPath = 'assets/models/garbage_v5_int8.onnx';

  ModelInfo? _info;
  bool _loading = false;
  bool _ready = false;

  ModelInfo? get info => _info;
  bool get isReady => _ready;
  bool get isLoading => _loading;

  /// 把 asset 里的模型落到磁盘再交给 ORT。
  /// 直接从 `flutter_assets/` 读会依赖打包路径细节，落盘一次更稳，也便于换模型热更。
  Future<ModelInfo> ensureLoaded() async {
    if (_ready && _info != null) return _info!;
    if (_loading) {
      throw StateError('模型正在加载中');
    }
    _loading = true;
    try {
      final dir = await getApplicationSupportDirectory();
      final file = File('${dir.path}/garbage_v5_int8.onnx');
      final bytes = await rootBundle.load(_assetPath);
      final data = bytes.buffer.asUint8List(bytes.offsetInBytes, bytes.lengthInBytes);
      final needWrite = !await file.exists() || await file.length() != data.length;
      if (needWrite) {
        await file.writeAsBytes(data, flush: true);
      }
      final raw = await _channel.invokeMethod<Map<dynamic, dynamic>>('load', {
        'path': file.path,
      });
      if (raw == null) throw StateError('原生侧未返回模型信息');
      _info = ModelInfo.fromMap(raw);
      _ready = true;
      return _info!;
    } on PlatformException catch (e) {
      throw StateError('模型加载失败：${e.message ?? e.code}');
    } finally {
      _loading = false;
    }
  }

  Future<void> unload() async {
    try {
      await _channel.invokeMethod<bool>('close');
    } catch (_) {
      // 卸载失败不影响后续重建，忽略
    }
    _ready = false;
    _info = null;
  }

  /// 送一帧。返回 null 表示原生侧还在算上一帧、本帧被主动丢弃——
  /// 这是实时预览的正常节流，不是错误，UI 不该弹提示。
  Future<FrameResult?> detect(
    CameraImage image, {
    required int rotation,
    required double minConf,
  }) async {
    if (!_ready) return null;
    final nv21 = _toNv21(image);
    if (nv21 == null) return null;
    try {
      final raw = await _channel.invokeMethod<Map<dynamic, dynamic>>('detect', {
        'nv21': nv21,
        'width': image.width,
        'height': image.height,
        'rotation': rotation,
        'minConf': minConf,
      });
      if (raw == null) return null;
      final boxes = (raw['boxes'] as List?)
              ?.whereType<Map>()
              .map(EdgeDetection.fromMap)
              .toList() ??
          const <EdgeDetection>[];
      return FrameResult(
        boxes: boxes,
        inferMs: (raw['inferMs'] as num?)?.toDouble() ?? 0,
        totalMs: (raw['totalMs'] as num?)?.toDouble() ?? 0,
      );
    } on PlatformException catch (e) {
      throw StateError(e.message ?? '推理失败');
    } on MissingPluginException {
      throw StateError('原生推理通道未注册');
    }
  }

  /// 相机插件在 Android 上请求 `ImageFormatGroup.nv21` 时只回一个 plane。
  /// 若设备回退到 yuv_420_888（3 个 plane），这里就地拼成 NV21，
  /// 保证原生侧只有一条解码路径。
  Uint8List? _toNv21(CameraImage image) {
    if (image.planes.length == 1) {
      return image.planes.first.bytes;
    }
    if (image.planes.length < 3) return null;
    final y = image.planes[0];
    final u = image.planes[1];
    final v = image.planes[2];
    final w = image.width;
    final h = image.height;
    final out = Uint8List(w * h * 3 ~/ 2);
    out.setRange(0, w * h, y.bytes);
    var idx = w * h;
    final chromaH = h ~/ 2;
    final chromaW = w ~/ 2;
    for (var row = 0; row < chromaH; row++) {
      final vRow = row * v.bytesPerRow;
      final uRow = row * u.bytesPerRow;
      for (var col = 0; col < chromaW; col++) {
        final vOff = vRow + col * v.bytesPerPixel!;
        final uOff = uRow + col * u.bytesPerPixel!;
        if (vOff < v.bytes.length && idx < out.length) out[idx++] = v.bytes[vOff];
        if (uOff < u.bytes.length && idx < out.length) out[idx++] = u.bytes[uOff];
      }
    }
    return out;
  }
}

/// 相机传感器方向 -> 使画面转正所需的顺时针角度。
/// 与 ML Kit 的 rotationCompensation 同源公式；预览由插件自行处理，
/// 这里只服务「送进模型的像素要正着放」。
int rotationForFrame(DeviceOrientation orientation, int sensorOrientation) {
  final compensation = switch (orientation) {
    DeviceOrientation.portraitUp => 0,
    DeviceOrientation.landscapeLeft => 90,
    DeviceOrientation.portraitDown => 180,
    DeviceOrientation.landscapeRight => 270,
  };
  return (sensorOrientation + compensation) % 360;
}
