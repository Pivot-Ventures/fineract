import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import '../../api/gateway_api.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../documents/documents_api.dart';
import '../documents/download.dart';
import 'payment_tracker.dart';
import 'payments_api.dart';

/// What is being paid. Amount is either fixed (fees), free (deposits, >= [minAmount]) or a
/// number of shares × [shareUnitPrice] (share purchase, 1..[maxShares]).
class PaymentSpec {
  const PaymentSpec({
    required this.purpose,
    this.title,
    this.targetId,
    this.fixedAmount,
    this.minAmount = 1000,
    this.suggestedAmount,
    this.shareUnitPrice,
    this.maxShares,
    this.minShares = 1,
    this.forWhom,
  });

  final String purpose;
  final String? title;
  final int? targetId;
  final int? fixedAmount;
  final int minAmount;
  final int? suggestedAmount;
  final int? shareUnitPrice;
  final int? maxShares;
  final int minShares;

  /// e.g. a child's or group's name when paying on their behalf.
  final String? forWhom;

  bool get isShares => shareUnitPrice != null;
  String get heading => title ?? PaymentPurpose.label(purpose);
}

/// Start a payment and follow it live until the money is in the account.
class PayScreen extends StatefulWidget {
  const PayScreen({super.key, required this.spec, this.pollInterval = const Duration(seconds: 3)});
  final PaymentSpec spec;
  final Duration pollInterval;

  static Future<void> open(BuildContext context, PaymentSpec spec) =>
      Navigator.of(context).push(MaterialPageRoute(builder: (_) => PayScreen(spec: spec)));

  @override
  State<PayScreen> createState() => _PayScreenState();
}

class _PayScreenState extends State<PayScreen> {
  final _amount = TextEditingController();
  final _payer = TextEditingController();
  final _formKey = GlobalKey<FormState>();
  /// The member app takes card payments only (mobile money and bank transfer are not offered).
  static const String _channel = PaymentChannel.card;
  late int _shares = widget.spec.minShares;
  bool _busy = false;
  PaymentTracker? _tracker;

  /// One key per confirmed payment attempt: a retry after a dropped connection is the same intent.
  String _idempotencyKey = GatewayApi.newIdempotencyKey();

  @override
  void initState() {
    super.initState();
    final s = widget.spec;
    if (s.fixedAmount != null) _amount.text = '${s.fixedAmount}';
    if (s.suggestedAmount != null && s.fixedAmount == null) _amount.text = '${s.suggestedAmount}';
  }

  @override
  void dispose() {
    _tracker?.dispose();
    _amount.dispose();
    _payer.dispose();
    super.dispose();
  }

  int get _total {
    final s = widget.spec;
    if (s.isShares) return _shares * s.shareUnitPrice!;
    return s.fixedAmount ?? int.tryParse(_amount.text.replaceAll(RegExp(r'\D'), '')) ?? 0;
  }

