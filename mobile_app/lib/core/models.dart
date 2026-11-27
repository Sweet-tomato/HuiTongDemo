/// 服务端契约的 Dart 镜像。
///
/// 字段名严格对齐 `app/api/schemas.py` 与 `app/pipeline.py::detection_payload`，
/// 不做驼峰转换——多一层映射就多一处漂移点，联调时最难排查的正是这种静默不匹配。
library;

int _asInt(dynamic v, [int fallback = 0]) {
  if (v is int) return v;
  if (v is num) return v.toInt();
  if (v is String) return int.tryParse(v) ?? fallback;
  return fallback;
}

double _asDouble(dynamic v, [double fallback = 0]) {
  if (v is num) return v.toDouble();
  if (v is String) return double.tryParse(v) ?? fallback;
  return fallback;
}

String _asString(dynamic v, [String fallback = '']) =>
    v == null ? fallback : v.toString();

/// 站点。`/stations` 直出。
class Station {
  const Station({
    required this.id,
    required this.name,
    required this.address,
    required this.camera,
    required this.online,
    required this.fillRatio,
    required this.phase,
    required this.openCases,
    required this.disabled,
    this.cleaner = '',
    this.gridMember = '',
  });

  final String id;
  final String name;
  final String address;
  final String camera;
  final bool online;
  final double fillRatio;
  final String phase;
  final int openCases;
  final bool disabled;
  final String cleaner;
  final String gridMember;

  factory Station.fromMap(Map<String, dynamic> m) => Station(
        id: _asString(m['id']),
        name: _asString(m['name']),
        address: _asString(m['address']),
        camera: _asString(m['camera']),
        online: m['online'] == true,
        fillRatio: _asDouble(m['fill_ratio']),
        phase: _asString(m['phase'], 'day'),
        openCases: _asInt(m['open_cases']),
        disabled: m['disabled'] == true,
        cleaner: _asString(m['cleaner']),
        gridMember: _asString(m['grid_member']),
      );

  String get shortName => name.length <= 12 ? name : '${name.substring(0, 12)}…';
}

/// 工单。`/tasks` 的 `tasks[]` 直出。
class WorkCase {
  const WorkCase({
    required this.id,
    required this.stationId,
    required this.stationName,
    required this.eventType,
    required this.eventName,
    required this.level,
    required this.levelName,
    required this.status,
    required this.statusName,
    required this.title,
    required this.createdAt,
    this.assignee = '',
    this.hitFrames = 0,
    this.avgConfidence = 0,
    this.duplicateCount = 0,
    this.escalationDueAt,
    this.verdictSummary = '',
  });

  final String id;
  final String stationId;
  final String stationName;
  final String eventType;
  final String eventName;
  final String level;
  final String levelName;
  final String status;
  final String statusName;
  final String title;
  final String createdAt;
  final String assignee;
  final int hitFrames;
  final double avgConfidence;
  final int duplicateCount;
  final String? escalationDueAt;
  final String verdictSummary;

  factory WorkCase.fromMap(Map<String, dynamic> m) {
    final verdict = m['verdict'];
    return WorkCase(
      id: _asString(m['id']),
      stationId: _asString(m['station_id']),
      stationName: _asString(m['station_name']),
      eventType: _asString(m['event_type']),
      eventName: _asString(m['event_name']),
      level: _asString(m['level'], 'low'),
      levelName: _asString(m['level_name']),
      status: _asString(m['status'], 'open'),
      statusName: _asString(m['status_name']),
      title: _asString(m['title']),
      createdAt: _asString(m['created_at']),
      assignee: _asString(m['assignee']),
      hitFrames: _asInt(m['hit_frames']),
      avgConfidence: _asDouble(m['avg_confidence']),
      duplicateCount: _asInt(m['duplicate_count']),
      escalationDueAt: m['escalation_due_at']?.toString(),
      verdictSummary: verdict is Map ? _asString(verdict['summary']) : '',
    );
  }

