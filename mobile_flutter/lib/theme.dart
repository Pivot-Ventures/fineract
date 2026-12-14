import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import 'brand/brand.dart';

class PivoColors {
  // Brand tokens: swap per white-label build in lib/brand/brand.dart.
  static Color get accent => Brand.current.colors.accent;
  static Color get accent600 => Brand.current.colors.accent600;
  static Color get accent900 => Brand.current.colors.accent900;
  static Color get accent100 => Brand.current.colors.accent100;
  static Color get accent50 => Brand.current.colors.accent50;
  static Color get highlight => Brand.current.colors.highlight;
  static Color get onDarkLink => Brand.current.colors.onDarkLink;
  static Color get secondary => Brand.current.colors.secondary ?? Brand.current.colors.highlight;
  static Color get ink => Brand.current.colors.ink;
  static Color get darkSurface => Brand.current.colors.darkSurface ?? Brand.current.colors.accent900;
  static const ochre = Color(0xFF9E661F);
  static const ochreSoft = Color(0xFFFBF1DF);
  static const good = Color(0xFF2E6B4F);
  static const goodSoft = Color(0xFFE8F3ED);
  static const deposit = Color(0xFF1B7A4A);
  static const depositSoft = Color(0xFFE6F6EE);
  static const withdraw = Color(0xFFC62828);
  static const withdrawSoft = Color(0xFFFDECEA);
  static Color get bg => Brand.current.colors.background;
  static const muted = Color(0xFF7A7A7D);
  static const momo = Color(0xFFFFCC00);
  static const airtel = Color(0xFFED1C24);
  static const nwsc = Color(0xFF0B6BCB);
  static const umeme = Color(0xFFF5A623);
  static const dstv = Color(0xFF5B2C8A);
  static const school = Color(0xFF1A8A7A);

  // Dock / nav semantic colors (Option B — always colored)
  static Color get navHome => Brand.current.colors.accent;
  static Color get navHomeMuted => Color.lerp(Brand.current.colors.accent, const Color(0xFFB8BEC6), 0.55)!;
  static const navTransfer = Color(0xFF0D9488);
  static const navTransferMuted = Color(0xFF6BB5AE);
  static const navBills = Color(0xFFD97706);
  static const navBillsMuted = Color(0xFFBE9660);
  static const navLoans = Color(0xFF9E661F);
  static const navLoansMuted = Color(0xFFAA8C5A);
  static const navMore = Color(0xFF64748B);
  static const navMoreMuted = Color(0xFF94A3B8);
}

