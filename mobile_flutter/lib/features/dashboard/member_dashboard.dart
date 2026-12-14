import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../content/content_api.dart';
import '../content/content_screens.dart';
import '../feature_entry.dart';
import '../payments/payments_hub_screen.dart';
import 'dashboard_api.dart';
import 'dashboard_screens.dart';

class DashboardData {
  DashboardData({this.obligations, this.shares, this.savings, this.announcements = const []});
  final Obligations? obligations;
  final ShareHolding? shares;
  final SavingsSummary? savings;
  final List<Announcement> announcements;
}

/// Member dashboard (scope 3.6): status + member number, savings and share capital, obligations,
/// shortcuts, reminders and latest announcements. Each block degrades on its own if its gateway
/// module is not deployed.
class MemberDashboard extends StatelessWidget {
  const MemberDashboard({super.key, required this.shortcuts});
  final List<FeatureEntry> shortcuts;

  static Future<T?> _try<T>(Future<T> f) async {
    try {
      return await f;
    } catch (_) {
      return null;
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final api = state.api;
    return AsyncBody<DashboardData>(
      load: () async {
        final r = await Future.wait([
          _try(api.obligations()),
          _try(api.shares()),
          _try(api.savingsSummary()),
          _try(api.announcements()),
        ]);
        return DashboardData(
          obligations: r[0] as Obligations?,
          shares: r[1] as ShareHolding?,
          savings: r[2] as SavingsSummary?,
          announcements: (r[3] as List<Announcement>?) ?? const [],
        );
      },
      builder: (context, d, reload) {
        final s = state.session;
        final savingsTotal = d.savings?.total ?? state.bundle?.totalBalance ?? 0;
        final first = (s?.clientName ?? state.firstName ?? '').trim().split(RegExp(r'\s+')).first;
        final hour = DateTime.now().hour;
        final greet = hour < 12 ? 'Good morning' : (hour < 17 ? 'Good afternoon' : 'Good evening');
        final display = Brand.current.fonts.display;
        final left = <Widget>[
          Text(
            greet,
            style: const TextStyle(color: PivoColors.muted, fontSize: 13.5, fontWeight: FontWeight.w500),
          ),
          Text(
            first.isEmpty ? 'Welcome' : first,
            style: display == null
                ? TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: PivoColors.ink)
                : TextStyle(fontSize: 34, fontFamily: display, color: PivoColors.ink, height: 1.1),
          ),
          const SizedBox(height: 12),
          _Header(
            name: s?.clientName ?? state.firstName ?? 'Member',
            memberNo: s?.memberNo ?? state.memberNo ?? '—',
            status: state.memberStatus ?? 'active',
            savings: savingsTotal,
            shareCapital: d.shares?.value,
            shares: d.shares?.shares,
          ),
          const SizedBox(height: 14),
          if (d.obligations != null) _ObligationsCard(o: d.obligations!, onChanged: reload),
          for (final r in d.obligations?.reminders ?? const <Reminder>[])
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: SoftBanner(
                icon: Icons.alarm_rounded,
                label: r.message,
                color: PivoColors.ochre,
                soft: PivoColors.ochreSoft,
              ),
            ),
          if (d.savings != null && d.savings!.minimumApplies) ...[
            const SizedBox(height: 12),
            _MonthCard(savings: d.savings!),
          ],
        ];
        final right = <Widget>[
          const SectionTitle('Quick actions'),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (final e in shortcuts.take(4))
                Expanded(
                  child: _Shortcut(icon: e.icon, label: e.title, onTap: () => e.open(context)),
                ),
              for (var i = shortcuts.length; i < 4; i++) const Expanded(child: SizedBox()),
            ],
          ),
          if (d.announcements.isNotEmpty) ...[
            SectionTitle(
              'From the Scheme',
              trailing: TextButton(
                onPressed: () =>
                    Navigator.of(context).push(MaterialPageRoute(builder: (_) => const AnnouncementsScreen())),
                child: const Text('See all'),
              ),
            ),
            for (final a in d.announcements.take(2)) AnnouncementTile(a),
          ],
        ];
        return RefreshIndicator(
          color: PivoColors.accent,
          onRefresh: reload,
          child: LayoutBuilder(
            builder: (context, box) {
              // Web portal: balances and dues on the left, shortcuts and news on the right.
              if (box.maxWidth >= 900) {
                return SingleChildScrollView(
                  physics: const AlwaysScrollableScrollPhysics(),
                  padding: const EdgeInsets.fromLTRB(36, 28, 36, 40),
                  child: Align(
                    alignment: Alignment.topCenter,
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 1180),
                      child: Row(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Expanded(
                            flex: 7,
                            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: left),
                          ),
                          const SizedBox(width: 28),
                          Expanded(
                            flex: 5,
                            child: Padding(
                              padding: const EdgeInsets.only(top: 40),
                              child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: right),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                );
              }
              return ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 140), children: [...left, ...right]);
            },
          ),
        );
      },
    );
  }
}

