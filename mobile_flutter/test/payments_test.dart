import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/features/payments/pay_screen.dart';
import 'package:pivosacc/features/payments/payment_tracker.dart';
import 'package:pivosacc/features/payments/payments_api.dart';
import 'helpers.dart';

PaymentIntent intent(String status) =>
    PaymentIntent(id: 'pi_1', purpose: PaymentPurpose.savingsDeposit, status: status, amount: 20000, channel: 'card');

void main() {
  group('status semantics', () {
    test('only posted means the money is in the account', () {
      for (final s in ['created', 'pending', 'verifying', 'succeeded', 'failed', 'expired', 'reversed', 'post_failed', 'posted_pending_approval']) {
        expect(intent(s).isPosted, isFalse, reason: s);
      }
      expect(intent('posted').isPosted, isTrue);
      expect(intent('posted').phase, PaymentPhase.complete);
    });

    test('succeeded is not final; posted, failed, post_failed and pending approval are', () {
      expect(intent('succeeded').isFinal, isFalse);
      expect(intent('succeeded').phase, PaymentPhase.crediting);
      expect(intent('verifying').isFinal, isFalse);
      expect(intent('pending').isFinal, isFalse);
      for (final s in ['posted', 'failed', 'expired', 'reversed', 'post_failed', 'posted_pending_approval']) {
        expect(intent(s).isFinal, isTrue, reason: s);
      }
    });

    test('Ugandan MSISDN normalisation', () {
      expect(normaliseUgMsisdn('0772 123456'), '256772123456');
      expect(normaliseUgMsisdn('+256 772 123456'), '256772123456');
      expect(normaliseUgMsisdn('772123456'), '256772123456');
      expect(normaliseUgMsisdn('0412 345678'), isNull);
    });
  });

  group('PaymentTracker', () {
    testWidgets('keeps polling through succeeded and stops at posted', (t) async {
      final script = ['pending', 'succeeded', 'succeeded', 'posted', 'posted'];
      var calls = 0;
      final tracker = PaymentTracker((id) async => intent(script[calls++]), intent('created'), interval: const Duration(seconds: 1))..start();
      final seen = <String>[];
      tracker.addListener(() => seen.add(tracker.intent.status));
      for (var i = 0; i < 6; i++) {
        await t.pump(const Duration(seconds: 1));
      }
      expect(seen.where((s) => s != seen.last).toList(), containsAllInOrder(['pending', 'succeeded']));
      expect(tracker.intent.status, 'posted');
      expect(tracker.polling, isFalse);
      expect(calls, 4, reason: 'no polling after posted');
      tracker.dispose();
    });

    testWidgets('stops on failure and gives up after the timeout', (t) async {
      final failing = PaymentTracker((id) async => intent('failed'), intent('pending'), interval: const Duration(seconds: 1))..start();
      await t.pump(const Duration(seconds: 1));
      await t.pump();
      expect(failing.polling, isFalse);
      expect(failing.intent.phase, PaymentPhase.failed);
      failing.dispose();

      final stuck = PaymentTracker((id) async => intent('pending'), intent('pending'),
          interval: const Duration(seconds: 1), giveUpAfter: const Duration(seconds: 3))
        ..start();
      // Timer.periodic runs on fake time but the give-up check uses the wall clock: simulate by
      // waiting for real time inside runAsync.
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 3100)));
      await t.pump(const Duration(seconds: 1));
      await t.pump();
      expect(stuck.timedOut, isTrue);
      expect(stuck.polling, isFalse);
      stuck.dispose();
    });
  });

  group('PayScreen', () {
    Future<FakeBackend> start(WidgetTester t, List<String> script) async {
      tallView(t);
      final backend = FakeBackend(paymentScript: script);
      final (state, _) = await makeState(backend: backend);
      state.api.token = 'tok';
      backend.sessions['tok'] = {'kind': 'member', 'memberNo': '000000001'};
      await t.pumpWidget(wrap(
        state,
        const PayScreen(
          spec: PaymentSpec(purpose: PaymentPurpose.savingsDeposit, targetId: 1, minAmount: 1000, suggestedAmount: 20000),
          pollInterval: Duration(seconds: 1),
        ),
      ));
      await settle(t);
      expect(PaymentChannel.all, [PaymentChannel.card]);
      expect(find.byKey(const Key('channel-card')), findsOneWidget);
      expect(find.text('MTN Mobile Money'), findsNothing);
      await t.enterText(find.byKey(const Key('payer')), '0772123456');
      await t.tap(find.byKey(const Key('pay-submit')));
      await settle(t);
      expect(find.text('Enter the email for the card receipt'), findsOneWidget);
      await t.enterText(find.byKey(const Key('payer')), 'Grace@Example.com');
      await t.tap(find.byKey(const Key('pay-submit')));
      await settle(t);
      await t.tap(find.text('Pay').last); // confirm dialog
      await settle(t);
      return backend;
    }

    String title(WidgetTester t) => t.widget<Text>(find.byKey(const Key('payment-title'))).data!;

    testWidgets('succeeded shows "received, crediting" — complete only once posted', (t) async {
      final backend = await start(t, ['pending', 'succeeded', 'posted']);
      expect(title(t), 'Finish on the card page');
      final sent = backend.intents.values.single;
      expect(sent['channel'], 'card');
      expect(sent['payer'], 'grace@example.com');
      expect(find.text('Demo checkout: the payment completes by itself.'), findsOneWidget, reason: 'checkout URL opened');

      await t.pump(const Duration(seconds: 1));
      await settle(t);
      expect(title(t), 'Finish on the card page');
      expect(find.text('Open card payment page'), findsOneWidget);

      await t.pump(const Duration(seconds: 1));
      await settle(t);
      expect(title(t), 'Payment received');
      expect(find.textContaining('not complete yet'), findsOneWidget);
      expect(find.byKey(const Key('download-receipt')), findsNothing);

      await t.pump(const Duration(seconds: 1));
      await settle(t);
      expect(title(t), 'Payment complete');
      expect(find.byKey(const Key('download-receipt')), findsOneWidget);
      expect(backend.savingsBalance, 340000 + 20000);
    });

    testWidgets('post_failed tells the member staff will finish it', (t) async {
      await start(t, ['succeeded', 'post_failed']);
      await t.pump(const Duration(seconds: 1));
      await settle(t);
      await t.pump(const Duration(seconds: 1));
      await settle(t);
      expect(title(t), 'Received — under review');
      expect(find.byKey(const Key('download-receipt')), findsNothing);
    });

    testWidgets('share purchase picker respects the limit', (t) async {
      tallView(t);
      final (state, _) = await makeState();
      await t.pumpWidget(wrap(
        state,
        const PayScreen(spec: PaymentSpec(purpose: PaymentPurpose.sharePurchase, shareUnitPrice: 50000, maxShares: 2, minAmount: 50000)),
      ));
      await settle(t);
      expect(find.text('Pay UGX 50,000'), findsOneWidget);
      await t.tap(find.byKey(const Key('shares-plus')));
      await t.pump();
      expect(find.text('Pay UGX 100,000'), findsOneWidget);
      await t.tap(find.byKey(const Key('shares-plus')));
      await t.pump();
      expect(t.widget<Text>(find.byKey(const Key('shares-count'))).data, '2');
      await t.tap(find.byKey(const Key('shares-minus')));
      await t.tap(find.byKey(const Key('shares-minus')));
      await t.pump();
      expect(t.widget<Text>(find.byKey(const Key('shares-count'))).data, '1');
    });
  });
}
