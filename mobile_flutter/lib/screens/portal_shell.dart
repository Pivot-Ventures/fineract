import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../brand/brand.dart';
import '../features/content/content_screens.dart';
import '../features/dashboard/dashboard_screens.dart';
import '../features/dashboard/member_dashboard.dart';
import '../features/feature_entry.dart';
import '../features/payments/payments_hub_screen.dart';
import '../features/registry.dart';
import '../state/app_state.dart';
import '../theme.dart';
import '../widgets/common.dart';
import '../widgets/ui.dart';

/// Screens at least this wide get the web portal layout (sidebar + content) instead of the phone
/// layout (bottom tabs). Phones and narrow browser windows keep the app layout.
const double kPortalBreakpoint = 980;

bool isPortalWidth(BuildContext context) => MediaQuery.sizeOf(context).width >= kPortalBreakpoint;

/// One sidebar destination.
class _Dest {
  const _Dest(this.id, this.label, this.icon, this.page);
  final String id;
  final String label;
  final IconData icon;
  final WidgetBuilder page;
}

/// Member web portal: a brand sidebar with every destination, and a content area with its own
/// navigator so pages opened from a page (statements, children, receipts…) stay inside the portal.
class PortalShell extends StatefulWidget {
  const PortalShell({super.key});
  @override
  State<PortalShell> createState() => _PortalShellState();
}

class _PortalShellState extends State<PortalShell> {
  final _content = GlobalKey<NavigatorState>();
  String _selected = 'home';

  static Widget _page(Widget child) => Scaffold(backgroundColor: PivoColors.bg, body: child);

  List<_Dest> get _main => [
    _Dest('home', 'Home', Icons.home_rounded, (_) => _page(MemberDashboard(shortcuts: _shortcuts))),
    _Dest('savings', 'Savings', Icons.savings_rounded, (_) => _page(const _Padded(SavingsScreen(embedded: true)))),
    _Dest('pay', 'Pay', Icons.payments_rounded, (_) => _page(const _Padded(PaymentsHubScreen()))),
    _Dest('inbox', 'Inbox', Icons.notifications_rounded, (_) => _page(const _Padded(AnnouncementsScreen(embedded: true)))),
  ];

  static List<FeatureEntry> get _shortcuts => [
    ...entriesIn(FeatureSection.dashboard),
    ...allFeatureEntries.where((e) => e.id == 'statements'),
  ];

  /// The More page's groups, minus what the main destinations already cover.
  static List<(String, List<FeatureEntry>)> get _groups {
    const covered = {'savings', 'payments', 'announcements'};
    final seen = <String>{};
    List<FeatureEntry> pick(Iterable<FeatureEntry> es) =>
        es.where((e) => !covered.contains(e.id) && seen.add(e.id)).toList();
    return [
      ('Money', pick(entriesIn(FeatureSection.money))),
      ('Tools', pick(entriesIn(FeatureSection.dashboard))),
      ('Family & groups', pick(entriesIn(FeatureSection.groups))),
      ('Account', pick(entriesIn(FeatureSection.account))),
      ('Help', pick(entriesIn(FeatureSection.help))),
    ].where((g) => g.$2.isNotEmpty).toList();
  }

  void _go(String id, WidgetBuilder builder) {
    setState(() => _selected = id);
    _content.currentState?.pushAndRemoveUntil(
      PageRouteBuilder(
        settings: RouteSettings(name: id),
        pageBuilder: (context, _, _) => builder(context),
        transitionDuration: Duration.zero,
        reverseTransitionDuration: Duration.zero,
      ),
      (_) => false,
    );
  }

