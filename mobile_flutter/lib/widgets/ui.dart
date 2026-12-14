import 'package:flutter/material.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:provider/provider.dart';

import '../api/gateway_api.dart';
import '../brand/brand.dart';
import '../state/app_state.dart';
import '../theme.dart';
import 'common.dart';

/// Brand logo (Zera: the shield emblem from zeracovenantscheme.org).
class BrandLogo extends StatelessWidget {
  const BrandLogo({super.key, this.size = 56});
  final double size;
  @override
  Widget build(BuildContext context) =>
      SvgPicture.asset(Brand.current.logoAsset, width: size, height: size, semanticsLabel: Brand.current.name);
}

/// Headline on the dark sign-in screens: the brand's display serif (a little larger, regular weight)
/// when it has one, otherwise bold body text.
TextStyle darkHeadline(double size) {
  final display = Brand.current.fonts.display;
  return display == null
      ? TextStyle(color: Colors.white, fontSize: size, fontWeight: FontWeight.w700)
      : TextStyle(color: Colors.white, fontSize: size * 1.3, fontFamily: display, height: 1.1);
}

/// Logo, wordmark and tagline for the dark welcome and sign-in screens. Brands with a display
/// font get the website look: a small letter-spaced wordmark and a large serif tagline.
class BrandHero extends StatelessWidget {
  const BrandHero({super.key, this.logoSize = 84, this.showTagline = true});
  final double logoSize;
  final bool showTagline;

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final accent = b.colors.secondary ?? b.colors.onDarkLink;
    final display = b.fonts.display;
    final children = <Widget>[
      Center(child: BrandLogo(size: logoSize)),
      const SizedBox(height: 14),
      Text(
        b.wordmark,
        textAlign: TextAlign.center,
        style: TextStyle(color: accent, fontWeight: FontWeight.w700, letterSpacing: 2.2, fontSize: 12.5),
      ),
    ];
    if (showTagline) {
      children.add(const SizedBox(height: 10));
      if (display == null) {
        children.add(
          Text(
            b.tagline,
            textAlign: TextAlign.center,
            style: TextStyle(color: Colors.white.withValues(alpha: 0.8), height: 1.4),
          ),
        );
      } else {
        final base = TextStyle(fontFamily: display, color: Colors.white, fontSize: 40, height: 1.05);
        final em = b.taglineEmphasis;
        final at = em == null ? -1 : b.tagline.indexOf(em);
        children.add(
          Text.rich(
            at < 0
                ? TextSpan(text: b.tagline, style: base)
                : TextSpan(
                    style: base,
                    children: [
                      TextSpan(text: b.tagline.substring(0, at)),
                      TextSpan(
                        text: em,
                        style: TextStyle(
                          color: accent,
                          fontStyle: b.fonts.displayItalic ? FontStyle.italic : FontStyle.normal,
                        ),
                      ),
                      TextSpan(text: b.tagline.substring(at + em!.length)),
                    ],
                  ),
            textAlign: TextAlign.center,
          ),
        );
      }
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, mainAxisSize: MainAxisSize.min, children: children);
  }
}

/// A pushed feature screen: app bar + body constrained to a readable width on web/tablets.
class FeatureScaffold extends StatelessWidget {
  const FeatureScaffold({super.key, required this.title, required this.body, this.actions, this.fab});
  final String title;
  final Widget body;
  final List<Widget>? actions;
  final Widget? fab;

  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    return Listener(
      behavior: HitTestBehavior.translucent,
      onPointerDown: (_) => state.touch(),
      child: Scaffold(
        appBar: AppBar(title: Text(title), actions: actions),
        floatingActionButton: fab,
        body: SafeArea(top: false, child: MaxWidth(child: body)),
      ),
    );
  }
}

/// Centres content at [width] on wide screens (web portal), full width on phones.
class MaxWidth extends StatelessWidget {
  const MaxWidth({super.key, required this.child, this.width = 720});
  final Widget child;
  final double width;
  @override
  Widget build(BuildContext context) => Align(
    alignment: Alignment.topCenter,
    child: ConstrainedBox(
      constraints: BoxConstraints(maxWidth: width),
      child: child,
    ),
  );
}

class ErrorPane extends StatelessWidget {
  const ErrorPane({super.key, required this.message, this.onRetry, this.icon = Icons.cloud_off_rounded});
  final String message;
  final VoidCallback? onRetry;
  final IconData icon;
  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, size: 40, color: PivoColors.muted),
            const SizedBox(height: 12),
            Text(
              message,
              textAlign: TextAlign.center,
              style: const TextStyle(color: PivoColors.muted, height: 1.4),
            ),
            if (onRetry != null) ...[
              const SizedBox(height: 12),
              OutlinedButton(onPressed: onRetry, child: const Text('Try again')),
            ],
          ],
        ),
      ),
    );
  }
}

