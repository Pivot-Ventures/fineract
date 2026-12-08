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
      body: AsyncBody<Map<String, bool>>(
        load: api.notificationPreferences,
        builder: (context, prefs, _) => _Prefs(initial: prefs),
      ),
    );
  }
}

class _Prefs extends StatefulWidget {
  const _Prefs({required this.initial});
  final Map<String, bool> initial;
  @override
  State<_Prefs> createState() => _PrefsState();
}

class _PrefsState extends State<_Prefs> {
  late final Map<String, bool> _p = Map.of(widget.initial);

  @override
  Widget build(BuildContext context) {
    final keys = [
      ...preferenceLabels.keys.where(_p.containsKey),
      ..._p.keys.where((k) => !preferenceLabels.containsKey(k)),
    ];
    return ListView(padding: const EdgeInsets.all(16), children: [
      if (!PushService.supported)
        const Padding(
          padding: EdgeInsets.only(bottom: 8),
          child: Text('Push notifications are not available in this version; you still get SMS/email.',
              style: TextStyle(fontSize: 12, color: PivoColors.muted)),
        ),
      Card(
        child: Column(children: [
          for (final k in keys)
            SwitchListTile(
              value: _p[k]!,
              title: Text(preferenceLabels[k]?.$1 ?? k, style: const TextStyle(fontWeight: FontWeight.w700)),
              subtitle: preferenceLabels[k] == null ? null : Text(preferenceLabels[k]!.$2),
              onChanged: (v) async {
                setState(() => _p[k] = v);
                final api = context.read<AppState>().api;
                final ok = await guard(context, () async {
                  await api.saveNotificationPreferences(_p);
                  return true;
                });
                if (ok != true && mounted) setState(() => _p[k] = !v);
              },
            ),
        ]),
      ),
    ]);
  }
}
