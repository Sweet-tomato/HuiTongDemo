import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import 'models.dart';

/// 接口异常。`statusCode == 0` 表示没拿到 HTTP 响应（网络/证书/超时）。
class ApiException implements Exception {
  ApiException(this.message, {this.statusCode = 0, this.detail});

  final String message;
  final int statusCode;
  final String? detail;

  bool get isAuth => statusCode == 401 || statusCode == 403;

  @override
  String toString() => message;
}

/// 一次连通性探测的结果。
class ServerProbe {
  const ServerProbe({required this.authEnabled, required this.latencyMs});

  final bool authEnabled;
  final int latencyMs;
}

/// HuiTongDemo 的移动端客户端。
///
/// 刻意只覆盖 App 用得到的 7 个端点，不做通用封装：
/// - `POST /auth/jwt/login`（form-urlencoded，不是 JSON）
/// - `POST /auth/jwt/refresh`
/// - `GET  /users/me`
/// - `GET  /stations`
/// - `GET  /tasks?role=`
/// - `POST /cases/{id}/ack`
/// - `POST /cases/{id}/photos` + `POST /cases/{id}/handle`
/// - `POST /stations/{id}/frames`（multipart 单帧上报，走业务流水线）
///
/// 端侧推理结果不回传服务端：实时叠框是本地画布的事，
/// 只有用户按下「上报」才产生一次可审计的业务请求。
class ApiClient {
  ApiClient({required this.baseUrl, this.token, this.refreshToken});

  final String baseUrl;
  String? token;
  String? refreshToken;

  /// 连接超时压到 4s：局域网内连不上就是连不上，长等待只会让界面像卡死。
  static const _connectTimeout = Duration(seconds: 4);
  static const _readTimeout = Duration(seconds: 20);

  /// 把用户随手输入的地址整理成可用的 `/api/v1` 根。
  /// `192.168.1.20:8020` / `http://ip:8020/` / `http://ip:8020/api/v1` 都能收敛到同一结果。
  static String normalizeBase(String input) {
    var s = input.trim();
    if (s.isEmpty) return '';
    if (!s.startsWith('http://') && !s.startsWith('https://')) {
      s = 'http://$s';
    }
    while (s.endsWith('/')) {
      s = s.substring(0, s.length - 1);
    }
    if (s.endsWith('/api/v1')) return s;
    return '$s/api/v1';
  }

  Map<String, String> get _headers => {
        'Accept': 'application/json',
        if (token != null) 'Authorization': 'Bearer $token',
      };

  Uri _uri(String path, [Map<String, String>? query]) =>
      Uri.parse('$baseUrl$path').replace(queryParameters: query);

  // ------------------------------------------------------------------ 鉴权

  /// 连通性探测的结果。把「能不能连」和「要不要登录」分开表达，
  /// 才能在界面上给出「已连通 · 需要登录」这种有信息量的反馈。
  Future<ServerProbe> probeServer() async {
    final sw = Stopwatch()..start();
    late http.Response resp;
    try {
      // `/auth/config` 本身不需要鉴权，是唯一能区分「网络不通」与「未登录」的探针
      resp = await http
          .get(_uri('/auth/config'), headers: _headers)
          .timeout(_connectTimeout + _readTimeout);
    } on Exception catch (e) {
      throw ApiException('无法连接服务端：$e');
    }
    sw.stop();
    final ms = sw.elapsedMilliseconds;
    if (resp.statusCode == 200) {
      final body = jsonDecode(utf8.decode(resp.bodyBytes));
      final enabled = body is Map && body['auth_enabled'] is bool
          ? body['auth_enabled'] as bool
          : true;
      return ServerProbe(authEnabled: enabled, latencyMs: ms);
    }
    // 老版本没有 /auth/config，404 说明能连上但无鉴权开关
    if (resp.statusCode == 404) return ServerProbe(authEnabled: false, latencyMs: ms);
    if (resp.statusCode == 401) return ServerProbe(authEnabled: true, latencyMs: ms);
    throw ApiException('服务端返回 HTTP ${resp.statusCode}');
  }

