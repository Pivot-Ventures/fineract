import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../brand/brand.dart';
import '../widgets/ui.dart';
import '../features/content/content_screens.dart';
import '../features/dashboard/dashboard_screens.dart';
import '../features/dashboard/member_dashboard.dart';
import '../features/feature_entry.dart';
import '../features/notifications/push_service.dart';
import '../features/payments/payments_hub_screen.dart';
import '../features/registry.dart';
import '../state/app_state.dart';
import '../theme.dart';
import '../widgets/common.dart';
import 'channel_screens.dart';
import 'deposit_screen.dart';
import 'home_screen.dart';
import 'loans_screen.dart';
import 'more_screen.dart';
import 'portal_shell.dart';
import 'statement_screen.dart';
import 'transfer_screen.dart';

/// One bottom-bar tab.
class ShellTab {
  const ShellTab(this.route, this.spec);
  final String route;
  final NavSpec spec;
}

/// Tabs per brand. Pivosacc keeps its banking layout (Deposit FAB); Zera centres on the
/// Scheme dashboard with a Pay FAB (fees, shares, savings).
List<ShellTab> leftTabs(Brand b) => b.id == 'zera'
    ? [
        ShellTab(
          'home',
          NavSpec('Home', Icons.home_outlined, Icons.home_rounded, PivoColors.navHome, PivoColors.navHomeMuted),
        ),
        // Zera: one brand green for every tab (the website uses a single accent), flame orange for Inbox.
        ShellTab(
          'savings',
          NavSpec(
            'Savings',
            Icons.savings_outlined,
            Icons.savings_rounded,
            PivoColors.navHome,
            PivoColors.navHomeMuted,
          ),
        ),
      ]
    : [
        ShellTab(
          'home',
          NavSpec('Home', Icons.home_outlined, Icons.home_rounded, PivoColors.navHome, PivoColors.navHomeMuted),
        ),
        const ShellTab(
          'transfer',
          NavSpec(
            'Transfer',
            Icons.swap_horiz_rounded,
            Icons.swap_horiz_rounded,
            PivoColors.navTransfer,
            PivoColors.navTransferMuted,
          ),
        ),
      ];

List<ShellTab> rightTabs(Brand b) => b.id == 'zera'
    ? [
        ShellTab(
          'inbox',
          NavSpec(
            'Inbox',
            Icons.notifications_outlined,
            Icons.notifications_rounded,
            PivoColors.highlight,
            PivoColors.navHomeMuted,
          ),
        ),
        ShellTab(
          'more',
          NavSpec(
            'More',
            Icons.grid_view_outlined,
            Icons.grid_view_rounded,
            PivoColors.navHome,
            PivoColors.navHomeMuted,
          ),
        ),
      ]
    : const [
        ShellTab(
          'bills',
          NavSpec(
            'Bills',
            Icons.receipt_long_outlined,
            Icons.receipt_long_rounded,
            PivoColors.navBills,
            PivoColors.navBillsMuted,
          ),
        ),
        ShellTab(
          'loans',
          NavSpec('Loans', Icons.percent_rounded, Icons.percent_rounded, PivoColors.navLoans, PivoColors.navLoansMuted),
        ),
        ShellTab(
          'more',
          NavSpec(
            'More',
            Icons.grid_view_outlined,
            Icons.grid_view_rounded,
            PivoColors.navMore,
            PivoColors.navMoreMuted,
          ),
        ),
      ];

class ShellScreen extends StatefulWidget {
  const ShellScreen({super.key});
  @override
  State<ShellScreen> createState() => _ShellScreenState();
}

class _ShellScreenState extends State<ShellScreen> {
  String _route = 'home';
  int _tab = 0;

  Brand get _brand => Brand.current;
  bool get _zera => _brand.id == 'zera';
  List<String> get _tabs => [...leftTabs(_brand), ...rightTabs(_brand)].map((t) => t.route).toList();

  /// The centre button: Deposit (Pivosacc) or Pay (Zera).
  String get _fabRoute => _zera ? 'pay' : 'deposit';

  @override
  void initState() {
    super.initState();
    pushInbox.addListener(_onPush);
    WidgetsBinding.instance.addPostFrameCallback((_) => PushService.registerAfterSignIn(context.read<AppState>().api));
  }

  @override
  void dispose() {
    pushInbox.removeListener(_onPush);
    super.dispose();
  }

  void _onPush() {
    final m = pushInbox.value;
    if (m != null && mounted) showToast(context, m.title.isEmpty ? m.body : '${m.title}: ${m.body}');
  }

  void _navigate(String route) {
    HapticFeedback.selectionClick();
    setState(() {
      _route = route;
      if (_tabs.contains(route)) {
        _tab = _tabs.indexOf(route);
      } else if (route == 'withdraw' || route == 'statement' || route == 'profile') {
        _tab = _tabs.indexOf('more');
      }
    });
  }

