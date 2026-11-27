import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'api_client.dart';
import 'models.dart';

/// 本地状态与持久化。用 ChangeNotifier 而非引第三方状态库：
/// 这个 App 只有一条会话链（配置 -> 客户端 -> 页面），多一层容器只会增加阅读成本。
class AppState extends ChangeNotifier {
  AppState(this._prefs) {
    _baseUrl = _prefs.getString(_kBaseUrl) ?? '';
    _token = _prefs.getString(_kToken);
    _refreshToken = _prefs.getString(_kRefresh);
    _email = _prefs.getString(_kEmail) ?? '';
    // 服务端 ROLES 只有 cleaner/property/grid/admin，"dev" 会直接 400；
    // 而 /tasks 是按工单归属角色过滤的，admin 查不到任何工单。
    // 手机端主要使用者是保洁员，默认 cleaner；登录后由 /users/me 覆盖。
    _role = _prefs.getString(_kRole) ?? 'cleaner';
    _displayName = _prefs.getString(_kName) ?? '';
    _stationId = _prefs.getString(_kStationId);
    _minConf = _prefs.getDouble(_kMinConf) ?? 0.10;
    _targetFps = _prefs.getInt(_kFps) ?? 10;
    _autoReport = _prefs.getBool(_kAutoReport) ?? false;
    _reportInterval = _prefs.getInt(_kInterval) ?? 2;
  }

  static const _kBaseUrl = 'base_url';
  static const _kToken = 'token';
  static const _kRefresh = 'refresh_token';
  static const _kEmail = 'email';
  static const _kRole = 'role';
  static const _kName = 'display_name';
  static const _kStationId = 'station_id';
  static const _kMinConf = 'min_conf';
  static const _kFps = 'target_fps';
  static const _kAutoReport = 'auto_report';
  static const _kInterval = 'report_interval';

  final SharedPreferences _prefs;

  String _baseUrl = '';
  String? _token;
  String? _refreshToken;
  String _email = '';
  String _role = 'admin';
  String _displayName = '';
  String? _stationId;
  double _minConf = 0.10;
  int _targetFps = 10;
  bool _autoReport = false;
  int _reportInterval = 2;

  List<Station> _stations = const [];
  bool _stationsLoaded = false;
  String? _lastError;

  // ------------------------------------------------------------------ 读

  String get baseUrl => _baseUrl;
  bool get hasServer => _baseUrl.isNotEmpty;
  bool get isLoggedIn => _token != null && _token!.isNotEmpty;
  String get email => _email;
  String get role => _role;
  String get displayName => _displayName;
  String? get stationId => _stationId;
  double get minConf => _minConf;
  int get targetFps => _targetFps;
  bool get autoReport => _autoReport;
  int get reportInterval => _reportInterval;
  List<Station> get stations => _stations;
  bool get stationsLoaded => _stationsLoaded;
  String? get lastError => _lastError;

  String get roleLabel => switch (_role) {
        'cleaner' => '保洁员',
        'grid' => '网格员',
        'property' => '物业',
        'admin' => '管理员',
        _ => _role,
      };

  String get userLabel => _displayName.isNotEmpty ? _displayName : (_email.isNotEmpty ? _email : '未登录');

  Station? get station {
    if (_stations.isEmpty) return null;
    return _stations.firstWhere(
      (s) => s.id == _stationId,
      orElse: () => _stations.first,
    );
  }

  /// 站点未显式选择时，用列表首个做默认，避免上报时 station_id 为空。
  String get effectiveStationId => station?.id ?? _stationId ?? '';

  ApiClient get api => ApiClient(
        baseUrl: ApiClient.normalizeBase(_baseUrl),
        token: _token,
        refreshToken: _refreshToken,
      );

  /// 当前应使用的昼夜档位：6:00-19:00 为 day，与 sim.StationSimulator 口径一致。
  String get phase {
    final h = DateTime.now().hour;
    return (h >= 6 && h < 19) ? 'day' : 'night';
  }

  // ------------------------------------------------------------------ 写

  Future<void> setServer(String raw) async {
    _baseUrl = raw.trim();
    await _prefs.setString(_kBaseUrl, _baseUrl);
    _stationsLoaded = false;
    _stations = const [];
    notifyListeners();
  }

  Future<void> saveSession({
    required String email,
    required String token,
    String? refreshToken,
    String role = 'cleaner',
    String displayName = '',
  }) async {
    _email = email;
    _token = token;
    _refreshToken = refreshToken;
    _role = role;
    _displayName = displayName;
    await _prefs.setString(_kEmail, email);
    await _prefs.setString(_kToken, token);
    if (refreshToken != null) await _prefs.setString(_kRefresh, refreshToken);
    await _prefs.setString(_kRole, role);
    await _prefs.setString(_kName, displayName);
    notifyListeners();
  }

  Future<void> logout() async {
    _token = null;
    _refreshToken = null;
    _displayName = '';
    await _prefs.remove(_kToken);
    await _prefs.remove(_kRefresh);
    await _prefs.remove(_kName);
    notifyListeners();
  }

  /// 工单视角：服务端按 case.role 过滤，切错角色会看到空列表。
  Future<void> setRole(String role) async {
    _role = role;
    await _prefs.setString(_kRole, role);
    notifyListeners();
  }

  Future<void> setStation(String id) async {
    _stationId = id;
    await _prefs.setString(_kStationId, id);
    notifyListeners();
  }

  Future<void> setMinConf(double v) async {
    _minConf = v;
    await _prefs.setDouble(_kMinConf, v);
    notifyListeners();
  }

  Future<void> setTargetFps(int v) async {
    _targetFps = v;
    await _prefs.setInt(_kFps, v);
    notifyListeners();
  }

  Future<void> setAutoReport(bool v) async {
    _autoReport = v;
    await _prefs.setBool(_kAutoReport, v);
    notifyListeners();
  }

  Future<void> setReportInterval(int v) async {
    _reportInterval = v;
    await _prefs.setInt(_kInterval, v);
    notifyListeners();
  }

  Future<void> refreshStations() async {
    if (!hasServer) {
      _lastError = '尚未配置服务端地址';
      notifyListeners();
      return;
    }
    try {
      final list = await api.stations();
      _stations = list.where((s) => !s.disabled).toList();
      _stationsLoaded = true;
      _lastError = null;
      if (_stations.isNotEmpty && !_stations.any((s) => s.id == _stationId)) {
        _stationId = _stations.first.id;
        await _prefs.setString(_kStationId, _stationId!);
      }
    } on ApiException catch (e) {
      _lastError = e.message;
    }
    notifyListeners();
  }

  void setError(String? message) {
    _lastError = message;
    notifyListeners();
  }
}
