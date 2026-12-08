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
            const PageHeader('Pay', subtitle: 'Fees, shares and savings. Choose MTN, Airtel, card or bank.'),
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
      if (joining == null || !joining.settled)
        NavTile(
          icon: Icons.how_to_reg_rounded,
          title: 'Joining fee',
          subtitle: joining == null ? 'One-time membership fee' : '${fmtMoney(joining.outstanding)} due',
          color: PivoColors.ochre,
          onTap: () => payObligation(context, 'joining_fee', obligation: joining),
        ),
      NavTile(
        icon: Icons.event_repeat_rounded,
        title: 'Annual subscription',
        subtitle: sub == null
            ? 'Renew your membership'
            : (sub.settled ? 'Paid · next due ${fmtDate(obligations?.nextSubscriptionDue ?? sub.dueDate)}' : '${fmtMoney(sub.outstanding)} due ${fmtDate(sub.dueDate)}'),
        color: sub != null && sub.overdue ? PivoColors.withdraw : PivoColors.accent,
        onTap: () => payObligation(context, 'annual_subscription', obligation: sub),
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

/// Pay a fee obligation; amount comes from the obligation or the scheme rules.
Future<void> payObligation(BuildContext context, String kind, {Obligation? obligation}) async {
  final api = context.read<AppState>().api;
  int? amount = obligation != null && obligation.outstanding > 0 ? obligation.outstanding.round() : null;
  if (amount == null) {
    final scheme = await guard(context, () => SchemeCache.get(api));
    if (scheme == null) return;
    amount = kind == 'joining_fee' ? scheme.joiningFee : scheme.annualSubscription;
  }
  if (!context.mounted) return;
  await PayScreen.open(
    context,
    PaymentSpec(
      purpose: kind == 'joining_fee' ? PaymentPurpose.joiningFee : PaymentPurpose.annualSubscription,
      targetId: obligation?.targetId,
      fixedAmount: amount,
      minAmount: amount,
    ),
  );
}

/// Share purchase respecting the member's category limit (maxShares - owned - pending).
Future<void> openSharePurchase(BuildContext context, {int? shareAccountId, String? forWhom, String category = 'ordinary', int? owned}) async {
  final api = context.read<AppState>().api;
  int unit = 50000, headroom = 0;
  int? target = shareAccountId;
  final scheme = await guard(context, () => SchemeCache.get(api));
  if (scheme == null) return;
  unit = scheme.shareUnitPrice;
  if (shareAccountId == null) {
    ShareHolding? h;
    try {
      h = await api.shares();
    } catch (_) {}
    target = h?.accountId;
    headroom = h != null ? h.headroom : scheme.maxSharesFor(category);
    if (h != null) unit = h.unitPrice;
  } else {
    headroom = scheme.maxSharesFor(category) - (owned ?? 0);
  }
  if (!context.mounted) return;
  if (headroom <= 0) {
    showToast(context, 'You have reached the share limit for your membership category.', warn: true);
    return;
  }
  await PayScreen.open(
    context,
    PaymentSpec(
      purpose: PaymentPurpose.sharePurchase,
      title: 'Buy shares',
      targetId: target,
      shareUnitPrice: unit,
      maxShares: headroom,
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
      suggested = (s.monthlyMinimum - s.paidThisMonth).clamp(1000, double.infinity).round();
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
