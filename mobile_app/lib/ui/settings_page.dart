import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api_client.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../edge/edge_engine.dart';
import '../theme/app_theme.dart';
import 'onboarding_page.dart';
import 'widgets.dart';

/// 设置页。所有可调项都直接影响推理链路，因此每项旁边都写清「改了会怎样」，
/// 而不是只给一个滑块——现场调参的人需要知道往哪边拧。
class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> with AutomaticKeepAliveClientMixin {
  bool _probing = false;
  String? _probeMsg;
  bool _probeOk = false;

  @override
  bool get wantKeepAlive => true;

  Future<void> _probe() async {
    final state = context.read<AppState>();
    if (!state.hasServer) return;
    setState(() {
      _probing = true;
      _probeMsg = null;
    });
    try {
      final ms = await state.api.probe();
      await state.refreshStations();
      if (!mounted) return;
      setState(() {
        _probing = false;
        _probeOk = true;
        _probeMsg = '连接正常 · 往返 $ms';
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _probing = false;
        _probeOk = false;
        _probeMsg = e.message;
      });
    }
  }

  Future<void> _openOnboarding() async {
    await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (_) => const OnboardingPage(asSheet: true),
    );
    if (!mounted) return;
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final state = context.watch<AppState>();
    final info = EdgeEngine.instance.info;
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(16, 6, 16, 32),
          children: [
            const Text(
              '设置',
              style: TextStyle(
                fontSize: 21,
                fontWeight: FontWeight.w700,
                letterSpacing: -0.6,
                color: AppColors.textPrimary,
              ),
            ),
            const SizedBox(height: 3),
            const Text(
              '端侧推理与调度中心参数',
              style: TextStyle(fontSize: 12, color: AppColors.textTertiary),
            ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 连接
            const SectionHeader(title: '调度中心'),
            Panel(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Container(
                        width: 34,
                        height: 34,
                        decoration: BoxDecoration(
                          color: AppColors.surfaceAlt,
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Icon(
                          state.hasServer ? Icons.dns_rounded : Icons.dns_outlined,
                          size: 17,
                          color: state.hasServer ? AppColors.primary : AppColors.textTertiary,
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              state.baseUrl.isEmpty ? '未配置' : state.baseUrl,
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w500,
                                color: AppColors.textPrimary,
                              ),
                              overflow: TextOverflow.ellipsis,
                            ),
                            const SizedBox(height: 2),
                            Text(
                              state.hasServer
                                  ? '${state.stations.length} 个站点 · ${state.phase == "day" ? "日间档" : "夜间档"}'
                                  : '点「重新配置」填写局域网地址',
                              style: const TextStyle(fontSize: 11.5, color: AppColors.textTertiary),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(width: 8),
                      TextButton(
                        onPressed: _openOnboarding,
                        child: const Text('重新配置'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: _probing ? null : _probe,
                          icon: _probing
                              ? const SizedBox(
                                  width: 14,
                                  height: 14,
                                  child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.textPrimary),
                                )
                              : const Icon(Icons.wifi_tethering_rounded, size: 17),
                          label: const Text('测试链路'),
                          style: OutlinedButton.styleFrom(minimumSize: const Size(0, 42)),
                        ),
                      ),
                      if (_probeMsg != null) ...[
                        const SizedBox(width: 10),
                        Expanded(
                          child: Text(
                            _probeMsg!,
                            style: TextStyle(
                              fontSize: 11.5,
                              height: 1.4,
                              color: _probeOk ? AppColors.primary : AppColors.danger,
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                ],
              ),
            ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 账号
            SectionHeader(
              title: '账号',
              trailing: state.hasServer
                  ? TextButton(
                      onPressed: () async {
                        await state.logout();
                        if (context.mounted) _openOnboarding();
                      },
                      child: const Text('切换账号'),
                    )
                  : null,
            ),
            Panel(
              padding: const EdgeInsets.all(16),
              child: Row(
                children: [
                  Container(
                    width: 40,
                    height: 40,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: AppColors.primary.withValues(alpha: 0.14),
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: Text(
                      state.userLabel.isEmpty ? '?' : state.userLabel.substring(0, 1).toUpperCase(),
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w700,
                        color: AppColors.primary,
                      ),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          state.userLabel,
                          style: const TextStyle(
                            fontSize: 13.5,
                            fontWeight: FontWeight.w600,
                            color: AppColors.textPrimary,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          state.isLoggedIn ? '已登录 · ${state.roleLabel}' : '免登录模式',
                          style: const TextStyle(fontSize: 11.5, color: AppColors.textTertiary),
                        ),
                      ],
                    ),
                  ),
                  if (state.isLoggedIn)
                    const Pill(label: 'JWT', color: AppColors.primary, filled: true, dense: true),
                ],
              ),
            ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 工单视角
            const SectionHeader(title: '工单视角'),
            Panel(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      for (final r in const ['cleaner', 'grid', 'property', 'admin'])
                        Expanded(
                          child: Padding(
                            padding: const EdgeInsets.symmetric(horizontal: 2),
                            child: _roleChip(state, r),
                          ),
                        ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  const Text(
                    '服务端按工单归属角色过滤，切到没有工单的角色会看到空列表',
                    style: TextStyle(fontSize: 10.5, color: AppColors.textTertiary),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 站点
            const SectionHeader(title: '当前站点'),            if (state.stations.isEmpty)
              Panel(
                padding: const EdgeInsets.all(16),
                child: Row(
                  children: [
                    const Icon(Icons.location_off_rounded, size: 17, color: AppColors.textTertiary),
                    const SizedBox(width: 10),
                    const Expanded(
                      child: Text(
                        '还没有拿到站点列表，先测试链路',
                        style: TextStyle(fontSize: 12.5, color: AppColors.textSecondary),
                      ),
                    ),
                    TextButton(onPressed: _probe, child: const Text('拉取')),
                  ],
                ),
              )
            else
              Panel(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
                child: Column(
                  children: [
                    for (final s in state.stations) _stationRow(state, s),
                  ],
                ),
              ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 推理
            const SectionHeader(title: '端侧推理'),
            Panel(
              padding: const EdgeInsets.fromLTRB(16, 14, 16, 18),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  _sliderRow(
                    label: '置信度下限',
                    value: state.minConf,
                    min: 0.03,
                    max: 0.60,
                    display: '${(state.minConf * 100).toStringAsFixed(0)}%',
                    hint: '只影响叠框显示，不改变模型内部阈值',
                    onChanged: (v) => state.setMinConf(v),
                  ),
                  const SizedBox(height: 16),
                  _sliderRow(
                    label: '目标帧率',
                    value: state.targetFps.toDouble(),
                    min: 2,
                    max: 20,
                    divisions: 18,
                    display: '${state.targetFps} FPS',
                    hint: '超过手机推理吞吐的设定没有意义，只会被丢帧',
                    onChanged: (v) => state.setTargetFps(v.round()),
                  ),
                  const Divider(height: 26),
                  Row(
                    children: [
                      const Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              '自动上报',
                              style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
                            ),
                            SizedBox(height: 2),
                            Text(
                              '按间隔抓拍并上报，服务端负责去重与建单',
                              style: TextStyle(fontSize: 11, color: AppColors.textTertiary),
                            ),
                          ],
                        ),
                      ),
                      Switch(value: state.autoReport, onChanged: (v) => state.setAutoReport(v)),
                    ],
                  ),
                  if (state.autoReport) ...[
                    const SizedBox(height: 10),
                    _sliderRow(
                      label: '上报间隔',
                      value: state.reportInterval.toDouble(),
                      min: 2,
                      max: 30,
                      divisions: 28,
                      display: '${state.reportInterval} 秒',
                      hint: '间隔过短会产生大量重复工单',
                      onChanged: (v) => state.setReportInterval(v.round()),
                    ),
                  ],
                ],
              ),
            ),
            const SizedBox(height: 20),

            // ---------------------------------------------------------- 模型
            const SectionHeader(title: '模型'),
            Panel(
              padding: const EdgeInsets.all(16),
              child: Column(
                children: [
                  _modelRow('模型文件', info?.model ?? '未加载'),
                  _modelRow('执行后端', info?.provider ?? '—'),
                  _modelRow('加载耗时', info == null ? '—' : '${info.loadMs} ms'),
                  _modelRow('输入 / 输出', info == null ? '—' : '${info.input} → ${info.output}'),
                  _modelRow('类别', '散落垃圾 / 垃圾桶 / 溢出'),
                  const SizedBox(height: 6),
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          info == null
                              ? '进入监控页会自动加载模型'
                              : '口径与 HuiTongDemo/mobile 完全一致：letterbox 640、NMS IoU 0.70',
                          style: const TextStyle(fontSize: 11, height: 1.5, color: AppColors.textTertiary),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
            const SizedBox(height: 22),
            const Center(
              child: Text(
                '汇通 · 端侧巡检  1.0.0',
                style: TextStyle(fontSize: 11, color: AppColors.textTertiary),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _roleChip(AppState state, String role) {
    final active = state.role == role;
    final label = switch (role) {
      'cleaner' => '保洁',
      'grid' => '网格',
      'property' => '物业',
      'admin' => '管理员',
      _ => role,
    };
    return GestureDetector(
      onTap: () => state.setRole(role),
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 160),
        height: 36,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: active ? AppColors.primary.withValues(alpha: 0.16) : AppColors.surfaceAlt,
          borderRadius: BorderRadius.circular(10),
          border: Border.all(
            color: active ? AppColors.primary.withValues(alpha: 0.45) : AppColors.border,
          ),
        ),
        child: Text(
          label,
          style: TextStyle(
            fontSize: 12.5,
            fontWeight: active ? FontWeight.w600 : FontWeight.w500,
            color: active ? AppColors.primary : AppColors.textSecondary,
          ),
        ),
      ),
    );
  }

  Widget _stationRow(AppState state, Station s) {
    final active = state.effectiveStationId == s.id;
    return InkWell(
      onTap: () => state.setStation(s.id),
      borderRadius: BorderRadius.circular(10),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 11),
        child: Row(
          children: [
            Icon(
              active ? Icons.radio_button_checked_rounded : Icons.radio_button_unchecked_rounded,
              size: 17,
              color: active ? AppColors.primary : AppColors.textTertiary,
            ),
            const SizedBox(width: 11),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    s.name,
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: active ? FontWeight.w600 : FontWeight.w500,
                      color: active ? AppColors.textPrimary : AppColors.textSecondary,
                    ),
                  ),
                  const SizedBox(height: 1),
                  Text(
                    '${s.address.isEmpty ? s.camera : s.address} · 负荷 ${(s.fillRatio * 100).toStringAsFixed(0)}%',
                    style: const TextStyle(fontSize: 10.5, color: AppColors.textTertiary),
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
            if (s.openCases > 0)
              Pill(label: '${s.openCases} 单', color: AppColors.warn, filled: true, dense: true),
          ],
        ),
      ),
    );
  }

  Widget _sliderRow({
    required String label,
    required double value,
    required double min,
    required double max,
    required String display,
    required String hint,
    int? divisions,
    required ValueChanged<double> onChanged,
  }) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Text(
              label,
              style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
            ),
            const Spacer(),
            Text(
              display,
              style: const TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w600,
                color: AppColors.primary,
                fontFeatures: [FontFeature.tabularFigures()],
              ),
            ),
          ],
        ),
        SliderTheme(
          data: SliderTheme.of(context).copyWith(
            trackHeight: 3,
            overlayShape: const RoundSliderOverlayShape(overlayRadius: 16),
          ),
          child: Slider(
            value: value.clamp(min, max),
            min: min,
            max: max,
            divisions: divisions,
            onChanged: onChanged,
          ),
        ),
        Text(hint, style: const TextStyle(fontSize: 10.5, color: AppColors.textTertiary)),
      ],
    );
  }

  Widget _modelRow(String k, String v) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(
          children: [
            Text(k, style: const TextStyle(fontSize: 12, color: AppColors.textTertiary)),
            const Spacer(),
            Flexible(
              child: Text(
                v,
                textAlign: TextAlign.right,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: AppColors.textPrimary),
              ),
            ),
          ],
        ),
      );
}