  String? _payerError(String v) =>
      RegExp(r'^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$').hasMatch(v.trim()) ? null : 'Enter the email for the card receipt';

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;
    final s = widget.spec;
    if (_total < s.minAmount) {
      showToast(context, 'The minimum is ${fmtMoney(s.minAmount)}.', error: true);
      return;
    }
    final ok = await showDialog<bool>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Confirm payment'),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          InfoRow('For', s.heading + (s.forWhom == null ? '' : ' · ${s.forWhom}')),
          if (s.isShares) InfoRow('Shares', '$_shares × ${fmtMoney(s.shareUnitPrice!)}'),
          InfoRow('Amount', fmtMoney(_total), bold: true),
          InfoRow('Pay with', PaymentChannel.label(_channel)),
        ]),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, true), child: const Text('Pay')),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    final state = context.read<AppState>();
    setState(() => _busy = true);
    final payer = _payer.text.trim().toLowerCase();
    final intent = await guard(
      context,
      () => state.api.createPayment(
        purpose: s.purpose,
        targetId: s.targetId,
        amount: _total,
        channel: _channel,
        payer: payer,
        idempotencyKey: _idempotencyKey,
      ),
    );
    if (!mounted) return;
    setState(() => _busy = false);
    if (intent == null) return;
    final t = PaymentTracker.forApi(state.api, intent, interval: widget.pollInterval)..start();
    t.addListener(() {
      if (mounted) setState(() {});
    });
    setState(() => _tracker = t);
    if (intent.channel == PaymentChannel.card && intent.checkoutUrl != null) await _openCheckout(intent.checkoutUrl!);
  }

  Future<void> _openCheckout(String url) async {
    final uri = Uri.tryParse(url);
    if (uri == null || !(uri.scheme == 'https' || uri.scheme == 'http')) {
      showToast(context, 'Demo checkout: the payment completes by itself.', warn: true);
      return;
    }
    final ok = await launchUrl(uri, mode: LaunchMode.inAppBrowserView, webOnlyWindowName: '_blank');
    if (!ok && mounted) showToast(context, 'Could not open the card payment page.', error: true);
  }

  void _restart() {
    _tracker?.dispose();
    setState(() {
      _tracker = null;
      _idempotencyKey = GatewayApi.newIdempotencyKey();
    });
  }

  @override
  Widget build(BuildContext context) {
    return FeatureScaffold(
      title: widget.spec.heading,
      body: _tracker == null ? _form() : PaymentProgressView(tracker: _tracker!, onTryAgain: _restart, onOpenCheckout: _openCheckout),
    );
  }

  Widget _form() {
    final s = widget.spec;
    return Form(
      key: _formKey,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
        children: [
          if (s.forWhom != null) PageHeader(s.heading, subtitle: 'On behalf of ${s.forWhom}'),
          if (s.isShares) ...[
            const SectionTitle('Number of shares'),
            Panel(
              child: Column(children: [
                Row(children: [
                  IconButton.filledTonal(
                    key: const Key('shares-minus'),
                    onPressed: _shares > s.minShares ? () => setState(() => _shares = (_shares - 1).clamp(s.minShares, 1 << 20)) : null,
                    icon: const Icon(Icons.remove),
                  ),
                  Expanded(
                    child: Column(children: [
                      Text('$_shares', key: const Key('shares-count'), style: const TextStyle(fontSize: 30, fontWeight: FontWeight.w800)),
                      Text(_shares == 1 ? 'share' : 'shares', style: const TextStyle(color: PivoColors.muted)),
                    ]),
                  ),
                  IconButton.filledTonal(
                    key: const Key('shares-plus'),
                    onPressed: _shares < (s.maxShares ?? 1 << 20) ? () => setState(() => _shares = (_shares + 1).clamp(s.minShares, s.maxShares ?? 1 << 20)) : null,
                    icon: const Icon(Icons.add),
                  ),
                ]),
                const SizedBox(height: 8),
                Text('${fmtMoney(s.shareUnitPrice!)} per share · you can buy up to ${s.maxShares ?? '—'} more',
                    style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
              ]),
            ),
          ] else ...[
            const SectionTitle('Amount'),
            TextFormField(
              controller: _amount,
              enabled: s.fixedAmount == null,
              keyboardType: TextInputType.number,
              inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(9)],
              decoration: InputDecoration(prefixText: 'UGX ', helperText: s.fixedAmount != null ? 'Set by the Scheme' : 'Minimum ${fmtMoney(s.minAmount)}'),
              onChanged: (_) => setState(() {}),
              validator: (_) => _total < s.minAmount ? 'Enter at least ${fmtMoney(s.minAmount)}' : null,
            ),
            if (s.fixedAmount == null) ...[
              const SizedBox(height: 10),
              AmountChips(
                amounts: [s.minAmount < 20000 ? 20000 : s.minAmount, 50000, 100000, 200000],
                selected: _total,
                onSelect: (a) => setState(() => _amount.text = '$a'),
              ),
            ],
          ],
          const SectionTitle('Pay with'),
          const Card(
            margin: EdgeInsets.only(bottom: 8),
            child: ListTile(
              key: Key('channel-card'),
              leading: Icon(Icons.credit_card_rounded),
              title: Text('Visa / Mastercard', style: TextStyle(fontWeight: FontWeight.w700)),
              subtitle: Text('Pay on the secure card page', style: TextStyle(fontSize: 12)),
            ),
          ),
          const SizedBox(height: 8),
          TextFormField(
            key: const Key('payer'),
            controller: _payer,
            keyboardType: TextInputType.emailAddress,
            decoration: const InputDecoration(labelText: 'Email for the receipt'),
            validator: (v) => _payerError(v ?? ''),
          ),
          const SizedBox(height: 20),
          FilledButton(
            key: const Key('pay-submit'),
            onPressed: _busy ? null : _submit,
            child: _busy
                ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white))
                : Text('Pay ${fmtMoney(_total)}'),
          ),
          const SizedBox(height: 10),
          const Text('Your account is credited only after the payment provider confirms the payment.',
              textAlign: TextAlign.center, style: TextStyle(fontSize: 12, color: PivoColors.muted)),
        ],
      ),
    );
  }
}

/// Live status of one payment. Wording follows [PaymentPhase]: "Completed" only when posted.
class PaymentProgressView extends StatelessWidget {
  const PaymentProgressView({super.key, required this.tracker, this.onTryAgain, this.onOpenCheckout});
  final PaymentTracker tracker;
  final VoidCallback? onTryAgain;
  final void Function(String url)? onOpenCheckout;

