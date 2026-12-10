import 'package:flutter/material.dart';
import '../../api/gateway_api.dart';
import '../../models/json.dart';
import '../../theme.dart';

/// Payment purposes (docs/zera/PLATFORM.md, payments_intents.purpose).
class PaymentPurpose {
  static const joiningFee = 'joining_fee';
  static const annualSubscription = 'annual_subscription';
  static const sharePurchase = 'share_purchase';
  static const savingsDeposit = 'savings_deposit';
  static const childSavingsDeposit = 'child_savings_deposit';
  static const institutionSavingsDeposit = 'institution_savings_deposit';

  static String label(String p) => switch (p) {
        joiningFee => 'Joining fee',
        annualSubscription => 'Annual subscription',
        sharePurchase => 'Share purchase',
        savingsDeposit => 'Savings deposit',
        childSavingsDeposit => 'Child savings deposit',
        institutionSavingsDeposit => 'Group savings deposit',
        _ => 'Payment',
      };
}

/// Payment channels. The gateway knows mtn, airtel, card and bank; the member app offers card
/// only ([all]). The other labels stay so older payments in the history still read correctly.
class PaymentChannel {
  static const mtn = 'mtn';
  static const airtel = 'airtel';
  static const card = 'card';
  static const bank = 'bank';
  static const all = [card];

  static String label(String c) => switch (c) {
        mtn => 'MTN Mobile Money',
        airtel => 'Airtel Money',
        card => 'Visa / Mastercard',
        bank => 'Bank transfer',
        _ => c,
      };

  static bool isMobileMoney(String c) => c == mtn || c == airtel;
}

/// How far a payment has got, from the member's point of view.
/// Only [complete] (status `posted`) means the money is in their account.
enum PaymentPhase {
  /// created / pending: waiting for the payer (approve the prompt, finish the card page, make the transfer).
  awaitingPayer,

  /// verifying: the provider says paid but the details do not match; held for staff to check.
  confirming,

  /// succeeded: the provider confirmed; crediting the account (not complete yet).
  crediting,

  /// posted: money is in the account.
  complete,

  /// posted_pending_approval: recorded, waiting for staff approval before it shows.
  pendingApproval,

  /// post_failed: money received but could not be credited automatically; staff will fix it.
  needsAttention,

  /// failed / expired / reversed: no money moved (or it was returned).
  failed,
}

class PaymentIntent {
  PaymentIntent({
    required this.id,
    required this.purpose,
    required this.status,
    required this.amount,
    this.currency = 'UGX',
    this.channel = '',
    this.reference = '',
    this.checkoutUrl,
    this.receiptNo,
    this.createdAt,
    this.message,
    this.failureReason,
    this.targetId,
    this.shares,
  });

  factory PaymentIntent.fromJson(Map j) {
    final m = jMap(j);
    return PaymentIntent(
      id: jStr(m['id']),
      purpose: jStr(m['purpose']),
      status: jStr(m['status'], 'created'),
      amount: jNum(m['amount']),
      currency: jStr(m['currency'], 'UGX'),
      channel: jStr(m['channel']),
      reference: jStr(m['reference']),
      checkoutUrl: jStrOrNull(m['checkoutUrl']),
      receiptNo: jStrOrNull(m['receiptNo']),
      createdAt: jDate(m['createdAt']),
      message: jStrOrNull(m['message']),
      failureReason: jStrOrNull(m['failureReason']),
      targetId: jIntOrNull(m['targetId']),
      shares: jIntOrNull(m['shares']),
    );
  }

  final String id;
  final String purpose;
  final String status;
  final double amount;
  final String currency;
  final String channel;
  final String reference;
  final String? checkoutUrl;
  final String? receiptNo;

  /// Epoch seconds from the gateway, as local time.
  final DateTime? createdAt;

  /// The gateway's member-facing sentence for the status.
  final String? message;

  /// Why it failed / expired / was reversed (only then).
  final String? failureReason;
  final int? targetId;

  /// Shares bought (share_purchase only).
  final int? shares;

