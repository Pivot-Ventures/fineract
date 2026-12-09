import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../dashboard/dashboard_api.dart';
import 'pay_screen.dart';
import 'payments_api.dart';

/// Start any member payment (fees, shares, savings) and see payment history.
class PaymentsHubScreen extends StatelessWidget {
  const PaymentsHubScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return AsyncBody<(Obligations?, List<PaymentIntent>)>(
      load: () async {
        Obligations? o;
        try {
          o = await api.obligations();
        } catch (_) {}
        return (o, await api.payments());
      },
      builder: (context, data, reload) {
        final (obligations, history) = data;
        return ListView(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 140),
          children: [
            const PageHeader('Pay', subtitle: 'Fees, shares and savings, paid by card.'),
            const SizedBox(height: 6),
            PaymentActions(obligations: obligations),
            SectionTitle('Recent payments', trailing: TextButton(onPressed: reload, child: const Text('Refresh'))),
            if (history.isEmpty) const Padding(padding: EdgeInsets.all(16), child: Text('No payments yet.', style: TextStyle(color: PivoColors.muted))),
            for (final p in history) PaymentHistoryTile(intent: p),
          ],
        );
      },
    );
  }
}

class PaymentHistoryTile extends StatelessWidget {
  const PaymentHistoryTile({super.key, required this.intent});
  final PaymentIntent intent;
  @override
  Widget build(BuildContext context) {
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => PaymentDetailScreen(intent: intent))),
        title: Text(PaymentPurpose.label(intent.purpose), style: const TextStyle(fontWeight: FontWeight.w700)),
        subtitle: Text('${fmtDateTime(intent.createdAt)} · ${PaymentChannel.label(intent.channel)}', style: const TextStyle(fontSize: 12)),
        trailing: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Text(fmtMoney(intent.amount, intent.currency), style: const TextStyle(fontWeight: FontWeight.w800)),
            const SizedBox(height: 4),
            StatusPill(intent.statusLabel, color: intent.statusColor),
          ],
        ),
      ),
    );
  }
}

/// Buttons for each kind of payment, wired to scheme rules and outstanding obligations.
class PaymentActions extends StatelessWidget {
  const PaymentActions({super.key, this.obligations});
  final Obligations? obligations;

  @override
  Widget build(BuildContext context) {
    final joining = obligations?.byKind('joining_fee');
    final sub = obligations?.byKind('annual_subscription');
    return Column(children: [
      if (joining != null && joining.payable)
        NavTile(
          icon: Icons.how_to_reg_rounded,
          title: 'Joining fee',
          subtitle: '${fmtMoney(joining.outstanding)} due',
          color: PivoColors.ochre,
          onTap: () => payObligation(context, 'joining_fee', obligation: joining),
        ),
      if (sub != null && sub.status != 'not_required')
        NavTile(
          icon: Icons.event_repeat_rounded,
          title: 'Annual subscription',
          subtitle: sub.payable
              ? '${fmtMoney(sub.outstanding)} due ${fmtDate(sub.dueDate)}'
              : (sub.settled
                  ? 'Paid · renews ${fmtDate(obligations?.nextSubscriptionDue)}'
                  : 'Renews ${fmtDate(sub.dueDate)}. You can pay once it is raised.'),
          color: sub.overdue ? PivoColors.withdraw : PivoColors.accent,
          onTap: sub.payable ? () => payObligation(context, 'annual_subscription', obligation: sub) : null,
        ),
      NavTile(
        icon: Icons.pie_chart_rounded,
        title: 'Buy shares',
        subtitle: 'Grow your share capital',
        onTap: () => openSharePurchase(context),
      ),
      NavTile(
        icon: Icons.savings_rounded,
        title: 'Savings deposit',
        subtitle: 'Add to your savings',
        color: PivoColors.deposit,
        onTap: () => openSavingsDeposit(context),
      ),
    ]);
  }
}