  DateTime? get createdTime => DateTime.tryParse(createdAt)?.toLocal();

  /// 工单等级语义：high 需立刻到场，mid 当日闭环，low 可并入下一轮。
  int get levelRank => switch (level) {
        'high' => 0,
        'mid' => 1,
        _ => 2,
      };

  String get minutesAgoLabel {
    final t = createdTime;
    if (t == null) return '—';
    final diff = DateTime.now().difference(t);
    if (diff.inMinutes < 1) return '刚刚';
    if (diff.inMinutes < 60) return '${diff.inMinutes} 分钟前';
    if (diff.inHours < 24) return '${diff.inHours} 小时前';
    return '${diff.inDays} 天前';
  }
}

/// 端侧一帧的检测结果。与 Kotlin `YoloEngine.Detection` + `BoxCluster.Box` 同构。
class EdgeDetection {
  const EdgeDetection({
    required this.cls,
    required this.conf,
    required this.x1,
    required this.y1,
    required this.x2,
    required this.y2,
    this.members = 1,
  });

  final int cls;
  final double conf;
  final double x1;
  final double y1;
  final double x2;
  final double y2;
  final int members;

  factory EdgeDetection.fromMap(Map<dynamic, dynamic> m) => EdgeDetection(
        cls: _asInt(m['cls']),
        conf: _asDouble(m['conf']),
        x1: _asDouble(m['x1']),
        y1: _asDouble(m['y1']),
        x2: _asDouble(m['x2']),
        y2: _asDouble(m['y2']),
        members: _asInt(m['members'], 1),
      );

  static const List<String> classLabels = ['散落垃圾', '垃圾桶', '溢出'];
  static const List<String> classKeys = ['litter', 'bin', 'overflow'];

  String get label => cls >= 0 && cls < classLabels.length ? classLabels[cls] : '目标';

  /// 面积比：用于「画面里最大目标占多大」这类一眼可读的指标。
  double get area => ((x2 - x1).abs()) * ((y2 - y1).abs());
}

/// 一帧推理的统计。
class FrameResult {
  const FrameResult({
    required this.boxes,
    required this.inferMs,
    required this.totalMs,
  });

  final List<EdgeDetection> boxes;
  final double inferMs;
  final double totalMs;

  int countOf(int cls) => boxes.where((b) => b.cls == cls).length;

  static const empty = FrameResult(boxes: [], inferMs: 0, totalMs: 0);
}

/// 模型自述信息，来自 Kotlin `YoloEngine.summary()`。
class ModelInfo {
  const ModelInfo({
    required this.model,
    required this.provider,
    required this.loadMs,
    required this.input,
    required this.output,
    required this.labels,
  });

  final String model;
  final String provider;
  final int loadMs;
  final String input;
  final String output;
  final List<String> labels;

  factory ModelInfo.fromMap(Map<dynamic, dynamic> m) => ModelInfo(
        model: _asString(m['model'], 'unknown.onnx'),
        provider: _asString(m['provider'], 'CPU'),
        loadMs: _asInt(m['loadMs']),
        input: _asString(m['input'], '1x3x640x640'),
        output: _asString(m['output'], '1x7x8400'),
        labels: (m['labels'] as List?)?.map((e) => e.toString()).toList() ?? const [],
      );
}

class AuthProfile {
  const AuthProfile({
    required this.email,
    required this.role,
    required this.roleName,
    required this.displayName,
    required this.isSuperuser,
  });

  final String email;
  final String role;
  final String roleName;
  final String displayName;
  final bool isSuperuser;

  factory AuthProfile.fromMap(Map<String, dynamic> m) => AuthProfile(
        email: _asString(m['email']),
        role: _asString(m['role'], 'cleaner'),
        roleName: _asString(m['role_name']),
        displayName: _asString(m['display_name']),
        isSuperuser: m['is_superuser'] == true,
      );

  String get label => displayName.isNotEmpty ? displayName : email;
}