  Widget _body() {
    switch (_route) {
      case 'transfer':
        return const TransferScreen();
      case 'bills':
        return const BillsScreen();
      case 'more':
        return MoreScreen(onNavigate: _navigate);
      case 'deposit':
        return const DepositScreen();
      case 'pay':
        return const PaymentsHubScreen();
      case 'savings':
        return const SavingsScreen(embedded: true);
      case 'inbox':
        return const AnnouncementsScreen(embedded: true);
      case 'withdraw':
        return const WithdrawScreen();
      case 'statement':
        return const StatementScreen();
      case 'loans':
        return const LoansScreen();
      case 'profile':
        return ProfileScreen(onBack: () => _navigate('more'));
      case 'home':
      default:
        return _zera
            ? MemberDashboard(
                shortcuts: [
                  ...entriesIn(FeatureSection.dashboard),
                  ...allFeatureEntries.where((e) => e.id == 'statements'),
                ],
              )
            : HomeScreen(onNavigate: _navigate);
    }
  }

  String get _title {
    switch (_route) {
      case 'transfer':
        return 'Transfer';
      case 'bills':
        return 'Pay bills';
      case 'deposit':
        return 'Add money';
      case 'pay':
        return 'Pay';
      case 'savings':
        return 'Savings';
      case 'inbox':
        return 'Inbox';
      case 'withdraw':
        return 'Withdraw';
      case 'statement':
        return 'Statement';
      case 'loans':
        return 'Loans';
      case 'profile':
        return 'Profile';
      case 'more':
        return 'More';
      default:
        return _brand.shortName;
    }
  }

  bool get _isRootTab => _tabs.contains(_route);

  @override
  Widget build(BuildContext context) {
    // Wide screens (the web portal on a laptop or tablet in landscape): sidebar layout.
    if (_zera && isPortalWidth(context)) return const PortalShell();
    final state = context.watch<AppState>();
    final initials = state.session?.initials ?? '?';
    final showBack = !_isRootTab && _route != _fabRoute;
    final fabActive = _route == _fabRoute;
    final left = leftTabs(_brand), right = rightTabs(_brand);

    final keyboardOpen = MediaQuery.viewInsetsOf(context).bottom > 0;
    // Android back: sub-screens return to their tab, other tabs return to Home, Home exits.
    return PopScope(
      canPop: _route == 'home',
      onPopInvokedWithResult: (didPop, _) {
        if (didPop) return;
        _navigate(_isRootTab || fabActive ? 'home' : _tabs[_tab.clamp(0, _tabs.length - 1)]);
      },
      child: Scaffold(
        extendBody: true,
        appBar: AppBar(
          leading: showBack
              ? IconButton(
                  icon: const Icon(Icons.arrow_back_ios_new_rounded, size: 18),
                  onPressed: () => _navigate(_tabs[_tab.clamp(0, _tabs.length - 1)]),
                )
              : null,
          // Main tabs show the brand (their pages carry their own big heading); sub-pages show a title.
          title: _isRootTab && Brand.current.fonts.display != null ? const _AppBarBrand() : Text(_title),
          actions: [
            if (_route == 'home' || _route == 'statement')
              IconButton(
                tooltip: 'Refresh',
                onPressed: () => state.refreshBundle(),
                icon: state.loading
                    ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                    : const Icon(Icons.refresh_rounded, size: 22),
              ),
            Padding(
              padding: const EdgeInsets.only(right: 12),
              child: AvatarCircle(initials, onTap: () => _navigate('profile'), size: 32),
            ),
          ],
        ),
        body: Align(
          alignment: Alignment.topCenter,
          child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 760), child: _body()),
        ),
        // Hidden while typing so it never sits on top of the keyboard.
        floatingActionButton: keyboardOpen
            ? null
            : _DepositFab(
                selected: fabActive,
                label: _zera ? 'Pay' : 'Deposit',
                icon: _zera ? Icons.payments_rounded : Icons.add_rounded,
                onTap: () => _navigate(_fabRoute),
              ),
        floatingActionButtonLocation: const _LowerCenterDockedFabLocation(),
        bottomNavigationBar: _CenterNotchDock(
          left: [for (final t in left) t.spec],
          right: [for (final t in right) t.spec],
          selectedIndex: fabActive ? -1 : _tab,
          onSelect: (i) {
            HapticFeedback.selectionClick();
            setState(() {
              _tab = i;
              _route = _tabs[i];
            });
          },
        ),
      ),
    );
  }
}

/// Option B — full-width notched bar.
/// Equal Expanded panes L/R keep the FAB notch screen-centered.
class _CenterNotchDock extends StatelessWidget {
  const _CenterNotchDock({
    required this.left,
    required this.right,
    required this.selectedIndex,
    required this.onSelect,
  });
  final List<NavSpec> left;
  final List<NavSpec> right;
  final int selectedIndex;
  final ValueChanged<int> onSelect;

  static const double _notchGap = 72;
  static const double _barContentH = 52;

