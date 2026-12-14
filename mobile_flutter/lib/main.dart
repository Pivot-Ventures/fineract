import 'package:flutter/material.dart';

import 'demo/demo_store.dart';
import 'screens/portal_shell.dart';

import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import 'api/gateway_api.dart';
import 'brand/brand.dart';
import 'features/registration/application_status_screen.dart';
import 'features/registration/welcome_screen.dart';
import 'screens/login_screen.dart';
import 'screens/shell_screen.dart';
import 'state/app_state.dart';
import 'theme.dart';
import 'widgets/common.dart';

/// `--dart-define=DEMO=true`: run against the in-app fake backend (no gateway needed).
const bool kDemo = bool.fromEnvironment('DEMO');

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setSystemUIOverlayStyle(
    const SystemUiOverlayStyle(statusBarColor: Colors.transparent, statusBarIconBrightness: Brightness.dark),
  );
  final state = kDemo
      ? AppState(
          demo: true,
          api: GatewayApi(baseUrl: 'https://demo.invalid/mobile/api', client: (await demoBackend()).client()),
        )
      : AppState();
  runApp(MemberApp(state: state));
  await state.init();
}

class MemberApp extends StatefulWidget {
  const MemberApp({super.key, required this.state});
  final AppState state;

  @override
  State<MemberApp> createState() => _MemberAppState();
}

class _MemberAppState extends State<MemberApp> {
  final _navigatorKey = GlobalKey<NavigatorState>();

  @override
  void initState() {
    super.initState();
    // Locking or unlinking closes every pushed screen so nothing stays above the PIN screen.
    widget.state.onLocked = () => _navigatorKey.currentState?.popUntil((r) => r.isFirst);
  }

  @override
  Widget build(BuildContext context) {
    final brand = Brand.current;
    return ChangeNotifierProvider.value(
      value: widget.state,
      child: MaterialApp(
        navigatorKey: _navigatorKey,
        title: brand.name,
        debugShowCheckedModeBanner: false,
        theme: buildAppTheme(),
        // Keep UI dense — ignore oversized system font scale.
        builder: (context, child) {
          final mq = MediaQuery.of(context);
          final scaled = MediaQuery(
            data: mq.copyWith(textScaler: mq.textScaler.clamp(minScaleFactor: 0.90, maxScaleFactor: 1.0)),
            child: child ?? const SizedBox.shrink(),
          );
          // Web portal on a wide screen: signed-out screens sit beside a brand panel.
          final app = ListenableBuilder(
            listenable: widget.state,
            builder: (context, _) {
              final p = widget.state.phase;
              final signedOut = p == AuthPhase.needsActivation || p == AuthPhase.locked;
              if (brand.fonts.display == null || !signedOut || mq.size.width < kPortalBreakpoint) return scaled;
              return Material(child: AuthSplitFrame(child: scaled));
            },
          );
          if (!widget.state.demo) return app;
          return Banner(message: 'DEMO', location: BannerLocation.topEnd, child: app);
        },
        home: Consumer<AppState>(
          builder: (context, s, _) {
            switch (s.phase) {
              case AuthPhase.booting:
                return Scaffold(body: LoadingPane(label: 'Starting ${brand.shortName}…'));
              case AuthPhase.needsActivation:
                return const WelcomeScreen();
              case AuthPhase.locked:
                return const LoginScreen();
              case AuthPhase.applicant:
                return const ApplicationStatusScreen();
              case AuthPhase.unlocked:
                // Any touch postpones the idle auto-lock.
                return Listener(
                  behavior: HitTestBehavior.translucent,
                  onPointerDown: (_) => s.touch(),
                  child: const ShellScreen(),
                );
            }
          },
        ),
      ),
    );
  }
}