/// Monthly savings progress against the Scheme minimum, as a ring.
class _MonthCard extends StatelessWidget {
  const _MonthCard({required this.savings});
  final SavingsSummary savings;
  @override
  Widget build(BuildContext context) {
    final met = savings.metThisMonth;
    final color = met ? PivoColors.accent : PivoColors.highlight;
    return _Surface(
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const SavingsScreen())),
      child: Row(
        children: [
          SizedBox(
            width: 58,
            height: 58,
            child: Stack(
              alignment: Alignment.center,
              children: [
                SizedBox(
                  width: 58,
                  height: 58,
                  child: CircularProgressIndicator(
                    value: savings.monthProgress.clamp(0, 1).toDouble(),
                    strokeWidth: 6,
                    backgroundColor: color.withValues(alpha: 0.15),
                    valueColor: AlwaysStoppedAnimation(color),
                    strokeCap: StrokeCap.round,
                  ),
                ),
                Text(
                  '${(savings.monthProgress.clamp(0, 1) * 100).round()}%',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13, color: PivoColors.ink),
                ),
              ],
            ),
          ),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'THIS MONTH',
                  style: TextStyle(color: color, fontSize: 10.5, fontWeight: FontWeight.w700, letterSpacing: 0.8),
                ),
                const SizedBox(height: 3),
                Text(
                  '${fmtMoney(savings.paidThisMonth)} of ${fmtMoney(savings.monthlyMinimum)} monthly savings',
                  style: TextStyle(fontWeight: FontWeight.w700, color: PivoColors.ink, height: 1.3),
                ),
                const SizedBox(height: 3),
                Text(
                  met ? 'Minimum met for this month. Keep it up!' : 'Save a little more to meet this month\'s minimum.',
                  style: const TextStyle(fontSize: 12.5, color: PivoColors.muted),
                ),
              ],
            ),
          ),
          const Icon(Icons.chevron_right_rounded, color: PivoColors.muted),
        ],
      ),
    );
  }
}

/// White card with a hairline border and soft shadow (dashboard blocks).
class _Surface extends StatelessWidget {
  const _Surface({required this.child, this.onTap});
  final Widget child;
  final VoidCallback? onTap;
  @override
  Widget build(BuildContext context) => Material(
    color: Colors.white,
    borderRadius: BorderRadius.circular(20),
    child: InkWell(
      borderRadius: BorderRadius.circular(20),
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.all(16),
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: PivoColors.ink.withValues(alpha: 0.06)),
        ),
        child: child,
      ),
    ),
  );
}

String memberStatusLabel(String s) => switch (s) {
  'active' => 'Active member',
  'suspended' => 'Suspended',
  'rejected' => 'Not approved',
  'verified' => 'Verified · awaiting activation',
  'submitted' || 'pending' => 'Pending review',
  'info_requested' => 'More information needed',
  'applied' || 'otp_verified' => 'Application started',
  _ => s.isEmpty ? '—' : s[0].toUpperCase() + s.substring(1),
};

