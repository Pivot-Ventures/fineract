import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../documents/statements_screen.dart';
import '../documents/documents_api.dart';
import '../payments/payments_hub_screen.dart';
import 'dashboard_api.dart';

/// Share capital: holding, limits and share transaction history.
class SharesScreen extends StatelessWidget {
  const SharesScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'My shares',
      body: AsyncBody<ShareHolding>(
        load: api.shares,
        builder: (context, h, reload) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            Panel(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(fmtMoney(h.value, h.currency), style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: PivoColors.accent900)),
                Text('${h.shares} shares × ${fmtMoney(h.unitPrice)}', style: const TextStyle(color: PivoColors.muted)),
                const SizedBox(height: 10),
                InfoRow('Category', h.category == 'founder' ? 'Founder member' : 'Ordinary member'),
                if (h.accountNo.isNotEmpty) InfoRow('Share account', h.accountNo),
                if (h.pendingShares > 0) InfoRow('Awaiting payment or approval', '${h.pendingShares} shares'),
                InfoRow('Limit for your category', '${h.maxShares} shares'),
                InfoRow('You can still buy', '${h.headroom} shares'),
              ]),
            ),
            const SizedBox(height: 12),
            Row(children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: h.headroom > 0 ? () => openSharePurchase(context).then((_) => reload()) : null,
                  icon: const Icon(Icons.add_rounded),
                  label: const Text('Buy shares'),
                ),
              ),
              const SizedBox(width: 10),
              if (h.accountId != null)
                Expanded(
                  child: OutlinedButton.icon(
                    style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(48)),
                    onPressed: () => StatementsScreen.open(context, StatementTarget(StatementAccountType.share, h.accountId!, 'Shares ${h.accountNo}')),
                    icon: const Icon(Icons.description_outlined),
                    label: const Text('Statement'),
                  ),
                ),
            ]),
            const SectionTitle('Share history'),
            if (h.transactions.isEmpty) const Text('No share transactions yet.', style: TextStyle(color: PivoColors.muted)),
            for (final t in h.transactions)
              Card(
                margin: const EdgeInsets.only(bottom: 8),
                child: ListTile(
                  title: Text(t.typeLabel, style: const TextStyle(fontWeight: FontWeight.w700)),
                  subtitle: Text('${fmtDate(t.date)} · ${t.shares} shares'),
                  trailing: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
                    Text(fmtMoney(t.amount), style: const TextStyle(fontWeight: FontWeight.w800)),
                    if (t.status != 'approved') StatusPill(t.status, color: PivoColors.ochre),
                  ]),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// Savings: totals, monthly minimum progress, accounts and their transaction history.
class SavingsScreen extends StatelessWidget {
  const SavingsScreen({super.key, this.embedded = false});

