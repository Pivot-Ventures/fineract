import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/ui.dart';
import 'notifications_api.dart';
import 'push_service.dart';

class NotificationPreferencesScreen extends StatelessWidget {
  const NotificationPreferencesScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Notifications',
      body: AsyncBody<NotificationPrefs>(
        load: api.notificationPreferences,
        builder: (context, prefs, _) => _Prefs(initial: prefs),
      ),
    );
  }
}

class _Prefs extends StatefulWidget {
  const _Prefs({required this.initial});
  final NotificationPrefs initial;
  @override
  State<_Prefs> createState() => _PrefsState();
}

class _PrefsState extends State<_Prefs> {
  late NotificationPrefs _p = widget.initial;
  final Map<String, bool> _pending = {};

  bool _value(String cat, String ch) => _pending['$cat.$ch'] ?? _p.isOn(cat, ch);

  Future<void> _set(String cat, String ch, bool v) async {
    setState(() => _pending['$cat.$ch'] = v);
    final api = context.read<AppState>().api;
    final res = await guard(context, () => api.setNotificationPreference(cat, ch, v));
    if (!mounted) return;
    setState(() {
      _pending.remove('$cat.$ch');
      if (res != null) _p = res;
    });
  }

  @override
  Widget build(BuildContext context) {
    final channels = _p.allChannels.where((c) => c != 'push' || PushService.supported).toList();
    return ListView(padding: const EdgeInsets.all(16), children: [
      if (!PushService.supported)
        const Padding(
          padding: EdgeInsets.only(bottom: 8),
          child: Text('Push notifications are not available in this version; you still get SMS, WhatsApp or email.',
              style: TextStyle(fontSize: 12, color: PivoColors.muted)),
        ),
      for (final cat in _p.allCategories)
        Card(
          margin: const EdgeInsets.only(bottom: 10),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(categoryLabels[cat]?.$1 ?? cat, style: const TextStyle(fontWeight: FontWeight.w800)),
              if (categoryLabels[cat] != null)
                Text(categoryLabels[cat]!.$2, style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
              const SizedBox(height: 6),
              Wrap(spacing: 8, runSpacing: 4, children: [
                for (final ch in channels)
                  FilterChip(
                    key: Key('pref-$cat-$ch'),
                    label: Text(channelLabels[ch] ?? ch),
                    selected: _value(cat, ch),
                    onSelected: _p.isLocked(cat, ch) || _pending.containsKey('$cat.$ch') ? null : (v) => _set(cat, ch, v),
                  ),
              ]),
              if (_p.locked.any((l) => l.startsWith('$cat.')))
                const Text('Security SMS alerts are always on.', style: TextStyle(fontSize: 11, color: PivoColors.muted)),
            ]),
          ),
        ),
    ]);
  }
}