/// Pay a fee charge. A payment settles one charge (the oldest open one) for its exact outstanding
/// amount, so the amount and charge id come from GET /v1/obligations (fetched if not given).
Future<void> payObligation(BuildContext context, String kind, {Obligation? obligation}) async {
  final api = context.read<AppState>().api;
  var o = obligation;
  if (o == null || o.payAmount == null) {
    final fresh = await guard(context, api.obligations);
    if (fresh == null) return;
    o = fresh.byKind(kind);
  }
  if (!context.mounted) return;
  final amount = o?.payable == true ? o!.payAmount : null;
  if (amount == null) {
    showToast(context, kind == 'joining_fee' ? 'You have no joining fee to pay.' : 'There is no annual subscription to pay yet.');
    return;
  }
  await PayScreen.open(
    context,
    PaymentSpec(
      purpose: kind == 'joining_fee' ? PaymentPurpose.joiningFee : PaymentPurpose.annualSubscription,
      targetId: o!.targetId,
      fixedAmount: amount,
      minAmount: amount,
    ),
  );
}

/// Share purchase respecting the member's category limit (maxAllowed - held - pending). The price
/// is the scheme unit price (the gateway checks amount % unitPrice). When the share application
/// opened at approval is still unpaid, the first payment must be exactly its pending shares.
Future<void> openSharePurchase(BuildContext context,
    {int? shareAccountId, String? forWhom, String category = 'ordinary', int? owned, int? pendingFirst}) async {
  final api = context.read<AppState>().api;
  final scheme = await guard(context, () => SchemeCache.get(api));
  if (scheme == null || !context.mounted) return;
  final unit = scheme.shareUnitPrice;
  int? target = shareAccountId;
  int headroom;
  int? fixedShares = pendingFirst;
  if (shareAccountId == null) {
    ShareHolding? h;
    try {
      h = await api.shares();
    } catch (_) {}
    if (h != null && !h.purchasesOpen) {
      if (context.mounted) showToast(context, 'Share purchases are paused while the share price is updated. Try again later.', warn: true);
      return;
    }
    target = h?.accountId;
    headroom = h != null ? h.headroom : scheme.maxSharesFor(category);
    final first = h?.primary;
    if (first != null && first.firstSubscription) fixedShares = first.pendingShares;
  } else {
    headroom = scheme.maxSharesFor(category) - (owned ?? 0);
  }
  if (!context.mounted) return;
  if (fixedShares == null && headroom <= 0) {
    showToast(context, 'You have reached the share limit for your membership category.', warn: true);
    return;
  }
  await PayScreen.open(
    context,
    PaymentSpec(
      purpose: PaymentPurpose.sharePurchase,
      title: fixedShares != null ? 'Pay for your shares' : 'Buy shares',
      targetId: target,
      shareUnitPrice: unit,
      maxShares: fixedShares ?? headroom,
      minShares: fixedShares ?? 1,
      minAmount: unit,
      forWhom: forWhom,
    ),
  );
}

Future<void> openSavingsDeposit(BuildContext context, {int? savingsId, String purpose = PaymentPurpose.savingsDeposit, String? forWhom}) async {
  final api = context.read<AppState>().api;
  var target = savingsId;
  var suggested = 20000;
  if (target == null) {
    try {
      final s = await api.savingsSummary();
      target = s.primary?.id;
      if (s.minimumApplies && !s.metThisMonth) {
        suggested = (s.monthlyMinimum - s.paidThisMonth).clamp(1000, double.infinity).round();
      }
    } catch (_) {
      target = context.mounted ? context.read<AppState>().bundle?.savings.firstOrNull?.id : null;
    }
  }
  if (!context.mounted) return;
  await PayScreen.open(
    context,
    PaymentSpec(purpose: purpose, targetId: target, suggestedAmount: suggested, minAmount: 1000, forWhom: forWhom),
  );
}
