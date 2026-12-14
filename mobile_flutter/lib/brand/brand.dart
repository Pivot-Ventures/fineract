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
    this.secondary,
    this.background = const Color(0xFFF4F5F7),
    this.ink = const Color(0xFF1A1C22),
    this.darkSurface,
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

  /// Second brand colour for accents on dark backgrounds (Zera: sprout green).
  final Color? secondary;

  /// Page background behind cards.
  final Color background;

  /// Body text colour.
  final Color ink;

  /// Background of the sign-in / welcome screens; defaults to [accent900].
  final Color? darkSurface;
}

/// Brand typography. Null families mean the platform font (Roboto on Android, SF on iOS).
class BrandFonts {
  const BrandFonts({this.body, this.display, this.displayItalic = false});

  /// Text everywhere (bundled in pubspec so it works offline and on web without a CDN).
  final String? body;

  /// Large headlines on welcome / sign-in screens.
  final String? display;

  /// Whether the display face has an italic used for emphasis ("Save. *Invest.* Build.").
  final bool displayItalic;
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
    this.taglineEmphasis,
    required this.logoAsset,
    required this.colors,
    required this.supportHint,
    this.fonts = const BrandFonts(),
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

  /// Part of [tagline] set in the accent italic on dark screens, e.g. "Invest." in "Save. Invest. Build.".
  final String? taglineEmphasis;
  final String logoAsset;
  final BrandColors colors;
  final String supportHint;
  final BrandFonts fonts;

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
    tagline: 'Save. Invest. Build.',
    taglineEmphasis: 'Invest.',
    logoAsset: 'assets/brand/zera_logo.svg',
    supportHint: 'Questions? Use Help & support in the app.',
    showBills: false,
    showLoans: false,
    showTransfers: false,
    // From zeracovenantscheme.org (CSS tokens --forest, --deep, --sprout, --clay, --ink, --paper)
    // and the shield emblem (forest green, sprout green, flame orange).
    colors: BrandColors(
      accent: Color(0xFF017949),
      accent600: Color(0xFF01653D),
      accent900: Color(0xFF05301F),
      accent100: Color(0xFFD7ECE2),
      accent50: Color(0xFFEDF6F1),
      highlight: Color(0xFFF7941D),
      onDarkLink: Color(0xFFA5C540),
      secondary: Color(0xFFA5C540),
      background: Color(0xFFF9F7F3),
      ink: Color(0xFF0C2A1C),
      darkSurface: Color(0xFF05301F),
    ),
    fonts: BrandFonts(body: 'InstrumentSans', display: 'InstrumentSerif', displayItalic: true),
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
