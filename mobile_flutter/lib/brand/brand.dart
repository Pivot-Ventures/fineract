import 'package:flutter/material.dart';

/// Which white-label build this is. Chosen at build time:
///   flutter build web --dart-define=BRAND=zera
///   flutter build apk --dart-define=BRAND=pivot
/// Default is `pivot` so existing Pivosacc build commands keep producing the same app.
const String kBrandId = String.fromEnvironment('BRAND', defaultValue: 'pivot');

/// Colour tokens a brand can swap. Everything else in the palette (money green/red, muted greys)
/// is shared across brands so amounts read the same in every build.
class BrandColors {
  const BrandColors({
    required this.accent,
    required this.accent600,
    required this.accent900,
    required this.accent100,
    required this.accent50,
    required this.highlight,
    required this.onDarkLink,
  });

  /// Primary brand colour (buttons, links, selected tabs).
  final Color accent;
  final Color accent600;

  /// Darkest shade: headings, sign-in background.
  final Color accent900;
  final Color accent100;
  final Color accent50;

  /// Secondary brand colour (badges, ID card trim).
  final Color highlight;

  /// Link colour on the dark sign-in background.
  final Color onDarkLink;
}

/// Everything that differs between white-label builds: names, wording, colours, logo.
/// Shared UI reads from [Brand.current]; it never hard-codes an organisation name.
class Brand {
  const Brand({
    required this.id,
    required this.name,
    required this.shortName,
    required this.wordmark,
    required this.orgName,
    required this.branchWord,
    required this.communityName,
    required this.tagline,
    required this.logoAsset,
    required this.colors,
    required this.supportHint,
    this.showBills = true,
    this.showLoans = true,
    this.showTransfers = true,
  });

  final String id;

  /// Full product name, e.g. "Zera Covenant Scheme".
  final String name;

  /// Short name for tight spaces (app bar, launcher label), e.g. "Zera".
  final String shortName;

  /// Upper-case wordmark on the sign-in screen.
  final String wordmark;

  /// How the organisation refers to itself in sentences ("the Scheme", "Pivot SACCO").
  final String orgName;

  /// Where members go in person ("a Scheme office", "a Pivot SACCO branch").
  final String branchWord;

  /// The faith community whose membership details are captured at registration.
  final String communityName;
  final String tagline;
  final String logoAsset;
  final BrandColors colors;
  final String supportHint;

  /// Legacy banking tabs. Zera Phase 1–2 has no bill payments or loans (loans are Phase 3).
  final bool showBills;
  final bool showLoans;
  final bool showTransfers;

  static const zera = Brand(
    id: 'zera',
    name: 'Zera Covenant Scheme',
    shortName: 'Zera',
    wordmark: 'ZERA COVENANT SCHEME',
    orgName: 'the Scheme',
    branchWord: 'the Scheme office',
    communityName: 'Phaneroo',
    tagline: 'Save, own shares and grow together.',
    logoAsset: 'assets/brand/zera_logo.svg',
    supportHint: 'Questions? Use Help & support in the app.',
    showBills: false,
    showLoans: false,
    showTransfers: false,
    // Placeholder palette (deep green + gold) until the Scheme's brand guide is approved.
    colors: BrandColors(
      accent: Color(0xFF0F5B4F),
      accent600: Color(0xFF0B4A40),
      accent900: Color(0xFF062A25),
      accent100: Color(0xFFDDEFEA),
      accent50: Color(0xFFF0F7F5),
      highlight: Color(0xFFE3B04B),
      onDarkLink: Color(0xFF9FD8CB),
    ),
  );

  static const pivot = Brand(
    id: 'pivot',
    name: 'Pivosacc',
    shortName: 'Pivosacc',
    wordmark: 'PIVOSACC',
    orgName: 'Pivot SACCO',
    branchWord: 'a Pivot SACCO branch',
    communityName: 'Phaneroo',
    tagline: 'Check balances, send money to members and repay loans from your phone.',
    logoAsset: 'assets/brand/pivot_logo.svg',
    supportHint: 'Get help from Pivosacc',
    colors: BrandColors(
      accent: Color(0xFF21409A),
      accent600: Color(0xFF1B3480),
      accent900: Color(0xFF0B1633),
      accent100: Color(0xFFE9EDF8),
      accent50: Color(0xFFF3F5FB),
      highlight: Color(0xFF9E661F),
      onDarkLink: Color(0xFF8FA8E8),
    ),
  );

  static const all = {'zera': zera, 'pivot': pivot};

  static Brand byId(String id) => all[id.toLowerCase()] ?? pivot;

  /// The running brand. Tests may swap it (then rebuild the widget tree).
  static Brand current = byId(kBrandId);
}