  @override
  Widget build(BuildContext context) {
    final i = tracker.intent;
    final (icon, title, body) = _copy(i);
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 32),
      children: [
        Center(
          child: Container(
            width: 76,
            height: 76,
            decoration: BoxDecoration(color: i.statusColor.withValues(alpha: 0.12), shape: BoxShape.circle),
            child: Icon(icon, size: 38, color: i.statusColor),
          ),
        ),
        const SizedBox(height: 14),
        Text(title, key: const Key('payment-title'), textAlign: TextAlign.center, style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
        const SizedBox(height: 6),
        Text(body, textAlign: TextAlign.center, style: const TextStyle(color: PivoColors.muted, height: 1.4)),
        if (tracker.polling) ...[
          const SizedBox(height: 16),
          const LinearProgressIndicator(minHeight: 3),
        ],
        const SizedBox(height: 18),
        Panel(
          child: Column(children: [
            InfoRow('For', PaymentPurpose.label(i.purpose)),
            InfoRow('Amount', fmtMoney(i.amount, i.currency), bold: true),
            InfoRow('Channel', PaymentChannel.label(i.channel)),
            if (i.reference.isNotEmpty) InfoRow('Reference', i.reference),
            if (i.receiptNo != null) InfoRow('Receipt', i.receiptNo!),
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Align(alignment: Alignment.centerRight, child: StatusPill(i.statusLabel, color: i.statusColor)),
            ),
          ]),
        ),
        const SizedBox(height: 16),
        if (i.checkoutUrl != null && i.phase == PaymentPhase.awaitingPayer)
          OutlinedButton.icon(
            onPressed: () => onOpenCheckout?.call(i.checkoutUrl!),
            icon: const Icon(Icons.open_in_new_rounded),
            label: const Text('Open card payment page'),
          ),
        if (i.isPosted)
          FilledButton.icon(
            key: const Key('download-receipt'),
            onPressed: () => downloadAndSave(context, () => context.read<AppState>().api.receiptPdf(i.id), 'receipt-${i.receiptNo ?? i.reference}.pdf'),
            icon: const Icon(Icons.download_rounded),
            label: const Text('Download receipt'),
          ),
        if (!tracker.polling && !i.isFinal)
          OutlinedButton.icon(onPressed: tracker.start, icon: const Icon(Icons.refresh_rounded), label: const Text('Check status')),
        if (i.phase == PaymentPhase.failed && onTryAgain != null)
          FilledButton(onPressed: onTryAgain, child: const Text('Try again')),
        const SizedBox(height: 8),
        TextButton(
          onPressed: () {
            context.read<AppState>().refreshBundle();
            Navigator.of(context).maybePop();
          },
          child: const Text('Done'),
        ),
      ],
    );
  }

  (IconData, String, String) _copy(PaymentIntent i) {
    final timedOut = tracker.timedOut;
    switch (i.phase) {
      case PaymentPhase.awaitingPayer:
        if (timedOut) {
          return (Icons.hourglass_bottom_rounded, 'Still waiting', 'We have not heard back yet. You can check again, or find this payment later in Payments.');
        }
        return (Icons.credit_card_rounded, 'Finish on the card page',
            'Complete the payment on the secure card page. This screen updates by itself.');
      case PaymentPhase.confirming:
        return (Icons.sync_rounded, 'Being checked', i.message ?? 'Your payment is being checked by the SACCO. Keep the reference ${i.reference}.');
      case PaymentPhase.crediting:
        return (Icons.downloading_rounded, 'Payment received', 'The provider confirmed your payment. We are crediting your account now — this is not complete yet.');
      case PaymentPhase.complete:
        return (Icons.check_circle_rounded, 'Payment complete', 'The money is in your account. A receipt is ready.');
      case PaymentPhase.pendingApproval:
        return (Icons.fact_check_rounded, 'Awaiting approval', 'Your payment was received and is waiting for staff approval before it shows in your account.');
      case PaymentPhase.needsAttention:
        return (Icons.support_agent_rounded, 'Received — under review', 'We received your money but could not credit it automatically. Staff will complete it; keep the reference ${i.reference}.');
      case PaymentPhase.failed:
        return (Icons.cancel_rounded, 'Payment not completed', i.failureReason ?? i.message ?? 'No money was taken. You can try again.');
    }
  }
}

/// Payment detail from history (tracks it live if still in progress).
class PaymentDetailScreen extends StatefulWidget {
  const PaymentDetailScreen({super.key, required this.intent});
  final PaymentIntent intent;
  @override
  State<PaymentDetailScreen> createState() => _PaymentDetailScreenState();
}

class _PaymentDetailScreenState extends State<PaymentDetailScreen> {
  late final PaymentTracker _t;
  @override
  void initState() {
    super.initState();
    _t = PaymentTracker.forApi(context.read<AppState>().api, widget.intent)
      ..addListener(() {
        if (mounted) setState(() {});
      });
    if (!widget.intent.isFinal) {
      _t.start();
      _t.refresh();
    }
  }

  @override
  void dispose() {
    _t.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) =>
      FeatureScaffold(title: PaymentPurpose.label(widget.intent.purpose), body: PaymentProgressView(tracker: _t));
}
