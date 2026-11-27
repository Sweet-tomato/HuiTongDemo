import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'core/app_state.dart';
import 'theme/app_theme.dart';
import 'ui/live_page.dart';
import 'ui/onboarding_page.dart';
import 'ui/settings_page.dart';
import 'ui/tasks_page.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  // 整个 App 锁竖屏：叠框坐标按竖屏像素映射，横屏会让「预览比例」与
  // 「传感器输出比例」的换算多一层分支，收益只是全屏看预览，不值得。
  await SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
  SystemChrome.setSystemUIOverlayStyle(const SystemUiOverlayStyle(
    statusBarColor: Colors.transparent,
    statusBarIconBrightness: Brightness.light,
    systemNavigationBarColor: AppColors.surface,
    systemNavigationBarIconBrightness: Brightness.light,
  ));
  final prefs = await SharedPreferences.getInstance();
  runApp(HuitongApp(prefs: prefs));
}

class HuitongApp extends StatelessWidget {
  const HuitongApp({super.key, required this.prefs});

  final SharedPreferences prefs;

  @override
  Widget build(BuildContext context) {
    return ChangeNotifierProvider<AppState>(
      create: (_) => AppState(prefs),
      child: MaterialApp(
        title: '汇通 · 端侧巡检',
        debugShowCheckedModeBanner: false,
        theme: AppTheme.dark(),
        // 页面切换统一走淡入 + 轻微位移，比 Material 默认的横向滑动更贴合
        // 「仪表盘」的气质，也不会在频繁切标签时分散注意力。
        themeAnimationDuration: const Duration(milliseconds: 220),
        home: const _RootGate(),
      ),
    );
  }
}

/// 根路由：没有服务端地址就先接入。AppState 变更会自动重建，
/// 因此接入成功后不需要手动导航。
class _RootGate extends StatelessWidget {
  const _RootGate();

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return AnimatedSwitcher(
      duration: const Duration(milliseconds: 320),
      switchInCurve: Curves.easeOutCubic,
      child: state.hasServer
          ? const HomeShell(key: ValueKey('shell'))
          : const OnboardingPage(key: ValueKey('onboarding')),
    );
  }
}

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _index = 0;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: IndexedStack(
        index: _index,
        children: [
          LivePage(isActive: _index == 0),
          const TasksPage(),
          const SettingsPage(),
        ],
      ),
      bottomNavigationBar: Container(
        decoration: const BoxDecoration(
          border: Border(top: BorderSide(color: AppColors.border)),
        ),
        child: NavigationBar(
          selectedIndex: _index,
          onDestinationSelected: (i) => setState(() => _index = i),
          destinations: const [
            NavigationDestination(
              icon: Icon(Icons.center_focus_strong_outlined),
              selectedIcon: Icon(Icons.center_focus_strong_rounded),
              label: '监控',
            ),
            NavigationDestination(
              icon: Icon(Icons.assignment_outlined),
              selectedIcon: Icon(Icons.assignment_rounded),
              label: '工单',
            ),
            NavigationDestination(
              icon: Icon(Icons.tune_outlined),
              selectedIcon: Icon(Icons.tune_rounded),
              label: '设置',
            ),
          ],
        ),
      ),
    );
  }
}