  PaymentPhase get phase => phaseOf(status);

  static PaymentPhase phaseOf(String status) => switch (status) {
        'posted' => PaymentPhase.complete,
        'succeeded' => PaymentPhase.crediting,
        'verifying' => PaymentPhase.confirming,
        'posted_pending_approval' => PaymentPhase.pendingApproval,
        'post_failed' => PaymentPhase.needsAttention,
        'failed' || 'expired' || 'reversed' => PaymentPhase.failed,
        _ => PaymentPhase.awaitingPayer,
      };

  /// Only `posted` counts as money in the account.
  bool get isPosted => status == 'posted';

  /// Nothing more will happen without staff action; stop polling.
  bool get isFinal => const {
        PaymentPhase.complete,
        PaymentPhase.failed,
        PaymentPhase.needsAttention,
        PaymentPhase.pendingApproval,
      }.contains(phase);

  String get statusLabel => switch (phase) {
        PaymentPhase.awaitingPayer => 'Waiting for payment',
        PaymentPhase.confirming => 'Being checked',
        PaymentPhase.crediting => 'Received · crediting',
        PaymentPhase.complete => 'Completed',
        PaymentPhase.pendingApproval => 'Awaiting approval',
        PaymentPhase.needsAttention => 'Being reviewed',
        PaymentPhase.failed => status == 'reversed' ? 'Reversed' : (status == 'expired' ? 'Expired' : 'Failed'),
      };

  Color get statusColor => switch (phase) {
        PaymentPhase.complete => PivoColors.deposit,
        PaymentPhase.failed => PivoColors.withdraw,
        PaymentPhase.needsAttention => PivoColors.withdraw,
        PaymentPhase.pendingApproval => PivoColors.accent,
        _ => PivoColors.ochre,
      };
}

/// Payments (gateway app/routers/payments.py; docs/zera/PLATFORM.md "Payment intents").
/// Intent view: {id, purpose, targetType, targetId, amount, currency, channel, payer (masked),
/// status, message, reference, receiptNo, shares, checkoutUrl, bankInstructions, instructions,
/// failureReason, createdAt, updatedAt, postedAt, expiresAt} (times in epoch seconds).
extension PaymentsApi on GatewayApi {
  /// POST /v1/payments {purpose, targetId?, amount (whole UGX), channel, payer, idempotencyKey}.
  /// For card, `payer` is the receipt email; the answer carries `checkoutUrl`. Without targetId
  /// the gateway picks the member's own savings / share account or the oldest open fee charge.
  Future<PaymentIntent> createPayment({
    required String purpose,
    int? targetId,
    required int amount,
    required String channel,
    required String payer,
    required String idempotencyKey,
  }) async {
    final d = await request('POST', '/v1/payments', body: {
      'purpose': purpose,
      'targetId': ?targetId,
      'amount': amount,
      'channel': channel,
      'payer': payer,
      'idempotencyKey': idempotencyKey,
    });
    return PaymentIntent.fromJson(jMap(d));
  }

  Future<PaymentIntent> payment(String id) async =>
      PaymentIntent.fromJson(jMap(await request('GET', '/v1/payments/${Uri.encodeComponent(id)}')));

  /// GET /v1/payments?status&purpose&limit&offset → {items, total}.
  Future<List<PaymentIntent>> payments({String? purpose, int limit = 50}) async {
    final d = await request('GET', '/v1/payments', query: {'purpose': purpose, 'limit': limit});
    return jItems(d).map(PaymentIntent.fromJson).toList();
  }
}

/// Normalise a Ugandan mobile number to 2567XXXXXXXX; null when it is not one.
String? normaliseUgMsisdn(String raw) {
  var d = raw.replaceAll(RegExp(r'\D'), '');
  if (d.startsWith('0') && d.length == 10) d = '256${d.substring(1)}';
  if (d.length == 9 && d.startsWith('7')) d = '256$d';
  return RegExp(r'^2567\d{8}$').hasMatch(d) ? d : null;
}