  Future<bool> authEnabled() async {
    try {
      return (await probeServer()).authEnabled;
    } catch (_) {
      return true;
    }
  }

  Future<String> login(String email, String password) async {
    final resp = await http
        .post(
          _uri('/auth/jwt/login'),
          headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          body: {'username': email, 'password': password},
        )
        .timeout(_connectTimeout + _readTimeout);
    if (resp.statusCode >= 400) {
      throw ApiException(
        resp.statusCode == 400 ? '账号或密码错误' : '登录失败 (HTTP ${resp.statusCode})',
        statusCode: resp.statusCode,
        detail: _errorDetail(resp.bodyBytes),
      );
    }
    final body = jsonDecode(utf8.decode(resp.bodyBytes)) as Map<String, dynamic>;
    final access = body['access_token']?.toString();
    if (access == null || access.isEmpty) {
      throw ApiException('登录响应缺少 access_token');
    }
    token = access;
    refreshToken = body['refresh_token']?.toString();
    return access;
  }

  Future<bool> tryRefresh() async {
    if (refreshToken == null) return false;
    try {
      final resp = await http.post(
        _uri('/auth/jwt/refresh'),
        headers: {'Authorization': 'Bearer $refreshToken'},
      ).timeout(_connectTimeout);
      if (resp.statusCode != 200) return false;
      final body = jsonDecode(utf8.decode(resp.bodyBytes)) as Map<String, dynamic>;
      token = body['access_token']?.toString();
      return token != null;
    } catch (_) {
      return false;
    }
  }

  Future<AuthProfile> me() async {
    final m = await _getJson('/users/me');
    return AuthProfile.fromMap(m);
  }

  // ------------------------------------------------------------------ 查询

  Future<List<Station>> stations() async {
    final resp = await _send(() => http.get(_uri('/stations'), headers: _headers));
    final data = jsonDecode(utf8.decode(resp.bodyBytes));
    if (data is! List) throw ApiException('站点列表格式异常');
    return data
        .whereType<Map>()
        .map((e) => Station.fromMap(Map<String, dynamic>.from(e)))
        .toList();
  }

  Future<List<WorkCase>> tasks({String role = 'cleaner'}) async {
    final m = await _getJson('/tasks', query: {'role': role});
    final list = m['tasks'];
    if (list is! List) return const [];
    return list
        .whereType<Map>()
        .map((e) => WorkCase.fromMap(Map<String, dynamic>.from(e)))
        .toList();
  }

  /// 工单详情：带 timeline 与 pushes，用于详情面板的时间轴。
  Future<Map<String, dynamic>> caseDetail(String caseId) => _getJson('/cases/$caseId');

  // ------------------------------------------------------------------ 处置

  Future<void> ack(String caseId, {String? operator}) async {
    await _postJson('/cases/$caseId/ack', {'operator': operator ?? ''});
  }

  /// 照片直传：比把 base64 塞进 handle 请求体省 33% 体积，也不会顶到网关体量上限。
  Future<String> uploadCasePhoto(String caseId, Uint8List jpeg, {String filename = 'proof.jpg'}) async {
    final req = http.MultipartRequest('POST', _uri('/cases/$caseId/photos'))
      ..headers.addAll(_headers)
      ..files.add(http.MultipartFile.fromBytes('file', jpeg, filename: filename));
    final resp = await _send(() => req.send().then(http.Response.fromStream));
    final m = jsonDecode(utf8.decode(resp.bodyBytes));
    if (m is Map && m['photo_url'] != null) return m['photo_url'].toString();
    if (m is Map && m['url'] != null) return m['url'].toString();
    throw ApiException('上传成功但响应缺少 photo_url');
  }

  Future<void> handle(
    String caseId, {
    required String photoUrl,
    String note = '',
    String? operator,
  }) async {
    await _postJson('/cases/$caseId/handle', {
      'photo_url': photoUrl,
      'note': note,
      if (operator != null && operator.isNotEmpty) 'operator': operator,
    });
  }

