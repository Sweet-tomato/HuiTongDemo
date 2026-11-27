import 'dart:io';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:provider/provider.dart';

import '../core/api_client.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../theme/app_theme.dart';
import 'widgets.dart';

/// 工单页：只读列表 + 接单 + 处置回传。
/// 派单逻辑在服务端，端上不做任何状态推断——按钮是否可点由 status 决定，
/// 不猜「应该已经结束了」。
class TasksPage extends StatefulWidget {
  const TasksPage({super.key});

  @override
  State<TasksPage> createState() => _TasksPageState();
}

class _TasksPageState extends State<TasksPage> with AutomaticKeepAliveClientMixin {
  List<WorkCase> _cases = const [];
  bool _loading = false;
  String? _error;
  String _filter = 'all';
  String? _loadedRole;

  @override
  bool get wantKeepAlive => true;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    final state = context.read<AppState>();
    _loadedRole = state.role;
    if (!state.hasServer) {
      setState(() => _error = '尚未配置服务端');
      return;
    }
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final list = await state.api.tasks(role: state.role);
      if (!mounted) return;
      setState(() {
        _cases = [...list]..sort((a, b) => a.levelRank.compareTo(b.levelRank));
        _loading = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.message;
        _loading = false;
      });
    }
  }

  List<WorkCase> get _filtered => switch (_filter) {
        'high' => _cases.where((c) => c.level == 'high').toList(),
        'mid' => _cases.where((c) => c.level == 'mid').toList(),
        'low' => _cases.where((c) => c.level == 'low').toList(),
        _ => _cases,
      };

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final state = context.watch<AppState>();
    // 设置页切换「工单视角」后，这里要跟着换数据源，否则会一直显示旧角色的列表
    if (_loadedRole != null && _loadedRole != state.role) {
      _loadedRole = state.role;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _load();
      });
    }
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 6, 16, 0),
              child: Row(
                children: [
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text(
                        '待办工单',
                        style: TextStyle(
                          fontSize: 21,
                          fontWeight: FontWeight.w700,
                          letterSpacing: -0.6,
                          color: AppColors.textPrimary,
                        ),
                      ),
                      const SizedBox(height: 3),
                      Text(
                        '${state.roleLabel} · ${_cases.length} 条待处置',
                        style: const TextStyle(fontSize: 12, color: AppColors.textTertiary),
                      ),
                    ],
                  ),
                  const Spacer(),
                  IconButton(
                    onPressed: _loading ? null : _load,
                    icon: _loading
                        ? const SizedBox(
                            width: 18,
                            height: 18,
                            child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
                          )
                        : const Icon(Icons.refresh_rounded, size: 21),
                    style: IconButton.styleFrom(
                      backgroundColor: AppColors.surface,
                      side: const BorderSide(color: AppColors.border),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 14),
            SizedBox(
              height: 34,
              child: ListView(
                scrollDirection: Axis.horizontal,
                padding: const EdgeInsets.symmetric(horizontal: 16),
                children: [
                  _filterChip('all', '全部', _cases.length),
                  _filterChip('high', '紧急', _cases.where((c) => c.level == 'high').length),
                  _filterChip('mid', '一般', _cases.where((c) => c.level == 'mid').length),
                  _filterChip('low', '低', _cases.where((c) => c.level == 'low').length),
                ],
              ),
            ),
            const SizedBox(height: 6),
            Expanded(
              child: RefreshIndicator(
                onRefresh: _load,
                color: AppColors.primary,
                backgroundColor: AppColors.surface,
                child: _body(),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _body() {
    if (_error != null) {
      return ListView(
        children: [
          const SizedBox(height: 40),
          EmptyState(
            icon: Icons.cloud_off_rounded,
            title: '拿不到工单',
            subtitle: _error,
            action: OutlinedButton(onPressed: _load, child: const Text('重试')),
          ),
        ],
      );
    }
    if (_loading && _cases.isEmpty) {
      return const Center(
        child: SizedBox(
          width: 24,
          height: 24,
          child: CircularProgressIndicator(strokeWidth: 2.2, color: AppColors.primary),
        ),
      );
    }
    final items = _filtered;
    if (items.isEmpty) {
      return ListView(
        children: [
          const SizedBox(height: 40),
          EmptyState(
            icon: Icons.task_alt_rounded,
            title: '没有待处置工单',
            subtitle: _filter == 'all' ? '下拉可刷新' : '当前筛选条件下没有工单',
          ),
        ],
      );
    }
    return ListView.separated(
      padding: const EdgeInsets.fromLTRB(16, 10, 16, 24),
      itemCount: items.length,
      separatorBuilder: (_, _) => const SizedBox(height: 10),
      itemBuilder: (context, i) => _CaseCard(
        item: items[i],
        onTap: () => _openDetail(items[i]),
      ),
    );
  }

  Widget _filterChip(String key, String label, int count) {
    final active = _filter == key;
    return Padding(
      padding: const EdgeInsets.only(right: 8),
      child: GestureDetector(
        onTap: () => setState(() => _filter = key),
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 160),
          padding: const EdgeInsets.symmetric(horizontal: 13),
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: active ? AppColors.primary.withValues(alpha: 0.16) : AppColors.surface,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(
              color: active ? AppColors.primary.withValues(alpha: 0.4) : AppColors.border,
            ),
          ),
          child: Row(
            children: [
              Text(
                label,
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w600,
                  color: active ? AppColors.primary : AppColors.textSecondary,
                ),
              ),
              const SizedBox(width: 5),
              Text(
                '$count',
                style: TextStyle(
                  fontSize: 11.5,
                  fontWeight: FontWeight.w600,
                  color: active ? AppColors.primary.withValues(alpha: 0.75) : AppColors.textTertiary,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _openDetail(WorkCase item) async {
    final changed = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (_) => _CaseSheet(item: item),
    );
    if (changed == true) _load();
  }
}

class _CaseCard extends StatelessWidget {
  const _CaseCard({required this.item, required this.onTap});

  final WorkCase item;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final color = AppColors.forLevel(item.level);
    return Panel(
      padding: EdgeInsets.zero,
      onTap: onTap,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // 左侧短色条：列表快速扫读时，颜色比文字更快认出等级。
          // 不用通栏色条是为了避开 IntrinsicHeight —— 长列表里它的测量开销很可观。
          Container(
            width: 3.5,
            height: 44,
            margin: const EdgeInsets.only(left: 2, top: 15),
            decoration: BoxDecoration(
              color: color,
              borderRadius: BorderRadius.circular(2),
            ),
          ),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(11, 14, 14, 14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Pill(label: item.levelName.isEmpty ? item.level : item.levelName, color: color, filled: true, dense: true),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          item.stationName,
                          style: const TextStyle(fontSize: 11.5, color: AppColors.textTertiary),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      Text(
                        item.minutesAgoLabel,
                        style: const TextStyle(fontSize: 11, color: AppColors.textTertiary),
                      ),
                    ],
                  ),
                  const SizedBox(height: 9),
                  Text(
                    item.title,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontSize: 14.5,
                      height: 1.4,
                      fontWeight: FontWeight.w600,
                      color: AppColors.textPrimary,
                    ),
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      _meta(Icons.center_focus_strong_rounded, '${(item.avgConfidence * 100).toStringAsFixed(0)}%'),
                      const SizedBox(width: 12),
                      _meta(Icons.filter_none_rounded, '命中 ${item.hitFrames} 帧'),
                      if (item.duplicateCount > 0) ...[
                        const SizedBox(width: 12),
                        _meta(Icons.copy_all_rounded, '重复 ${item.duplicateCount}'),
                      ],
                      const Spacer(),
                      const Icon(Icons.chevron_right_rounded, size: 18, color: AppColors.textTertiary),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _meta(IconData icon, String text) => Row(
        children: [
          Icon(icon, size: 12, color: AppColors.textTertiary),
          const SizedBox(width: 4),
          Text(text, style: const TextStyle(fontSize: 11, color: AppColors.textTertiary)),
        ],
      );
}

/// 工单详情 + 处置。处置必须带照片：服务端的 handle 接口要求 photo_url/photo_base64，
/// 没有照片的「已处理」在业务上不可核销，这里也不给绕过的按钮。
class _CaseSheet extends StatefulWidget {
  const _CaseSheet({required this.item});

  final WorkCase item;

  @override
  State<_CaseSheet> createState() => _CaseSheetState();
}

class _CaseSheetState extends State<_CaseSheet> {
  final _note = TextEditingController();
  Map<String, dynamic>? _detail;
  bool _busy = false;
  String _action = '';

  @override
  void initState() {
    super.initState();
    _loadDetail();
  }

  @override
  void dispose() {
    _note.dispose();
    super.dispose();
  }

  Future<void> _loadDetail() async {
    final api = context.read<AppState>().api;
    try {
      final d = await api.caseDetail(widget.item.id);
      if (!mounted) return;
      setState(() => _detail = d);
    } catch (_) {
      // 详情失败不阻塞处置：列表数据已够用，时间轴只是补充
    }
  }

  Future<void> _ack() async {
    setState(() {
      _busy = true;
      _action = 'ack';
    });
    try {
      final state = context.read<AppState>();
      await state.api.ack(widget.item.id, operator: state.userLabel);
      if (!mounted) return;
      showToast(context, '已接单，工单状态已更新');
      Navigator.of(context).pop(true);
    } on ApiException catch (e) {
      if (mounted) showToast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _handle() async {
    final picker = ImagePicker();
    final shot = await picker.pickImage(
      source: ImageSource.camera,
      maxWidth: 1600,
      imageQuality: 82,
      preferredCameraDevice: CameraDevice.rear,
    );
    if (shot == null) return;
    if (!mounted) return;
    setState(() {
      _busy = true;
      _action = 'handle';
    });
    try {
      final state = context.read<AppState>();
      final bytes = await File(shot.path).readAsBytes();
      final url = await state.api.uploadCasePhoto(widget.item.id, bytes);
      await state.api.handle(
        widget.item.id,
        photoUrl: url,
        note: _note.text.trim(),
        operator: state.userLabel,
      );
      if (!mounted) return;
      showToast(context, '已提交处置，等待复检');
      Navigator.of(context).pop(true);
    } on ApiException catch (e) {
      if (mounted) showToast(context, e.message, error: true);
    } catch (e) {
      if (mounted) showToast(context, '提交失败：$e', error: true);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final item = widget.item;
    final color = AppColors.forLevel(item.level);
    final timeline = ((_detail?['timeline'] as List?) ?? const [])
        .whereType<Map>()
        .map((e) => Map<String, dynamic>.from(e))
        .toList();

    return DraggableScrollableSheet(
      initialChildSize: 0.78,
      minChildSize: 0.5,
      maxChildSize: 0.94,
      expand: false,
      builder: (context, scrollController) => Container(
        decoration: const BoxDecoration(
          color: AppColors.surface,
          borderRadius: BorderRadius.vertical(top: Radius.circular(26)),
        ),
        child: ListView(
          controller: scrollController,
          padding: const EdgeInsets.fromLTRB(18, 10, 18, 26),
          children: [
            Center(
              child: Container(
                width: 38,
                height: 4,
                decoration: BoxDecoration(
                  color: AppColors.borderStrong,
                  borderRadius: BorderRadius.circular(2),
                ),
              ),
            ),
            const SizedBox(height: 18),
            Row(
              children: [
                Pill(label: item.levelName.isEmpty ? item.level : item.levelName, color: color, filled: true),
                const SizedBox(width: 8),
                Pill(label: item.statusName.isEmpty ? item.status : item.statusName, color: AppColors.textSecondary),
              ],
            ),
            const SizedBox(height: 12),
            Text(
              item.title,
              style: const TextStyle(
                fontSize: 19,
                height: 1.35,
                fontWeight: FontWeight.w700,
                letterSpacing: -0.4,
                color: AppColors.textPrimary,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              '${item.stationName} · ${item.minutesAgoLabel}',
              style: const TextStyle(fontSize: 12.5, color: AppColors.textTertiary),
            ),
            const SizedBox(height: 18),
            Panel(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
              child: Column(
                children: [
                  _kv('事件类型', item.eventName),
                  _kv('平均置信度', '${(item.avgConfidence * 100).toStringAsFixed(1)}%'),
                  _kv('命中帧数', '${item.hitFrames} 帧'),
                  _kv('派单对象', item.assignee.isEmpty ? item.stationName : item.assignee),
                  if (item.escalationDueAt != null) _kv('升级时限', item.escalationDueAt!),
                ],
              ),
            ),
            if (item.verdictSummary.isNotEmpty) ...[
              const SizedBox(height: 12),
              Panel(
                padding: const EdgeInsets.all(14),
                color: AppColors.surfaceAlt,
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Icon(Icons.auto_awesome_rounded, size: 15, color: AppColors.secondary),
                    const SizedBox(width: 9),
                    Expanded(
                      child: Text(
                        item.verdictSummary,
                        style: const TextStyle(fontSize: 12.5, height: 1.55, color: AppColors.textSecondary),
                      ),
                    ),
                  ],
                ),
              ),
            ],
            if (timeline.isNotEmpty) ...[
              const SizedBox(height: 20),
              const SectionHeader(title: '处置时间轴', padding: EdgeInsets.only(bottom: 10)),
              Panel(
                padding: const EdgeInsets.fromLTRB(16, 14, 16, 14),
                child: Column(
                  children: [
                    for (var i = 0; i < timeline.length; i++)
                      _timelineRow(timeline[i], isLast: i == timeline.length - 1),
                  ],
                ),
              ),
            ],
            const SizedBox(height: 20),
            const SectionHeader(title: '处置说明', padding: EdgeInsets.only(bottom: 8)),
            TextField(
              controller: _note,
              maxLines: 2,
              maxLength: 200,
              style: const TextStyle(fontSize: 13.5, color: AppColors.textPrimary),
              decoration: const InputDecoration(
                hintText: '例如：已清理散落垃圾并复位垃圾桶',
                counterText: '',
              ),
            ),
            const SizedBox(height: 16),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton(
                    onPressed: _busy ? null : _ack,
                    child: _busy && _action == 'ack'
                        ? const SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.textPrimary),
                          )
                        : const Text('接单'),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  flex: 2,
                  child: FilledButton.icon(
                    onPressed: _busy ? null : _handle,
                    icon: _busy && _action == 'handle'
                        ? const SizedBox(
                            width: 15,
                            height: 15,
                            child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF04231A)),
                          )
                        : const Icon(Icons.photo_camera_rounded, size: 18),
                    label: const Text('拍照并提交处置'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            const Text(
              '提交后服务端会做复检，未通过将回退整改',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 11, color: AppColors.textTertiary),
            ),
          ],
        ),
      ),
    );
  }

  Widget _kv(String k, String v) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 9),
        child: Row(
          children: [
            Text(k, style: const TextStyle(fontSize: 12.5, color: AppColors.textTertiary)),
            const Spacer(),
            Flexible(
              child: Text(
                v,
                textAlign: TextAlign.right,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
              ),
            ),
          ],
        ),
      );

  Widget _timelineRow(Map<String, dynamic> entry, {required bool isLast}) {
    final label = (entry['label'] ?? entry['action'] ?? entry['event'] ?? '状态变更').toString();
    final at = (entry['at'] ?? entry['ts'] ?? entry['created_at'] ?? '').toString();
    final note = (entry['note'] ?? entry['detail'] ?? '').toString();
    // 用 Stack 画竖线而不是 Column+Expanded：竖线需要撑满整行高度，
    // 而整行高度由文字决定，Expanded 在无界高度里会抛异常。
    return Stack(
      children: [
        if (!isLast)
          Positioned(
            left: 3,
            top: 13,
            bottom: 0,
            child: Container(width: 1, color: AppColors.border),
          ),
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: 7,
              height: 7,
              margin: const EdgeInsets.only(top: 5),
              decoration: const BoxDecoration(color: AppColors.primary, shape: BoxShape.circle),
            ),
            const SizedBox(width: 11),
            Expanded(
              child: Padding(
                padding: EdgeInsets.only(bottom: isLast ? 0 : 14),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            label,
                            style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
                          ),
                        ),
                        if (at.isNotEmpty)
                          Text(
                            at.length > 16 ? at.substring(11, 16) : at,
                            style: const TextStyle(fontSize: 10.5, color: AppColors.textTertiary),
                          ),
                      ],
                    ),
                    if (note.isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(top: 2),
                        child: Text(
                          note,
                          style: const TextStyle(fontSize: 11.5, color: AppColors.textTertiary),
                        ),
                      ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ],
    );
  }
}