  /// Shown as a shell tab (no own Scaffold).
  final bool embedded;
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    final body = AsyncBody<SavingsSummary>(
        load: api.savingsSummary,
        builder: (context, s, reload) {
          final mine = s.accounts.where((a) => a.category == 'member' || a.category == 'other').toList();
          return ListView(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
            children: [
              if (embedded) const PageHeader('Savings', subtitle: 'Your balance and every deposit.'),
              if (embedded) const SizedBox(height: 12),
              BalanceCard(
                label: 'Total savings',
                amount: fmtMoney(s.total, s.currency),
                footer: [
                  if (s.minimumApplies) ...[
                    Text('This month · ${fmtMoney(s.paidThisMonth)} of ${fmtMoney(s.monthlyMinimum)}',
                        style: TextStyle(color: Colors.white.withValues(alpha: 0.85), fontSize: 12.5)),
                    const SizedBox(height: 8),
                    ClipRRect(
                      borderRadius: BorderRadius.circular(8),
                      child: LinearProgressIndicator(
                        value: s.monthProgress.clamp(0, 1).toDouble(),
                        minHeight: 8,
                        backgroundColor: Colors.white.withValues(alpha: 0.15),
                        valueColor: AlwaysStoppedAnimation(PivoColors.secondary),
                      ),
                    ),
                  ],
                  if (s.interestTotal > 0) ...[
                    const SizedBox(height: 10),
                    Text('Interest earned · ${fmtMoney(s.interestTotal, s.currency)}',
                        style: TextStyle(color: Colors.white.withValues(alpha: 0.85), fontSize: 12.5)),
                  ],
                ],
              ),
              const SizedBox(height: 14),
              FilledButton.icon(
                style: FilledButton.styleFrom(minimumSize: const Size.fromHeight(52)),
                onPressed: () => openSavingsDeposit(context, savingsId: s.primary?.id).then((_) => reload()),
                icon: const Icon(Icons.add_rounded),
                label: const Text('Deposit to savings'),
              ),
              for (final a in mine) ...[
                SectionTitle('${a.product} · ${a.accountNo}',
                    trailing: TextButton(
                      onPressed: () => StatementsScreen.open(context, StatementTarget(StatementAccountType.savings, a.id, '${a.product} ${a.accountNo}')),
                      child: const Text('Statement'),
                    )),
                SavingsHistory(savingsId: a.id),
              ],
              const SizedBox(height: 120),
            ],
          );
        },
    );
    return embedded ? body : FeatureScaffold(title: 'My savings', body: body);
  }
}

/// Transaction history of one savings account (existing GET /v1/savings/{id}/transactions).
class SavingsHistory extends StatefulWidget {
  const SavingsHistory({super.key, required this.savingsId, this.limit = 20});
  final int savingsId;
  final int limit;
  @override
  State<SavingsHistory> createState() => _SavingsHistoryState();
}

class _SavingsHistoryState extends State<SavingsHistory> {
  late Future<List<Txn>> _f;
  @override
  void initState() {
    super.initState();
    _f = context.read<AppState>().api.savingsTransactions(widget.savingsId);
  }

  @override
  Widget build(BuildContext context) {
    return FutureBuilder<List<Txn>>(
      future: _f,
      builder: (context, snap) {
        if (snap.connectionState != ConnectionState.done) {
          return const Padding(padding: EdgeInsets.all(16), child: Center(child: CircularProgressIndicator()));
        }
        if (snap.hasError) return Text('${snap.error}', style: const TextStyle(color: PivoColors.muted));
        final txns = snap.data!.take(widget.limit).toList();
        if (txns.isEmpty) return const Text('No transactions yet.', style: TextStyle(color: PivoColors.muted));
        return Container(
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(18),
            border: Border.all(color: PivoColors.ink.withValues(alpha: 0.06)),
          ),
          child: Column(children: [
            for (var i = 0; i < txns.length; i++) ...[
              if (i > 0) Divider(height: 1, indent: 64, color: PivoColors.ink.withValues(alpha: 0.06)),
              TxnRow(txns[i]),
            ],
          ]),
        );
      },
    );
  }
}