  /// 单帧上报：这是唯一会「产生后果」的调用——服务端据此过规则引擎、建单、推送。
  /// `phase` 按站点当前昼夜传入，影响规则引擎的阈值档位。
  Future<Map<String, dynamic>> reportFrame(
    String stationId,
    Uint8List jpeg, {
    required String phase,
    double? fillRatio,
    String filename = 'frame.jpg',
  }) async {
    final req = http.MultipartRequest('POST', _uri('/stations/$stationId/frames'))
      ..headers.addAll(_headers)
      ..fields['phase'] = phase
      // 字段名必须是 `file`：服务端签名是 `file: UploadFile = File(None)`，
      // 传 `image` 不会报错，只会静默当成「无画面」按站点状态编一个结果。
      ..files.add(http.MultipartFile.fromBytes('file', jpeg, filename: filename));
    if (fillRatio != null) {
      req.fields['fill_ratio'] = fillRatio.toStringAsFixed(3);
    }
    final resp = await _send(() => req.send().then(http.Response.fromStream));
    final data = jsonDecode(utf8.decode(resp.bodyBytes));
    return data is Map ? Map<String, dynamic>.from(data) : {'raw': data};
  }

  /// 连通性自检：拿站点列表当探针，失败信息对用户最有意义。
  Future<String> probe() async {
    final r = await probeServer();
    return '${r.latencyMs} ms';
  }

  // ------------------------------------------------------------------ 内部

  Future<Map<String, dynamic>> _getJson(String path, {Map<String, String>? query}) async {
    final resp = await _send(() => http.get(_uri(path, query), headers: _headers));
    final data = jsonDecode(utf8.decode(resp.bodyBytes));
    if (data is Map<String, dynamic>) return data;
    throw ApiException('响应格式异常');
  }

  Future<void> _postJson(String path, Map<String, dynamic> body) async {
    await _send(() => http.post(
          _uri(path),
          headers: {..._headers, 'Content-Type': 'application/json'},
          body: jsonEncode(body),
        ));
  }

  /// 统一出口：401 先尝试刷新一次再重试，仍失败才抛给 UI 去要求重新登录。
  Future<http.Response> _send(Future<http.Response> Function() run) async {
    late http.Response resp;
    try {
      resp = await run().timeout(_connectTimeout + _readTimeout);
    } on Exception catch (e) {
      throw ApiException('无法连接服务端：$e');
    }
    if (resp.statusCode == 401 && await tryRefresh()) {
      try {
        resp = await run().timeout(_connectTimeout + _readTimeout);
      } on Exception catch (e) {
        throw ApiException('无法连接服务端：$e');
      }
    }
    if (resp.statusCode >= 400) {
      throw ApiException(
        _friendly(resp.statusCode, _errorDetail(resp.bodyBytes)),
        statusCode: resp.statusCode,
        detail: _errorDetail(resp.bodyBytes),
      );
    }
    return resp;
  }

  static String _friendly(int code, String detail) {
    final prefix = switch (code) {
      401 => '登录已失效，请重新登录',
      403 => '当前账号无此权限',
      404 => '接口不存在',
      409 => '状态已变化，请刷新后重试',
      413 => '文件过大，服务端拒收',
      422 => '请求参数不合规',
      >= 500 => '服务端异常 ($code)',
      _ => 'HTTP $code',
    };
    return detail.isEmpty ? prefix : '$prefix：$detail';
  }

  static String _errorDetail(Uint8List bytes) {
    if (bytes.isEmpty) return '';
    try {
      final data = jsonDecode(utf8.decode(bytes));
      if (data is Map) {
        final d = data['detail'] ?? data['message'];
        if (d is String) return d;
        if (d is List && d.isNotEmpty) {
          final first = d.first;
          if (first is Map && first['msg'] != null) return first['msg'].toString();
        }
      }
    } catch (_) {
      // 非 JSON 错误体原样截断，避免把整页 HTML 塞进 SnackBar。
      // 按字符截断而非字节：中文错误体按字节切会产出半个码点。
      final text = utf8.decode(bytes, allowMalformed: true);
      return text.length <= 120 ? text : '${text.substring(0, 120)}…';
    }
    return '';
  }
}
