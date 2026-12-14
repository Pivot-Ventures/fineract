import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/api/gateway_api.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/features/children/children_api.dart';
import 'package:pivosacc/features/content/content_api.dart';
import 'package:pivosacc/features/dashboard/dashboard_api.dart';
import 'package:pivosacc/features/goals/goals_api.dart';
import 'package:pivosacc/features/institutions/institutions_api.dart';
import 'package:pivosacc/features/member_card/member_card_api.dart';
import 'package:pivosacc/features/notifications/notifications_api.dart';
import 'package:pivosacc/features/payments/payments_api.dart';
import 'package:pivosacc/features/profile/profile_api.dart';
import 'package:pivosacc/features/support/support_api.dart';
import 'helpers.dart';

/// Parsing of the real gateway response shapes (routers/*.py) and the request bodies the app sends.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('GET /v1/obligations adapter', () {
    Map<String, dynamic> body({Map<String, dynamic>? joining, Map<String, dynamic>? sub, Map<String, dynamic>? shares, Map<String, dynamic>? savings}) => {
          'currency': 'UGX',
          'status': 'action_needed',
          'joiningFee': joining ?? {'status': 'paid', 'amount': 50000, 'paid': 50000, 'outstanding': 0},
          'subscription': sub ??
              {'status': 'paid', 'amount': 20000, 'periodStart': '2026-01-01', 'periodEnd': '2026-12-31', 'renewalDate': '2027-01-01', 'outstanding': 0, 'arrears': 0},
          'shares': shares ?? {'held': 2, 'pending': 0, 'required': 1, 'limit': 10, 'unitPrice': 50000, 'status': 'ok'},
          'savings': savings ?? {'applies': true, 'monthlyMinimum': 20000, 'thisMonth': 25000, 'metThisMonth': true, 'shortfallThisMonth': 0},
          'actions': [],
        };

    test('paid member in good standing', () {
      final o = Obligations(body());
      expect(o.outstanding, isEmpty);
      expect(o.subscriptionPaidUntil, DateTime(2026, 12, 31));
      expect(o.nextSubscriptionDue, DateTime(2027, 1, 1));
      expect(o.byKind('savings')!.settled, isTrue);
    });

    test('outstanding joining fee is payable for its exact amount', () {
      final o = Obligations(body(joining: {'status': 'outstanding', 'amount': 50000, 'paid': 10000, 'outstanding': 40000}));
      final j = o.byKind('joining_fee')!;
      expect(j.payable, isTrue);
      expect(j.payAmount, 40000);
      expect(j.purpose, 'joining_fee');
      expect(j.targetId, isNull, reason: 'the gateway finds the charge itself');
    });

    test('joining fee not raised / not required is not offered', () {
      for (final s in ['not_raised', 'not_required', 'not_configured']) {
        final j = Obligations(body(joining: {'status': s, 'amount': 50000, 'outstanding': 0})).byKind('joining_fee')!;
        expect(j.settled, isTrue, reason: s);
        expect(j.payable, isFalse, reason: s);
      }
    });

    test('subscription renewal due but not raised yet is not payable; grace and arrears are', () {
      final coming = Obligations(body(sub: {'status': 'due', 'amount': 20000, 'dueDate': '2027-01-01', 'renewalDate': '2027-01-01', 'outstanding': 0, 'arrears': 0}));
      expect(coming.byKind('annual_subscription')!.payable, isFalse);
      expect(coming.reminders.single.message, contains('renews'));

      final grace = Obligations(body(sub: {'status': 'grace', 'amount': 20000, 'dueDate': '2026-12-01', 'graceEndsOn': '2026-12-31', 'outstanding': 20000, 'arrears': 0}));
      expect(grace.byKind('annual_subscription')!.payAmount, 20000);
      expect(grace.reminders.single.message, contains('grace period'));

      final arrears = Obligations(body(sub: {'status': 'overdue', 'amount': 20000, 'dueDate': '2026-12-01', 'outstanding': 20000, 'arrears': 20000}));
      final a = arrears.byKind('annual_subscription')!;
      expect(a.overdue, isTrue);
      expect(a.outstanding, 40000);
      expect(a.payAmount, 20000, reason: 'oldest charge first, exact amount');

      final two = Obligations(body(sub: {
        'status': 'overdue', 'amount': 20000, 'outstanding': 20000, 'arrears': 15000,
        'dueCharges': [
          {'chargeId': 71, 'dueDate': '2026-01-01', 'amount': 15000},
          {'chargeId': 88, 'dueDate': '2027-01-01', 'amount': 20000},
        ],
      })).byKind('annual_subscription')!;
      expect(two.payAmount, 15000);
      expect(two.targetId, 71, reason: 'pays the oldest charge by id, one at a time');
    });

    test('minimum shares and monthly savings', () {
      final o = Obligations(body(
        shares: {'held': 0, 'pending': 1, 'required': 1, 'unitPrice': 50000, 'status': 'below_minimum'},
        savings: {'applies': true, 'monthlyMinimum': 20000, 'thisMonth': 5000, 'metThisMonth': false, 'shortfallThisMonth': 15000},
      ));
      expect(o.byKind('shares')!.shares, 1);
      expect(o.byKind('shares')!.outstanding, 50000);
      expect(o.byKind('savings')!.outstanding, 15000);
      expect(Obligations(body(savings: {'applies': false})).byKind('savings'), isNull);
    });
  });

  test('GET /v1/shares and /v1/savings/summary', () {
    final h = ShareHolding({
      'unitPrice': 50000, 'totalShares': 3, 'totalValue': 150000, 'minRequired': 1, 'maxAllowed': 10, 'kind': 'ordinary',
      'accounts': [
        {'id': 7, 'accountNo': '0007', 'active': true, 'shares': 3, 'pendingShares': 1, 'purchases': [{'date': '2026-10-01', 'type': 'purchase', 'shares': 3, 'amount': 150000, 'status': 'approved'}]},
      ],
      'pendingPayments': [{'id': 'pi_1', 'purpose': 'share_purchase', 'amount': 100000, 'status': 'pending'}],
    });
    expect(h.accountId, 7);
    expect(h.headroom, 10 - 3 - 1 - 2);
    expect(h.transactions.single.typeLabel, 'Purchase');

    final first = ShareHolding({'maxAllowed': 10, 'accounts': [{'id': 8, 'active': false, 'shares': 0, 'pendingShares': 1}]});
    expect(first.primary!.firstSubscription, isTrue);

    final s = SavingsSummary({
      'totalBalance': 340000, 'interestEarned': {'total': 1200},
      'accounts': [{'id': 1, 'accountNo': '0101', 'category': 'member', 'balance': 340000}],
      'thisMonth': {'deposited': 10000, 'minimum': 20000, 'met': false, 'applies': true},
    });
    expect(s.total, 340000);
    expect(s.monthProgress, 0.5);
    expect(s.primary!.id, 1);
    expect(s.interestTotal, 1200);
  });

  test('payment intent view: epoch times, failure reason, card checkout', () {
    final i = PaymentIntent.fromJson({
      'id': 'pi_1', 'purpose': 'savings_deposit', 'amount': 20000, 'currency': 'UGX', 'channel': 'card', 'status': 'failed',
      'message': 'The payment did not go through.', 'failureReason': 'Card declined', 'createdAt': 1765180800, 'checkoutUrl': null, 'shares': null,
    });
    expect(i.failureReason, 'Card declined');
    expect(i.createdAt, isNotNull);
    expect(i.phase, PaymentPhase.failed);
  });

  group('against the demo gateway', () {
    late GatewayApi api;
    late FakeBackend fake;
    setUp(() async {
      final (state, f) = await makeState();
      fake = f;
      await state.activate(memberNo: '000000001', code: FakeBackend.activationCode, pin: '1357');
      api = state.api;
      addTearDown(state.lock);
    });

    test('card payment: body, checkout URL, exact fee amount', () async {
      await expectLater(
        api.createPayment(purpose: 'annual_subscription', amount: 25000, channel: 'card', payer: 'grace@example.com', idempotencyKey: GatewayApi.newIdempotencyKey()),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'bad_amount')),
      );
      final i = await api.createPayment(purpose: 'annual_subscription', amount: 20000, channel: 'card', payer: 'grace@example.com', idempotencyKey: GatewayApi.newIdempotencyKey());
      expect(i.checkoutUrl, startsWith('demo://checkout/'));
      await expectLater(
        api.createPayment(purpose: 'joining_fee', amount: 50000, channel: 'card', payer: 'grace@example.com', idempotencyKey: GatewayApi.newIdempotencyKey()),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'nothing_due')),
      );
      expect((await api.payments()).single.id, i.id);
    });

    test('content, goals, support, preferences, card, profile, children, institutions parse', () async {
      final news = await api.announcements();
      expect(news.map((a) => a.id), containsAll([1, 2, 3]));
      expect(news.firstWhere((a) => a.id == 2).isOpportunity, isTrue);
      expect(news.firstWhere((a) => a.id == 1).isAgmNotice, isTrue);
      await api.markRead(1);
      expect(fake.readPosts, contains(1));
      expect((await api.education()), hasLength(2));

      final g = await api.createGoal(name: 'Car', targetAmount: 5000000, targetDate: DateTime.now().add(const Duration(days: 400)), savingsAccountId: 1);
      expect(g.accountId, 1);
      expect(g.monthlyNeeded, greaterThan(0));
      expect((await api.goals()).map((g) => g.id), contains(g.id));

      final e = await api.createEnquiry(subject: 'Receipt', category: 'statements', message: 'Where is my receipt?');
      expect(e.ref, 'ENQ-000001');
      expect((await api.enquiry(e.id)).messages.single.fromMember, isTrue);

      final prefs = await api.notificationPreferences();
      expect(prefs.isLocked('security', 'sms'), isTrue);
      final after = await api.setNotificationPreference('announcements', 'email', true);
      expect(after.isOn('announcements', 'email'), isTrue);
      await expectLater(api.setNotificationPreference('security', 'sms', false), throwsA(isA<ApiException>()));

      final card = await api.memberCard();
      expect(card.qrPayload, isNotEmpty);
      expect(card.schemeName, 'Zera Covenant Scheme');

      final p = await api.profile();
      expect(p.memberNo, '000000001');
      expect(p.phone, contains('•'));
      final r = await api.requestProfileChange(ProfileChangeKind.contact, {'email': 'new@example.com', 'phone': '+256772000999'});
      expect(r.applied, ['email']);
      expect(r.requests, hasLength(1));

      final kids = await api.children();
      expect(kids.single.id, 201);
      final kid = await api.child(201);
      expect(kid.savingsTarget, 21);
      expect(kid.canDeposit, isTrue);

      final orgs = await api.institutions();
      expect(orgs.single.kind, 'informal');
      expect(orgs.single.isSignatory, isTrue);
      final org = await api.institution(1);
      expect(org.savingsBalance, 2450000);
      final inbox = await api.approvals();
      expect(inbox.single.awaitingMe, isTrue);
      await api.decideApproval(inbox.single.id, approve: true, pin: '1357');
      expect((await api.approvals()).single.status, 'executed');
    });
  });
}