class EmptyPane extends StatelessWidget {
  const EmptyPane(this.message, {super.key, this.icon = Icons.inbox_outlined});
  final String message;
  final IconData icon;
  @override
  Widget build(BuildContext context) => ErrorPane(message: message, icon: icon);
}

/// Loads [load] and renders [builder]; loading, error (with retry) and pull-to-refresh built in.
/// A gateway that does not offer the endpoint yet shows a calm "not available yet" message.
class AsyncBody<T> extends StatefulWidget {
  const AsyncBody({super.key, required this.load, required this.builder, this.loadingLabel = 'Loading…'});
  final Future<T> Function() load;
  final Widget Function(BuildContext context, T data, Future<void> Function() reload) builder;
  final String loadingLabel;

  @override
  State<AsyncBody<T>> createState() => AsyncBodyState<T>();
}

class AsyncBodyState<T> extends State<AsyncBody<T>> {
  T? _data;
  Object? _error;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    reload();
  }

  Future<void> reload() async {
    setState(() {
      _loading = _data == null;
      _error = null;
    });
    try {
      final d = await widget.load();
      if (mounted) setState(() => _data = d);
    } catch (e) {
      if (!mounted) return;
      if (context.read<AppState>().handleSessionError(e)) return;
      setState(() => _error = e);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading && _data == null) return LoadingPane(label: widget.loadingLabel);
    if (_error != null && _data == null) {
      final e = _error;
      final msg = e is ApiException && e.notAvailable && e.status == 404
          ? 'This is not available yet. Please check again later.'
          : e.toString();
      return ErrorPane(message: msg, onRetry: reload);
    }
    return RefreshIndicator(onRefresh: reload, child: widget.builder(context, _data as T, reload));
  }
}

class StatusPill extends StatelessWidget {
  const StatusPill(this.label, {super.key, required this.color, this.icon});
  final String label;
  final Color color;
  final IconData? icon;
  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: BoxDecoration(color: color.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(20)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (icon != null) ...[Icon(icon, size: 13, color: color), const SizedBox(width: 4)],
          Text(
            label,
            style: TextStyle(color: color, fontWeight: FontWeight.w700, fontSize: 11.5),
          ),
        ],
      ),
    );
  }
}

class InfoRow extends StatelessWidget {
  const InfoRow(this.label, this.value, {super.key, this.bold = false});
  final String label;
  final String value;
  final bool bold;
  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            flex: 4,
            child: Text(label, style: const TextStyle(color: PivoColors.muted, fontSize: 13)),
          ),
          const SizedBox(width: 12),
          Expanded(
            flex: 6,
            child: Text(
              value,
              textAlign: TextAlign.right,
              style: TextStyle(fontWeight: bold ? FontWeight.w800 : FontWeight.w600, fontSize: 13.5),
            ),
          ),
        ],
      ),
    );
  }
}

/// White rounded card with padding.
class Panel extends StatelessWidget {
  const Panel({super.key, required this.child, this.padding = const EdgeInsets.all(16), this.onTap, this.color});
  final Widget child;
  final EdgeInsets padding;
  final VoidCallback? onTap;
  final Color? color;
  @override
  Widget build(BuildContext context) {
    return Card(
      color: color,
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onTap,
        child: Padding(padding: padding, child: child),
      ),
    );
  }
}

/// Tile used in feature lists (More, dashboard shortcuts).
class NavTile extends StatelessWidget {
  const NavTile({
    super.key,
    required this.icon,
    required this.title,
    this.subtitle,
    this.onTap,
    this.trailing,
    this.color,
  });
  final IconData icon;
  final String title;
  final String? subtitle;
  final VoidCallback? onTap;
  final Widget? trailing;
  final Color? color;
  @override
  Widget build(BuildContext context) {
    final c = color ?? PivoColors.accent;
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        onTap: onTap,
        leading: Container(
          width: 40,
          height: 40,
          decoration: BoxDecoration(color: c.withValues(alpha: 0.10), borderRadius: BorderRadius.circular(12)),
          child: Icon(icon, color: c, size: 21),
        ),
        title: Text(title, style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14.5)),
        subtitle: subtitle == null
            ? null
            : Text(subtitle!, style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
        trailing: trailing ?? const Icon(Icons.chevron_right_rounded, color: PivoColors.muted),
      ),
    );
  }
}

/// Run an action that calls the gateway; shows errors as a toast, locks on an ended session.
Future<T?> guard<T>(BuildContext context, Future<T> Function() action, {String? success}) async {
  final state = context.read<AppState>();
  try {
    final r = await action();
    if (success != null && context.mounted) showToast(context, success);
    return r;
  } catch (e) {
    if (state.handleSessionError(e)) return null;
    if (context.mounted) showToast(context, e.toString(), error: true);
    return null;
  }
}
