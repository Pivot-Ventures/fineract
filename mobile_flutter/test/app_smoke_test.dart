import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/brand/brand.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/features/feature_entry.dart';
import 'package:pivosacc/features/registry.dart';
import 'package:pivosacc/main.dart';
import 'package:pivosacc/state/app_state.dart';
import 'helpers.dart';

Future<void> pin(WidgetTester t, String p) async {
  for (final c in p.split('')) {
    await t.tap(find.text(c).last);
    await t.pump();
  }
  await settle(t);
}

Future<AppState> activateMember(WidgetTester t) async {
  final (state, _) = await makeState();
  await t.pumpWidget(MemberApp(state: state));
  await settle(t);
  await t.tap(find.byKey(const Key('welcome-sign-in')));
  await t.pumpAndSettle();
  await t.tap(find.byKey(const Key('welcome-activate')));
  await settle(t);
  await t.enterText(find.widgetWithText(TextFormField, 'Member number'), '000000001');
  await t.enterText(find.widgetWithText(TextFormField, 'Activation code'), FakeBackend.activationCode);
  await t.tap(find.text('Continue'));
  await settle(t);
  await pin(t, '1357');
  await pin(t, '1357');
  await settle(t, const Duration(milliseconds: 600));
  expect(state.phase, AuthPhase.unlocked);
  return state;
}

void main() {
  tearDown(() => Brand.current = Brand.pivot);

  testWidgets('Zera build: activate, dashboard, every feature screen opens without errors', (t) async {
    tallView(t);
    Brand.current = Brand.zera;
    final state = await activateMember(t);

    // Dashboard (3.6): member number, totals, obligations.
    expect(find.text('Member no. 000000001'), findsOneWidget);
    expect(find.text('UGX 340,000'), findsWidgets);
    expect(find.text('UGX 150,000'), findsOneWidget, reason: 'share capital 3 × 50,000');
    expect(find.text('Membership & subscription'), findsOneWidget);

    // Tabs.
    for (final tab in ['Savings', 'Inbox', 'More', 'Pay', 'Home']) {
      await t.tap(find.text(tab).last);
      await settle(t, const Duration(milliseconds: 400));
      expect(t.takeException(), isNull, reason: tab);
    }

    // Every registered feature entry.
    for (final e in allFeatureEntries) {
      final nav = t.state<NavigatorState>(find.byType(Navigator).first);
      nav.push(MaterialPageRoute(builder: e.builder));
      await settle(t, const Duration(milliseconds: 600));
      expect(t.takeException(), isNull, reason: e.id);
      expect(find.text('This is not available yet. Please check again later.'), findsNothing, reason: e.id);
      nav.pop();
      await settle(t);
    }
    expect(entriesIn(FeatureSection.groups).map((e) => e.id), containsAll(['children', 'institutions', 'approvals']));

    // Locking closes pushed screens and shows the PIN screen.
    final nav = t.state<NavigatorState>(find.byType(Navigator).first);
    nav.push(MaterialPageRoute(builder: allFeatureEntries.first.builder));
    await settle(t);
    state.lock(reason: 'test');
    await settle(t);
    expect(find.text('Welcome Grace'), findsOneWidget);
    expect(nav.canPop(), isFalse);
  });

  testWidgets('Pivosacc build keeps the banking tabs', (t) async {
    tallView(t);
    Brand.current = Brand.pivot;
    final state = await activateMember(t);
    for (final tab in ['Transfer', 'Bills', 'Loans', 'More']) {
      expect(find.text(tab), findsWidgets, reason: tab);
    }
    expect(find.text('Deposit'), findsWidgets);
    expect(find.text('Inbox'), findsNothing);
    state.lock();
    await settle(t);
  });
}