  @override
  Widget build(BuildContext context) {
    // System 3-button / gesture bar is usually OUTSIDE the app window.
    // Only keep a few px so labels sit low — avoid a tall empty white slab.
    final inset = MediaQuery.paddingOf(context).bottom;
    final foot = inset > 0 ? (inset * 0.12).clamp(2.0, 6.0) : 4.0;
    return BottomAppBar(
      color: Colors.white,
      elevation: 10,
      shadowColor: Colors.black26,
      surfaceTintColor: Colors.white,
      padding: EdgeInsets.zero,
      height: _barContentH + foot,
      shape: const CircularNotchedRectangle(),
      notchMargin: 5,
      child: Padding(
        padding: EdgeInsets.only(bottom: foot),
        child: SizedBox(
          height: _barContentH,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Expanded(
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    for (var i = 0; i < left.length; i++)
                      Expanded(
                        child: _DockTab(spec: left[i], selected: selectedIndex == i, onTap: () => onSelect(i)),
                      ),
                  ],
                ),
              ),
              const SizedBox(width: _notchGap),
              Expanded(
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    for (var i = 0; i < right.length; i++)
                      Expanded(
                        child: _DockTab(
                          spec: right[i],
                          selected: selectedIndex == (i + left.length),
                          onTap: () => onSelect(i + left.length),
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class NavSpec {
  const NavSpec(this.label, this.outlined, this.filled, this.color, this.muted);
  final String label;
  final IconData outlined;
  final IconData filled;
  final Color color;
  final Color muted;
}

/// Fixed icon + label slots so every tab shares the same baselines.
class _DockTab extends StatelessWidget {
  const _DockTab({required this.spec, required this.selected, required this.onTap});
  final NavSpec spec;
  final bool selected;
  final VoidCallback onTap;

  static const double _iconSlot = 28;
  static const double _labelSlot = 14;
  static const TextStyle _labelStyle = TextStyle(
    fontSize: 9,
    height: 1.0,
    fontWeight: FontWeight.w600,
    letterSpacing: 0,
    leadingDistribution: TextLeadingDistribution.even,
  );

  @override
  Widget build(BuildContext context) {
    final color = selected ? spec.color : spec.muted;
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        child: SizedBox(
          height: _iconSlot + 2 + _labelSlot + 6,
          child: Padding(
            padding: const EdgeInsets.only(bottom: 2),
            child: Column(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                SizedBox(
                  width: _iconSlot,
                  height: _iconSlot,
                  child: DecoratedBox(
                    decoration: BoxDecoration(
                      color: selected ? spec.color.withValues(alpha: 0.14) : Colors.transparent,
                      shape: BoxShape.circle,
                    ),
                    child: Icon(selected ? spec.filled : spec.outlined, size: 18, color: color),
                  ),
                ),
                const SizedBox(height: 2),
                SizedBox(
                  height: _labelSlot,
                  width: double.infinity,
                  child: Text(
                    spec.label,
                    maxLines: 1,
                    softWrap: false,
                    overflow: TextOverflow.ellipsis,
                    textAlign: TextAlign.center,
                    style: _labelStyle.copyWith(color: color),
                    strutStyle: const StrutStyle(
                      fontSize: 9,
                      height: 1.0,
                      forceStrutHeight: true,
                      leadingDistribution: TextLeadingDistribution.even,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// Slightly lower than default centerDocked so FAB sits deeper in the notch.
class _LowerCenterDockedFabLocation extends FloatingActionButtonLocation {
  const _LowerCenterDockedFabLocation();

  static const double _sink = 14;

  @override
  Offset getOffset(ScaffoldPrelayoutGeometry geometry) {
    final base = FloatingActionButtonLocation.centerDocked.getOffset(geometry);
    return Offset(base.dx, base.dy + _sink);
  }
}

class _DepositFab extends StatelessWidget {
  const _DepositFab({
    required this.onTap,
    required this.selected,
    this.label = 'Deposit',
    this.icon = Icons.add_rounded,
  });
  final VoidCallback onTap;
  final bool selected;
  final String label;
  final IconData icon;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: 54,
      height: 54,
      child: FloatingActionButton(
        onPressed: () {
          HapticFeedback.mediumImpact();
          onTap();
        },
        elevation: 5,
        highlightElevation: 7,
        // Zera's Pay button uses the brand green; Pivosacc keeps its deposit green.
        backgroundColor: Brand.current.id == 'zera'
            ? (selected ? PivoColors.accent900 : PivoColors.accent)
            : (selected ? PivoColors.good : PivoColors.deposit),
        foregroundColor: Colors.white,
        shape: const CircleBorder(side: BorderSide(color: Colors.white, width: 3)),
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(icon, size: 20),
            Text(label, style: const TextStyle(fontSize: 7.5, fontWeight: FontWeight.w800, height: 1)),
          ],
        ),
      ),
    );
  }
}

/// Emblem + short name in the app bar of the main tabs.
class _AppBarBrand extends StatelessWidget {
  const _AppBarBrand();
  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        const BrandLogo(size: 26),
        const SizedBox(width: 8),
        Text(
          b.shortName,
          style: TextStyle(
            fontFamily: b.fonts.display,
            fontSize: 24,
            color: PivoColors.ink,
            fontWeight: FontWeight.w400,
          ),
        ),
      ],
    );
  }
}