  Future<void> _signOut() async {
    final state = context.read<AppState>();
    final go = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Sign out?'),
        content: const Text('You will need your PIN to sign in again.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: PivoColors.withdraw),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Sign out'),
          ),
        ],
      ),
    );
    if (go == true) state.lock(reason: 'You signed out.');
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final main = _main;
    return Scaffold(
      backgroundColor: PivoColors.bg,
      body: Row(
        children: [
          _Sidebar(
            main: main,
            groups: _groups,
            selected: _selected,
            onMain: (d) => _go(d.id, d.page),
            onEntry: (e) => _go(e.id, e.builder),
            name: state.session?.clientName ?? state.firstName ?? 'Member',
            memberNo: state.session?.memberNo ?? state.memberNo ?? '',
            initials: state.session?.initials ?? '?',
            onSignOut: _signOut,
          ),
          Expanded(
            child: ClipRect(
              child: Navigator(
                key: _content,
                onGenerateInitialRoutes: (_, _) => [
                  PageRouteBuilder(
                    settings: const RouteSettings(name: 'home'),
                    pageBuilder: (context, _, _) => main.first.page(context),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _Padded extends StatelessWidget {
  const _Padded(this.child);
  final Widget child;
  @override
  Widget build(BuildContext context) => MaxWidth(
        width: 920,
        child: Padding(padding: const EdgeInsets.fromLTRB(24, 20, 24, 0), child: child),
      );
}

class _Sidebar extends StatelessWidget {
  const _Sidebar({
    required this.main,
    required this.groups,
    required this.selected,
    required this.onMain,
    required this.onEntry,
    required this.name,
    required this.memberNo,
    required this.initials,
    required this.onSignOut,
  });
  final List<_Dest> main;
  final List<(String, List<FeatureEntry>)> groups;
  final String selected;
  final ValueChanged<_Dest> onMain;
  final ValueChanged<FeatureEntry> onEntry;
  final String name;
  final String memberNo;
  final String initials;
  final VoidCallback onSignOut;

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final accent = b.colors.secondary ?? b.colors.onDarkLink;
    return Container(
      width: 272,
      color: PivoColors.darkSurface,
      child: SafeArea(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 22, 20, 18),
              child: Row(
                children: [
                  const BrandLogo(size: 40),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          b.shortName,
                          style: TextStyle(fontFamily: b.fonts.display, color: Colors.white, fontSize: 26, height: 1),
                        ),
                        const SizedBox(height: 3),
                        Text(
                          'Member portal',
                          style: TextStyle(
                            color: accent,
                            fontSize: 10.5,
                            fontWeight: FontWeight.w700,
                            letterSpacing: 1.4,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            Expanded(
              child: ListView(
                padding: const EdgeInsets.symmetric(horizontal: 12),
                children: [
                  for (final d in main)
                    _NavItem(label: d.label, icon: d.icon, selected: selected == d.id, onTap: () => onMain(d)),
                  for (final (title, entries) in groups) ...[
                    Padding(
                      padding: const EdgeInsets.fromLTRB(12, 18, 12, 6),
                      child: Text(
                        title.toUpperCase(),
                        style: TextStyle(
                          color: Colors.white.withValues(alpha: 0.45),
                          fontSize: 10.5,
                          fontWeight: FontWeight.w700,
                          letterSpacing: 1.2,
                        ),
                      ),
                    ),
                    for (final e in entries)
                      _NavItem(label: e.title, icon: e.icon, selected: selected == e.id, onTap: () => onEntry(e)),
                  ],
                  const SizedBox(height: 12),
                ],
              ),
            ),
            Container(
              margin: const EdgeInsets.fromLTRB(12, 0, 12, 12),
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: Colors.white.withValues(alpha: 0.06),
                borderRadius: BorderRadius.circular(16),
              ),
              child: Row(
                children: [
                  AvatarCircle(initials, size: 38),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700, fontSize: 13.5),
                        ),
                        if (memberNo.isNotEmpty)
                          Text(
                            'Member $memberNo',
                            style: TextStyle(color: Colors.white.withValues(alpha: 0.6), fontSize: 11.5),
                          ),
                      ],
                    ),
                  ),
                  IconButton(
                    key: const Key('portal-sign-out'),
                    tooltip: 'Sign out',
                    onPressed: onSignOut,
                    icon: Icon(Icons.logout_rounded, color: Colors.white.withValues(alpha: 0.8), size: 20),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _NavItem extends StatelessWidget {
  const _NavItem({required this.label, required this.icon, required this.selected, required this.onTap});
  final String label;
  final IconData icon;
  final bool selected;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) {
    final accent = Brand.current.colors.secondary ?? Brand.current.colors.onDarkLink;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 1),
      child: Material(
        color: selected ? Colors.white.withValues(alpha: 0.10) : Colors.transparent,
        borderRadius: BorderRadius.circular(12),
        child: InkWell(
          borderRadius: BorderRadius.circular(12),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            child: Row(
              children: [
                Icon(icon, size: 19, color: selected ? accent : Colors.white.withValues(alpha: 0.7)),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: selected ? Colors.white : Colors.white.withValues(alpha: 0.8),
                      fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
                      fontSize: 13.5,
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

/// Wide-screen frame for the signed-out screens (welcome, sign-in, registration): the brand on the
/// left, the screen itself on the right.
class AuthSplitFrame extends StatelessWidget {
  const AuthSplitFrame({super.key, required this.child});
  final Widget child;

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final display = b.fonts.display;
    final em = b.taglineEmphasis;
    final at = em == null ? -1 : b.tagline.indexOf(em);
    final headline = TextStyle(fontFamily: display, fontSize: 68, height: 1.0, color: PivoColors.ink);
    return Row(
      children: [
        Expanded(
          flex: 6,
          child: Container(
            color: PivoColors.bg,
            padding: const EdgeInsets.fromLTRB(64, 48, 64, 40),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const BrandLogo(size: 56),
                    const SizedBox(width: 14),
                    Text(
                      b.wordmark,
                      style: TextStyle(
                        color: PivoColors.accent,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 2,
                        fontSize: 13,
                      ),
                    ),
                  ],
                ),
                const Spacer(),
                Text.rich(
                  at < 0
                      ? TextSpan(text: b.tagline, style: headline)
                      : TextSpan(
                          style: headline,
                          children: [
                            TextSpan(text: b.tagline.substring(0, at)),
                            TextSpan(
                              text: em,
                              style: TextStyle(
                                color: PivoColors.accent,
                                fontStyle: b.fonts.displayItalic ? FontStyle.italic : FontStyle.normal,
                              ),
                            ),
                            TextSpan(text: b.tagline.substring(at + em!.length)),
                          ],
                        ),
                ),
                const SizedBox(height: 18),
                ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 460),
                  child: Text(
                    'Your membership, savings and shares in one place.',
                    style: TextStyle(fontSize: 18, color: PivoColors.ink.withValues(alpha: 0.75), height: 1.45),
                  ),
                ),
                const SizedBox(height: 28),
                for (final (icon, text) in const [
                  (Icons.savings_rounded, 'Save every month and watch your progress'),
                  (Icons.pie_chart_rounded, 'Buy shares and pay membership fees'),
                  (Icons.receipt_long_rounded, 'Statements and receipts whenever you need them'),
                ])
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: Row(
                      children: [
                        Container(
                          width: 36,
                          height: 36,
                          decoration: BoxDecoration(
                            color: PivoColors.accent50,
                            borderRadius: BorderRadius.circular(11),
                          ),
                          child: Icon(icon, size: 19, color: PivoColors.accent),
                        ),
                        const SizedBox(width: 12),
                        Text(text, style: TextStyle(fontSize: 15, color: PivoColors.ink)),
                      ],
                    ),
                  ),
                const Spacer(),
                Text('© ${b.name}', style: const TextStyle(color: PivoColors.muted, fontSize: 12)),
              ],
            ),
          ),
        ),
        Expanded(flex: 5, child: child),
      ],
    );
  }
}