/// Membership obligations: joining fee, subscription (with renewal date), minimum shares, savings.
class ObligationsScreen extends StatelessWidget {
  const ObligationsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Membership payments',
      body: AsyncBody<Obligations>(
        load: api.obligations,
        builder: (context, o, reload) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            if (o.nextSubscriptionDue != null)
              SoftBanner(
                icon: Icons.event_repeat_rounded,
                label: 'Next annual subscription due ${fmtDate(o.nextSubscriptionDue)}',
                color: PivoColors.accent,
                soft: PivoColors.accent50,
              ),
            const SizedBox(height: 8),
            for (final item in o.items)
              Card(
                margin: const EdgeInsets.only(bottom: 8),
                child: ListTile(
                  title: Text(item.label, style: const TextStyle(fontWeight: FontWeight.w700)),
                  subtitle: Text(_subtitle(item)),
                  trailing: item.settled
                      ? StatusPill(_settledLabel(item), color: PivoColors.deposit)
                      : item.payable || item.kind == 'shares' || item.kind == 'savings'
                          ? FilledButton(
                              style: FilledButton.styleFrom(minimumSize: const Size(72, 36)),
                              onPressed: () => _pay(context, item).then((_) => reload()),
                              child: const Text('Pay'),
                            )
                          : const StatusPill('Coming up', color: PivoColors.ochre),
                ),
              ),
          ],
        ),
      ),
    );
  }

  static String _settledLabel(Obligation o) => switch (o.status) {
        'upcoming' => 'Not due',
        'not_required' => 'Not required',
        _ => o.kind == 'savings' ? 'Met' : 'Paid',
      };

  static String _subtitle(Obligation o) {
    if (o.settled) {
      return switch (o.kind) {
        'shares' => 'You hold the minimum shares',
        'savings' => 'This month\'s minimum is met',
        _ => o.status == 'upcoming' && o.dueDate != null ? 'Due ${fmtDate(o.dueDate)}' : _settledLabel(o),
      };
    }
    return switch (o.kind) {
      'shares' => '${o.shares ?? 0} more share(s) needed · ${fmtMoney(o.outstanding)}',
      'savings' => '${fmtMoney(o.outstanding)} more to save this month',
      _ => o.payable
          ? '${fmtMoney(o.outstanding)}${o.dueDate != null ? ' · due ${fmtDate(o.dueDate)}' : ''}${o.overdue ? ' · overdue' : ''}'
          : 'Renews ${fmtDate(o.dueDate)}. You can pay once it is raised.',
    };
  }

  Future<void> _pay(BuildContext context, Obligation o) {
    switch (o.kind) {
      case 'shares':
        return openSharePurchase(context);
      case 'savings':
        return openSavingsDeposit(context);
      default:
        return payObligation(context, o.kind, obligation: o);
    }
  }
}


/// Green balance card used at the top of money screens (savings, shares).
class BalanceCard extends StatelessWidget {
  const BalanceCard({super.key, required this.label, required this.amount, this.footer = const []});
  final String label;
  final String amount;
  final List<Widget> footer;
  @override
  Widget build(BuildContext context) {
    final display = Brand.current.fonts.display;
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(24),
        gradient: LinearGradient(
            colors: [PivoColors.accent, PivoColors.darkSurface], begin: Alignment.topLeft, end: Alignment.bottomRight),
      ),
      child: Stack(children: [
        Positioned(right: -26, bottom: -30, child: Opacity(opacity: 0.10, child: BrandLogo(size: 150))),
        Padding(
          padding: const EdgeInsets.fromLTRB(18, 16, 18, 18),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(label, style: TextStyle(color: Colors.white.withValues(alpha: 0.75), fontSize: 12.5)),
            Text(amount,
                style: display == null
                    ? const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 28)
                    : TextStyle(color: Colors.white, fontFamily: display, fontSize: 38, height: 1.1)),
            if (footer.isNotEmpty) ...[const SizedBox(height: 12), ...footer],
          ]),
        ),
      ]),
    );
  }
}

/// One money movement: in/out icon, type and date, signed amount.
class TxnRow extends StatelessWidget {
  const TxnRow(this.t, {super.key});
  final Txn t;
  @override
  Widget build(BuildContext context) {
    final credit = t.isDeposit;
    final color = credit ? PivoColors.accent : PivoColors.withdraw;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      child: Row(children: [
        Container(
          width: 38,
          height: 38,
          decoration: BoxDecoration(color: color.withValues(alpha: 0.1), borderRadius: BorderRadius.circular(12)),
          child: Icon(credit ? Icons.south_west_rounded : Icons.north_east_rounded, size: 18, color: color),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(t.typeLabel, style: TextStyle(fontWeight: FontWeight.w600, color: PivoColors.ink)),
            const SizedBox(height: 2),
            Text(t.dateLabel, style: const TextStyle(color: PivoColors.muted, fontSize: 12)),
          ]),
        ),
        Text(fmtAmt(credit ? t.amount : -t.amount),
            style: TextStyle(fontWeight: FontWeight.w700, color: color, fontFeatures: const [FontFeature.tabularFigures()])),
      ]),
    );
  }
}
