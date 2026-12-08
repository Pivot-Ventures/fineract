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
        return ListView(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 140),
          children: [
            _Header(
              name: s?.clientName ?? state.firstName ?? 'Member',
              memberNo: s?.memberNo ?? state.memberNo ?? '—',
              status: state.memberStatus ?? 'active',
              savings: savingsTotal,
              shareCapital: d.shares?.value,
              shares: d.shares?.shares,
            ),
            const SizedBox(height: 12),
            if (d.obligations != null) _ObligationsCard(o: d.obligations!, onChanged: reload),
            for (final r in d.obligations?.reminders ?? const <Reminder>[])
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: SoftBanner(icon: Icons.alarm_rounded, label: r.message, color: PivoColors.ochre, soft: PivoColors.ochreSoft),
              ),
            if (d.savings != null && d.savings!.minimumApplies) ...[
              const SectionTitle('This month'),
              Panel(
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const SavingsScreen())),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text('${fmtMoney(d.savings!.paidThisMonth)} of ${fmtMoney(d.savings!.monthlyMinimum)} monthly savings',
                      style: const TextStyle(fontWeight: FontWeight.w700)),
                  const SizedBox(height: 8),
                  LinearProgressIndicator(value: d.savings!.monthProgress, minHeight: 8, borderRadius: BorderRadius.circular(8)),
                  if (d.savings!.metThisMonth) ...[
                    const SizedBox(height: 6),
                    const Text('Minimum met for this month. Keep it up!', style: TextStyle(fontSize: 12, color: PivoColors.good)),
                  ],
                ]),
              ),
            ],
            const SectionTitle('Quick actions'),
            Wrap(spacing: 10, runSpacing: 10, children: [
              _Shortcut(icon: Icons.savings_rounded, label: 'Save', onTap: () => openSavingsDeposit(context)),
              _Shortcut(icon: Icons.pie_chart_rounded, label: 'Buy shares', onTap: () => openSharePurchase(context)),
              for (final e in shortcuts) _Shortcut(icon: e.icon, label: e.title, onTap: () => e.open(context)),
            ]),
            if (d.announcements.isNotEmpty) ...[
              SectionTitle('Announcements',
                  trailing: TextButton(
                      onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const AnnouncementsScreen())),
                      child: const Text('See all'))),
              for (final a in d.announcements.take(2)) AnnouncementTile(a),
            ],
          ],
        );
      },
    );
  }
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
  const _Header({required this.name, required this.memberNo, required this.status, required this.savings, this.shareCapital, this.shares});
  final String name;
  final String memberNo;
  final String status;
  final double savings;
  final double? shareCapital;
  final int? shares;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(20),
        gradient: LinearGradient(colors: [PivoColors.accent, PivoColors.accent900], begin: Alignment.topLeft, end: Alignment.bottomRight),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(name, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 17)),
              const SizedBox(height: 2),
              Text('Member no. $memberNo', key: const Key('member-no'), style: TextStyle(color: Colors.white.withValues(alpha: 0.8), fontSize: 12.5)),
            ]),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(color: Colors.white.withValues(alpha: 0.16), borderRadius: BorderRadius.circular(20)),
            child: Text(memberStatusLabel(status), style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700, fontSize: 11.5)),
          ),
        ]),
        const SizedBox(height: 16),
        Row(children: [
          Expanded(child: _Figure(label: 'Total savings', value: fmtMoney(savings))),
          Expanded(
            child: _Figure(
              label: shares == null ? 'Share capital' : 'Share capital · $shares shares',
              value: shareCapital == null ? '—' : fmtMoney(shareCapital!),
            ),
          ),
        ]),
        const SizedBox(height: 6),
        Text(Brand.current.name, style: TextStyle(color: PivoColors.highlight, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.5)),
      ]),
    );
  }
}

class _Figure extends StatelessWidget {
  const _Figure({required this.label, required this.value});
  final String label;
  final String value;
  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(label, style: TextStyle(color: Colors.white.withValues(alpha: 0.75), fontSize: 11.5)),
        const SizedBox(height: 2),
        Text(value, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 18)),
      ]);
}

class _ObligationsCard extends StatelessWidget {
  const _ObligationsCard({required this.o, required this.onChanged});
  final Obligations o;
  final Future<void> Function() onChanged;
  @override
  Widget build(BuildContext context) {
    final due = o.fees.where((x) => x.payable).toList();
    return Panel(
      onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ObligationsScreen())),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          const Expanded(child: Text('Membership & subscription', style: TextStyle(fontWeight: FontWeight.w800))),
          due.isEmpty
              ? const StatusPill('All paid', color: PivoColors.deposit, icon: Icons.check_rounded)
              : StatusPill('${fmtMoney(due.fold<double>(0, (a, x) => a + x.outstanding))} due',
                  color: due.any((x) => x.overdue) ? PivoColors.withdraw : PivoColors.ochre),
        ]),
        const SizedBox(height: 6),
        for (final item in o.fees.where((i) => i.status != 'not_required'))
          InfoRow(
              item.label,
              item.payable
                  ? '${fmtMoney(item.outstanding)}${item.dueDate != null ? ' · due ${fmtDate(item.dueDate)}' : ''}'
                  : (item.status == 'paid' ? 'Paid' : 'Due ${fmtDate(item.dueDate)}')),
        if (o.subscriptionPaidUntil != null) InfoRow('Subscription paid until', fmtDate(o.subscriptionPaidUntil)),
      ]),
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
    return SizedBox(
      width: 100,
      child: Material(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        child: InkWell(
          borderRadius: BorderRadius.circular(14),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 6),
            child: Column(children: [
              Icon(icon, color: PivoColors.accent),
              const SizedBox(height: 6),
              Text(label, maxLines: 2, textAlign: TextAlign.center, style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600)),
            ]),
          ),
        ),
      ),
    );
  }
}
