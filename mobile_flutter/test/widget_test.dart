import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/brand/brand.dart';
import 'package:pivosacc/features/registration/welcome_screen.dart';
import 'package:pivosacc/theme.dart';
import 'helpers.dart';

void main() {
  tearDown(() => Brand.current = Brand.pivot);

  test('theme builds', () {
    final t = buildAppTheme();
    expect(t.useMaterial3, isTrue);
  });

  test('unknown brand id falls back to pivot', () {
    expect(Brand.byId('zera').id, 'zera');
    expect(Brand.byId('ZERA').id, 'zera');
    expect(Brand.byId('nope').id, 'pivot');
  });

  testWidgets('brand switching changes names and colours in shared UI', (t) async {
    for (final b in [Brand.zera, Brand.pivot]) {
      Brand.current = b;
      final (state, _) = await makeState();
      // Brand is fixed per build; tear the tree down so const widgets rebuild with the new one.
      await t.pumpWidget(const SizedBox());
      await t.pumpWidget(wrap(state, const WelcomeScreen()));
      await settle(t);
      expect(find.text(b.wordmark), findsOneWidget);
      expect(buildAppTheme().colorScheme.primary, b.colors.accent);
      expect(PivoColors.accent900, b.colors.accent900);
      final scaffold = t.widget<Scaffold>(find.byType(Scaffold).first);
      expect(scaffold.backgroundColor, b.colors.darkSurface ?? b.colors.accent900);
    }
    // The other brand's name never leaks into shared UI.
    Brand.current = Brand.zera;
    final (state, _) = await makeState();
    await t.pumpWidget(const SizedBox());
    await t.pumpWidget(wrap(state, const WelcomeScreen()));
    await settle(t);
    expect(find.textContaining('Pivosacc'), findsNothing);
    expect(find.textContaining('Pivot SACCO'), findsNothing);
  });
}