/// Material theme for the running brand.
ThemeData buildAppTheme() {
  final base = ColorScheme.fromSeed(
    seedColor: PivoColors.accent,
    brightness: Brightness.light,
    primary: PivoColors.accent,
  );
  return ThemeData(
    useMaterial3: true,
    // A brand font is bundled and used everywhere. Otherwise: web gets bundled Roboto (no font
    // CDN) and phones keep their system font.
    fontFamily: Brand.current.fonts.body ?? (kIsWeb ? 'AppRoboto' : null),
    colorScheme: base.copyWith(
      primary: PivoColors.accent,
      secondary: PivoColors.good,
      error: PivoColors.withdraw,
      surface: Colors.white,
      onSurface: PivoColors.ink,
      surfaceContainerHighest: PivoColors.accent50,
    ),
    scaffoldBackgroundColor: PivoColors.bg,
    // ThemeData.light()'s text styles carry a baked-in Roboto family, so set the family here too.
    textTheme: ThemeData.light().textTheme.apply(
      fontFamily: Brand.current.fonts.body ?? (kIsWeb ? 'AppRoboto' : null),
      bodyColor: PivoColors.ink,
      displayColor: PivoColors.ink,
    ),
    appBarTheme: AppBarTheme(
      backgroundColor: PivoColors.bg,
      foregroundColor: PivoColors.accent900,
      elevation: 0,
      scrolledUnderElevation: 0,
      centerTitle: false,
      titleTextStyle: TextStyle(
        fontSize: 17,
        fontWeight: FontWeight.w700,
        color: PivoColors.accent900,
        letterSpacing: -0.3,
      ),
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: Colors.white,
      elevation: 0,
      height: 68,
      indicatorColor: PivoColors.accent.withValues(alpha: 0.12),
      labelTextStyle: WidgetStateProperty.resolveWith((states) {
        final selected = states.contains(WidgetState.selected);
        return TextStyle(
          fontSize: 11,
          fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
          color: selected ? PivoColors.accent : PivoColors.muted,
        );
      }),
      iconTheme: WidgetStateProperty.resolveWith((states) {
        final selected = states.contains(WidgetState.selected);
        return IconThemeData(size: 24, color: selected ? PivoColors.accent : PivoColors.muted);
      }),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size.fromHeight(48),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        textStyle: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: Colors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: Colors.black.withValues(alpha: 0.10)),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: Colors.black.withValues(alpha: 0.10)),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(14),
        borderSide: BorderSide(color: PivoColors.accent, width: 1.6),
      ),
      labelStyle: const TextStyle(color: PivoColors.muted, fontSize: 13),
    ),
    chipTheme: ChipThemeData(
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(22)),
      side: BorderSide(color: Colors.black.withValues(alpha: 0.10)),
      selectedColor: PivoColors.accent50,
      labelStyle: const TextStyle(fontWeight: FontWeight.w600, fontSize: 12),
      padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
    ),
    cardTheme: CardThemeData(
      color: Colors.white,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: Colors.black.withValues(alpha: 0.06)),
      ),
    ),
    datePickerTheme: DatePickerThemeData(
      backgroundColor: Colors.white,
      surfaceTintColor: Colors.transparent,
      headerBackgroundColor: PivoColors.accent,
      headerForegroundColor: Colors.white,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
      todayForegroundColor: WidgetStatePropertyAll(PivoColors.accent),
      todayBorder: BorderSide(color: PivoColors.accent),
      dayBackgroundColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected) ? PivoColors.accent : null,
      ),
      yearBackgroundColor: WidgetStateProperty.resolveWith(
        (states) => states.contains(WidgetState.selected) ? PivoColors.accent : null,
      ),
      confirmButtonStyle: TextButton.styleFrom(foregroundColor: PivoColors.accent),
      cancelButtonStyle: TextButton.styleFrom(foregroundColor: PivoColors.muted),
    ),
    popupMenuTheme: PopupMenuThemeData(
      color: Colors.white,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
    ),
    bottomSheetTheme: const BottomSheetThemeData(
      backgroundColor: Colors.white,
      surfaceTintColor: Colors.transparent,
      showDragHandle: true,
    ),
    dividerTheme: DividerThemeData(color: Colors.black.withValues(alpha: 0.06), thickness: 1, space: 1),
  );
}

ThemeData depositTheme(ThemeData base) => base.copyWith(
  colorScheme: base.colorScheme.copyWith(primary: PivoColors.deposit),
  filledButtonTheme: FilledButtonThemeData(
    style: FilledButton.styleFrom(
      backgroundColor: PivoColors.deposit,
      foregroundColor: Colors.white,
      minimumSize: const Size.fromHeight(48),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      textStyle: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
    ),
  ),
);

ThemeData withdrawTheme(ThemeData base) => base.copyWith(
  colorScheme: base.colorScheme.copyWith(primary: PivoColors.withdraw),
  filledButtonTheme: FilledButtonThemeData(
    style: FilledButton.styleFrom(
      backgroundColor: PivoColors.withdraw,
      foregroundColor: Colors.white,
      minimumSize: const Size.fromHeight(48),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      textStyle: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
    ),
  ),
);

@Deprecated('Use buildAppTheme')
ThemeData buildPivosaccTheme() => buildAppTheme();