Color memberStatusColor(String s) => switch (s) {
  'active' => PivoColors.deposit,
  'suspended' || 'rejected' => PivoColors.withdraw,
  'info_requested' => PivoColors.ochre,
  _ => PivoColors.ochre,
};

class _Header extends StatelessWidget {
  const _Header({
    required this.name,
    required this.memberNo,
    required this.status,
    required this.savings,
    this.shareCapital,
    this.shares,
  });
  final String name;
  final String memberNo;
  final String status;
  final double savings;
  final double? shareCapital;
  final int? shares;

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final accent = b.colors.secondary ?? b.colors.onDarkLink;
    final display = b.fonts.display;
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(24),
        gradient: LinearGradient(
          colors: [PivoColors.accent, PivoColors.darkSurface],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        boxShadow: [
          BoxShadow(color: PivoColors.darkSurface.withValues(alpha: 0.25), blurRadius: 20, offset: const Offset(0, 8)),
        ],
      ),
      child: Stack(
        children: [
          Positioned(right: -30, top: -20, child: Opacity(opacity: 0.10, child: BrandLogo(size: 170))),
          Padding(
            padding: const EdgeInsets.fromLTRB(18, 16, 18, 18),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700, fontSize: 15),
                          ),
                          const SizedBox(height: 1),
                          Text(
                            'Member no. $memberNo',
                            key: const Key('member-no'),
                            style: TextStyle(color: Colors.white.withValues(alpha: 0.75), fontSize: 12),
                          ),
                        ],
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                      decoration: BoxDecoration(
                        color: Colors.white.withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(20),
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Container(
                            width: 7,
                            height: 7,
                            decoration: BoxDecoration(
                              color: status == 'active' ? accent : PivoColors.highlight,
                              shape: BoxShape.circle,
                            ),
                          ),
                          const SizedBox(width: 6),
                          Text(
                            memberStatusLabel(status),
                            style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600, fontSize: 11.5),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 18),
                Text('Total savings', style: TextStyle(color: Colors.white.withValues(alpha: 0.75), fontSize: 12.5)),
                Text(
                  fmtMoney(savings),
                  style: display == null
                      ? const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 28)
                      : TextStyle(color: Colors.white, fontFamily: display, fontSize: 38, height: 1.1),
                ),
                const SizedBox(height: 12),
                Container(height: 1, color: Colors.white.withValues(alpha: 0.14)),
                const SizedBox(height: 12),
                Row(
                  children: [
                    Expanded(
                      child: _Figure(
                        label: shares == null ? 'Share capital' : 'Share capital · $shares shares',
                        value: shareCapital == null ? '—' : fmtMoney(shareCapital!),
                      ),
                    ),
                    _HeroButton(
                      icon: Icons.add_rounded,
                      label: 'Save',
                      filled: true,
                      onTap: () => openSavingsDeposit(context),
                    ),
                    const SizedBox(width: 8),
                    _HeroButton(
                      icon: Icons.pie_chart_rounded,
                      label: 'Shares',
                      onTap: () => openSharePurchase(context),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _HeroButton extends StatelessWidget {
  const _HeroButton({required this.icon, required this.label, required this.onTap, this.filled = false});
  final IconData icon;
  final String label;
  final VoidCallback onTap;
  final bool filled;
  @override
  Widget build(BuildContext context) {
    final accent = Brand.current.colors.secondary ?? Brand.current.colors.onDarkLink;
    return Material(
      color: filled ? accent : Colors.white.withValues(alpha: 0.12),
      borderRadius: BorderRadius.circular(22),
      child: InkWell(
        borderRadius: BorderRadius.circular(22),
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 16, color: filled ? PivoColors.darkSurface : Colors.white),
              const SizedBox(width: 4),
              Text(
                label,
                style: TextStyle(
                  fontWeight: FontWeight.w700,
                  fontSize: 12.5,
                  color: filled ? PivoColors.darkSurface : Colors.white,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _Figure extends StatelessWidget {
  const _Figure({required this.label, required this.value});
  final String label;
  final String value;
  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(label, style: TextStyle(color: Colors.white.withValues(alpha: 0.75), fontSize: 11.5)),
      const SizedBox(height: 2),
      Text(
        value,
        style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700, fontSize: 16),
      ),
    ],
  );
}

class _ObligationsCard extends StatelessWidget {
  const _ObligationsCard({required this.o, required this.onChanged});
  final Obligations o;
  final Future<void> Function() onChanged;
  @override
  Widget build(BuildContext context) {
    final due = o.fees.where((x) => x.payable).toList();
    final overdue = due.any((x) => x.overdue);
    final total = due.fold<double>(0, (a, x) => a + x.outstanding);
    void open() => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ObligationsScreen()));
    return _Surface(
      onTap: open,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 38,
                height: 38,
                decoration: BoxDecoration(color: PivoColors.accent50, borderRadius: BorderRadius.circular(12)),
                child: Icon(Icons.verified_rounded, size: 20, color: PivoColors.accent),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  'Membership & subscription',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 15, color: PivoColors.ink),
                ),
              ),
              due.isEmpty
                  ? const StatusPill('All paid', color: PivoColors.deposit, icon: Icons.check_rounded)
                  : StatusPill('${fmtMoney(total)} due', color: overdue ? PivoColors.withdraw : PivoColors.ochre),
            ],
          ),
          const SizedBox(height: 10),
          for (final item in o.fees.where((i) => i.status != 'not_required'))
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 5),
              child: Row(
                children: [
                  Icon(
                    item.payable ? Icons.schedule_rounded : Icons.check_circle_rounded,
                    size: 17,
                    color: item.payable ? (item.overdue ? PivoColors.withdraw : PivoColors.ochre) : PivoColors.accent,
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(item.label, style: TextStyle(color: PivoColors.ink)),
                  ),
                  Text(
                    item.payable
                        ? fmtMoney(item.outstanding)
                        : (item.status == 'paid' ? 'Paid' : 'Due ${fmtDate(item.dueDate)}'),
                    style: TextStyle(fontWeight: FontWeight.w600, fontSize: 13, color: PivoColors.ink),
                  ),
                ],
              ),
            ),
          if (o.subscriptionPaidUntil != null) InfoRow('Subscription paid until', fmtDate(o.subscriptionPaidUntil)),
          if (due.isNotEmpty) ...[
            const SizedBox(height: 10),
            SizedBox(
              width: double.infinity,
              child: FilledButton(
                style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(44)),
                onPressed: open,
                child: Text('Pay ${fmtMoney(total)}'),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

class _Shortcut extends StatelessWidget {
  const _Shortcut({required this.icon, required this.label, required this.onTap});
  final IconData icon;
  final String label;
  final VoidCallback onTap;
  @override
  Widget build(BuildContext context) {
    return InkWell(
      borderRadius: BorderRadius.circular(16),
      onTap: onTap,
      child: Column(
        children: [
          Container(
            width: 56,
            height: 56,
            decoration: BoxDecoration(
              color: Colors.white,
              borderRadius: BorderRadius.circular(18),
              border: Border.all(color: PivoColors.ink.withValues(alpha: 0.06)),
              boxShadow: [
                BoxShadow(color: PivoColors.ink.withValues(alpha: 0.04), blurRadius: 10, offset: const Offset(0, 4)),
              ],
            ),
            child: Icon(icon, color: PivoColors.accent, size: 24),
          ),
          const SizedBox(height: 6),
          Text(
            label,
            maxLines: 2,
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: PivoColors.ink, height: 1.2),
          ),
        ],
      ),
    );
  }
}
