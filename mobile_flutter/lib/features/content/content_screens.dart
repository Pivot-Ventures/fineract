import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';
import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../dashboard/dashboard_api.dart';
import 'content_api.dart';

Future<void> openExternal(BuildContext context, String url) async {
  final uri = Uri.tryParse(url);
  if (uri == null || !await launchUrl(uri, mode: LaunchMode.platformDefault, webOnlyWindowName: '_blank')) {
    if (context.mounted) showToast(context, 'Could not open the link.', error: true);
  }
}

class AnnouncementTile extends StatelessWidget {
  const AnnouncementTile(this.a, {super.key});
  final Announcement a;
  @override
  Widget build(BuildContext context) {
    return Card(
      margin: const EdgeInsets.only(bottom: 8),
      child: ListTile(
        onTap: () => _show(context),
        leading: Icon(a.isOpportunity ? Icons.trending_up_rounded : (a.pinned ? Icons.push_pin_rounded : Icons.campaign_rounded),
            color: a.isOpportunity ? PivoColors.deposit : PivoColors.accent),
        title: Text(a.title, style: const TextStyle(fontWeight: FontWeight.w700)),
        subtitle: Text(a.body, maxLines: 2, overflow: TextOverflow.ellipsis),
        trailing: a.isOpportunity ? const StatusPill('Opportunity', color: PivoColors.deposit) : null,
      ),
    );
  }

  void _show(BuildContext context) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(a.title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
            const SizedBox(height: 4),
            Text(fmtDate(a.publishedAt), style: const TextStyle(color: PivoColors.muted, fontSize: 12)),
            const SizedBox(height: 12),
            Flexible(child: SingleChildScrollView(child: Text(a.body, style: const TextStyle(height: 1.45)))),
            if (a.url != null) TextButton(onPressed: () => openExternal(context, a.url!), child: const Text('Read more')),
          ]),
        ),
      ),
    );
  }
}

/// Announcements and notifications: scheme news, new opportunities, and contribution /
/// subscription reminders from the obligations module.
class AnnouncementsScreen extends StatefulWidget {
  const AnnouncementsScreen({super.key, this.embedded = false});

  /// Shown as a shell tab (no own Scaffold).
  final bool embedded;
  @override
  State<AnnouncementsScreen> createState() => _AnnouncementsScreenState();
}

class _AnnouncementsScreenState extends State<AnnouncementsScreen> {
  bool _onlyOpportunities = false;

  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    final body = AsyncBody<(List<Announcement>, List<Reminder>)>(
      load: () async {
        List<Reminder> reminders = const [];
        try {
          reminders = (await api.obligations()).reminders;
        } catch (_) {}
        return (await api.announcements(), reminders);
      },
      builder: (context, data, _) {
        final (items, reminders) = data;
        final shown = items.where((a) => !_onlyOpportunities || a.isOpportunity).toList()
          ..sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0));
        return ListView(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 140),
          children: [
            if (widget.embedded) const PageHeader('Inbox', subtitle: 'Announcements, opportunities and reminders.'),
            for (final r in reminders)
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: SoftBanner(icon: Icons.alarm_rounded, label: r.message, color: PivoColors.ochre, soft: PivoColors.ochreSoft),
              ),
            Wrap(spacing: 8, children: [
              ChoiceChip(label: const Text('All'), selected: !_onlyOpportunities, onSelected: (_) => setState(() => _onlyOpportunities = false)),
              ChoiceChip(label: const Text('Opportunities'), selected: _onlyOpportunities, onSelected: (_) => setState(() => _onlyOpportunities = true)),
            ]),
            const SizedBox(height: 8),
            if (shown.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('Nothing new.', textAlign: TextAlign.center)),
            for (final a in shown) AnnouncementTile(a),
          ],
        );
      },
    );
    return widget.embedded ? body : FeatureScaffold(title: 'Announcements', body: body);
  }
}

class EducationScreen extends StatelessWidget {
  const EducationScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Learn',
      body: AsyncBody<List<Lesson>>(
        load: api.education,
        builder: (context, items, _) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            const PageHeader('Financial education', subtitle: 'Short guides on saving, shares and planning.'),
            if (items.isEmpty) const Text('No guides yet.'),
            for (final l in items)
              NavTile(
                icon: Icons.menu_book_rounded,
                title: l.title,
                subtitle: '${l.category}${l.minutes > 0 ? ' · ${l.minutes} min read' : ''}',
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => _LessonScreen(l))),
              ),
          ],
        ),
      ),
    );
  }
}

class _LessonScreen extends StatelessWidget {
  const _LessonScreen(this.l);
  final Lesson l;
  @override
  Widget build(BuildContext context) => FeatureScaffold(
        title: l.category,
        body: ListView(padding: const EdgeInsets.all(20), children: [
          Text(l.title, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
          const SizedBox(height: 12),
          Text(l.body.isEmpty ? l.summary : l.body, style: const TextStyle(height: 1.5, fontSize: 15)),
          if (l.url != null) TextButton(onPressed: () => openExternal(context, l.url!), child: const Text('Open full guide')),
        ]),
      );
}
