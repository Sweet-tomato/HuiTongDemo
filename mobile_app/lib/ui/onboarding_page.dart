import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api_client.dart';
import '../core/app_state.dart';
import '../theme/app_theme.dart';
import 'widgets.dart';

/// 首次启动的接入页。
///
/// 顺序刻意做成「先探测、再要密码」：演示环境常常 `AUTH_ENABLED=false`，
/// 这时候强行让用户输账号只会白跑一趟。探测失败也不直接锁死，
/// 允许「仅保存地址」——现场网络抖动时，能先进界面比什么都重要。
class OnboardingPage extends StatefulWidget {
  const OnboardingPage({super.key, this.asSheet = false});

  final bool asSheet;

  @override
  State<OnboardingPage> createState() => _OnboardingPageState();
}

class _OnboardingPageState extends State<OnboardingPage> {
  final _server = TextEditingController(text: 'http://192.168.1.20:8020');
  final _email = TextEditingController(text: 'admin@demo.local');
  final _password = TextEditingController(text: 'huitong123');

  bool _busy = false;
  bool _needAuth = false;
  String? _probeResult;
  bool _probeOk = false;

  @override
  void initState() {
    super.initState();
    final state = context.read<AppState>();
    if (state.baseUrl.isNotEmpty) _server.text = state.baseUrl;
    if (state.email.isNotEmpty) _email.text = state.email;
  }

  @override
  void dispose() {
    _server.dispose();
    _email.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _probe() async {
    final raw = _server.text.trim();
    if (raw.isEmpty) {
      setState(() {
        _probeOk = false;
        _probeResult = '请先填写服务端地址';
      });
      return;
    }
    setState(() {
      _busy = true;
      _probeResult = null;
    });
    try {
      final api = ApiClient(baseUrl: ApiClient.normalizeBase(raw));
      final probe = await api.probeServer();
      if (!mounted) return;
      setState(() {
        _busy = false;
        _probeOk = true;
        _needAuth = probe.authEnabled;
        _probeResult = probe.authEnabled
            ? '已连通（${probe.latencyMs} ms）· 需要登录'
            : '已连通（${probe.latencyMs} ms）· 免登录模式';
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _probeOk = false;
        _needAuth = false;
        _probeResult = e is ApiException ? e.message : '连接失败：$e';
      });
    }
  }

  Future<void> _connect() async {
    final raw = _server.text.trim();
    if (raw.isEmpty) {
      showToast(context, '请填写服务端地址', error: true);
      return;
    }
    setState(() => _busy = true);
    final state = context.read<AppState>();
    try {
      await state.setServer(raw);
      final api = state.api;
      if (_needAuth || !_probeOk) {
        final needAuth = _needAuth || await api.authEnabled();
        if (needAuth) {
          final token = await api.login(_email.text.trim(), _password.text);
          try {
            final me = await api.me();
            await state.saveSession(
              email: me.email,
              token: token,
              refreshToken: api.refreshToken,
              role: me.role,
              displayName: me.displayName,
            );
          } catch (_) {
            // /users/me 不可用时仍然保留 token，角色回落到默认值
            await state.saveSession(
              email: _email.text.trim(),
              token: token,
              refreshToken: api.refreshToken,
            );
          }
        }
      }
      await state.refreshStations();
      if (!mounted) return;
      setState(() => _busy = false);
      // 根组件 watch 了 AppState，保存地址后会自动切到主界面；
      // 以 Sheet 形式打开时才需要显式关闭。
      if (widget.asSheet) {
        Navigator.of(context).pop(true);
      }
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() => _busy = false);
      showToast(context, e.message, error: true);
    } catch (e) {
      if (!mounted) return;
      setState(() => _busy = false);
      showToast(context, '接入失败：$e', error: true);
    }
  }

