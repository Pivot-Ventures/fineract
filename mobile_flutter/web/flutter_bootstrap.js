{{flutter_js}}
{{flutter_build_config}}

// Fallback fonts (glyphs missing from the bundled font) would otherwise come from a Google CDN.
// Point them at this origin instead: CSP-friendly, and nothing leaves the site.
_flutter.loader.load({
  config: {
    fontFallbackBaseUrl: "assets/fallback-fonts/",
  },
});