  @override
  Widget build(BuildContext context) {
    final content = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (!widget.asSheet) ...[
          const SizedBox(height: 20),
          Container(
            width: 54,
            height: 54,
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: [AppColors.primary, Color(0xFF1B9E77)],
              ),
              borderRadius: BorderRadius.circular(17),
              boxShadow: [
                BoxShadow(
                  color: AppColors.primary.withValues(alpha: 0.28),
                  blurRadius: 24,
                  offset: const Offset(0, 8),
                ),
              ],
            ),
            child: const Icon(Icons.lens_blur_rounded, color: Color(0xFF04231A), size: 27),
          ),
          const SizedBox(height: 22),
          const Text(
            '连接到调度中心',
            style: TextStyle(
              fontSize: 26,
              fontWeight: FontWeight.w700,
              letterSpacing: -0.8,
              color: AppColors.textPrimary,
            ),
          ),
          const SizedBox(height: 8),
          const Text(
            '端侧完成检测，仅在上报时与服务器通信。\n填写局域网地址即可开始。',
            style: TextStyle(fontSize: 13, height: 1.6, color: AppColors.textSecondary),
          ),
          const SizedBox(height: 28),
        ],
        const SectionHeader(title: '服务端地址', padding: EdgeInsets.only(bottom: 8)),
        TextField(
          controller: _server,
          keyboardType: TextInputType.url,
          autocorrect: false,
          style: const TextStyle(fontSize: 14, color: AppColors.textPrimary),
          decoration: InputDecoration(
            hintText: 'http://192.168.1.20:8020',
            prefixIcon: const Icon(Icons.dns_rounded, size: 19, color: AppColors.textTertiary),
            suffixIcon: _probeOk
                ? const Icon(Icons.check_circle_rounded, size: 19, color: AppColors.primary)
                : null,
          ),
        ),
        const SizedBox(height: 10),
        Row(
          children: [
            OutlinedButton(
              onPressed: _busy ? null : _probe,
              style: OutlinedButton.styleFrom(minimumSize: const Size(0, 42)),
              child: const Text('测试连接'),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                _probeResult ?? '支持 http:// 与 /api/v1 前缀，自动补全',
                style: TextStyle(
                  fontSize: 11.5,
                  height: 1.4,
                  color: _probeResult == null
                      ? AppColors.textTertiary
                      : (_probeOk ? AppColors.primary : AppColors.danger),
                ),
              ),
            ),
          ],
        ),
        if (_needAuth) ...[
          const SizedBox(height: 22),
          const SectionHeader(title: '账号', padding: EdgeInsets.only(bottom: 8)),
          TextField(
            controller: _email,
            keyboardType: TextInputType.emailAddress,
            autocorrect: false,
            style: const TextStyle(fontSize: 14, color: AppColors.textPrimary),
            decoration: const InputDecoration(
              hintText: '邮箱',
              prefixIcon: Icon(Icons.alternate_email_rounded, size: 19, color: AppColors.textTertiary),
            ),
          ),
          const SizedBox(height: 10),
          TextField(
            controller: _password,
            obscureText: true,
            style: const TextStyle(fontSize: 14, color: AppColors.textPrimary),
            decoration: const InputDecoration(
              hintText: '密码',
              prefixIcon: Icon(Icons.lock_outline_rounded, size: 19, color: AppColors.textTertiary),
            ),
          ),
        ],
        const SizedBox(height: 26),
        SizedBox(
          width: double.infinity,
          child: FilledButton(
            onPressed: _busy ? null : _connect,
            child: _busy
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF04231A)),
                  )
                : const Text('进入控制台'),
          ),
        ),
        if (!widget.asSheet) ...[
          const SizedBox(height: 14),
          const Center(
            child: Text(
              '未配置鉴权时会自动跳过账号校验',
              style: TextStyle(fontSize: 11, color: AppColors.textTertiary),
            ),
          ),
        ],
      ],
    );

    if (widget.asSheet) {
      return Padding(
        padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
        child: Container(
          decoration: const BoxDecoration(
            color: AppColors.surface,
            borderRadius: BorderRadius.vertical(top: Radius.circular(26)),
          ),
          padding: const EdgeInsets.fromLTRB(20, 14, 20, 26),
          child: SingleChildScrollView(child: content),
        ),
      );
    }

    return Scaffold(
      body: Container(
        decoration: const BoxDecoration(
          gradient: RadialGradient(
            center: Alignment(-0.6, -0.9),
            radius: 1.3,
            colors: [Color(0xFF10241E), AppColors.bg],
          ),
        ),
        child: SafeArea(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(22, 30, 22, 30),
            child: content,
          ),
        ),
      ),
    );
  }
}
