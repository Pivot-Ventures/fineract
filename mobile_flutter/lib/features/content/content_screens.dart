import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../dashboard/dashboard_api.dart';
import '../documents/download.dart';
import 'content_api.dart';

Future<void> openExternal(BuildContext context, String url) async {
  final uri = Uri.tryParse(url);
  if (uri == null || !await launchUrl(uri, mode: LaunchMode.platformDefault, webOnlyWindowName: '_blank')) {
    if (context.mounted) showToast(context, 'Could not open the link.', error: true);
  }
}

class AnnouncementTile extends StatelessWidget {
  const AnnouncementTile(this.a, {super.key, this.public = false});
  final Announcement a;

  /// From GET /v1/public/announcements (no session): no read receipts or attachments.
  final bool public;
  @override
  Widget build(BuildContext context) {
    final unread = !public && !a.read;
    final (IconData icon, Color tint, String? tag) = a.isOpportunity
        ? (Icons.trending_up_rounded, PivoColors.highlight, 'Opportunity')
        : a.isAgmNotice
        ? (Icons.groups_rounded, PivoColors.accent, 'AGM')
        : (a.pinned ? Icons.push_pin_rounded : Icons.campaign_rounded, PivoColors.accent, null);
    final date = fmtDate(a.publishedAt);
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Material(
        color: Colors.white,
        borderRadius: BorderRadius.circular(18),
        child: InkWell(
          borderRadius: BorderRadius.circular(18),
          onTap: () => _show(context),
          child: Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(18),
              border: Border.all(color: PivoColors.ink.withValues(alpha: 0.06)),
            ),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  width: 42,
                  height: 42,
                  decoration: BoxDecoration(
                    color: tint.withValues(alpha: 0.12),
                    borderRadius: BorderRadius.circular(13),
                  ),
                  child: Icon(icon, color: tint, size: 21),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          if (tag != null) ...[
                            Text(
                              tag.toUpperCase(),
                              style: TextStyle(
                                color: tint,
                                fontSize: 10.5,
                                fontWeight: FontWeight.w700,
                                letterSpacing: 0.8,
                              ),
                            ),
                            if (date != '—') Text('  ·  ', style: TextStyle(color: PivoColors.muted, fontSize: 10.5)),
                          ],
                          if (date != '—')
                            Flexible(
                              child: Text(
                                date,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(color: PivoColors.muted, fontSize: 11.5),
                              ),
                            ),
                          const Spacer(),
                          if (unread)
                            Container(
                              width: 8,
                              height: 8,
                              decoration: BoxDecoration(color: PivoColors.highlight, shape: BoxShape.circle),
                            ),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Text(
                        a.title,
                        style: TextStyle(
                          fontWeight: unread ? FontWeight.w700 : FontWeight.w600,
                          fontSize: 15,
                          height: 1.25,
                          color: PivoColors.ink,
                        ),
                      ),
                      const SizedBox(height: 4),
                      Text(
                        a.summary.isEmpty ? a.body : a.summary,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(color: PivoColors.muted, fontSize: 13, height: 1.35),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  void _show(BuildContext context) {
    final api = context.read<AppState>().api;
    if (!public && !a.read) api.markRead(a.id).catchError((_) {});
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(a.title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
              const SizedBox(height: 4),
              Text(fmtDate(a.publishedAt), style: const TextStyle(color: PivoColors.muted, fontSize: 12)),
              const SizedBox(height: 12),
              Flexible(child: SingleChildScrollView(child: PostBody(a))),
              if (!public && a.hasAttachment)
                TextButton.icon(
                  onPressed: () => downloadAndSave(
                    ctx,
                    () => api.contentAttachment(a.id),
                    a.attachmentName ?? 'attachment-${a.id}.pdf',
                  ),
                  icon: const Icon(Icons.picture_as_pdf_rounded),
                  label: Text(a.attachmentName ?? 'Attachment (PDF)'),
                ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Renders a post's blocks (headings, paragraphs, list items, quotes) with tappable links.
class PostBody extends StatelessWidget {
  const PostBody(this.a, {super.key});
  final Announcement a;
  @override
  Widget build(BuildContext context) {
    if (a.blocks.isEmpty) return Text(a.summary, style: const TextStyle(height: 1.45));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final b in a.blocks)
          Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: Text.rich(
              TextSpan(
                children: [
                  if (b.type == 'li') const TextSpan(text: '•  '),
                  for (final s in b.spans)
                    TextSpan(
                      text: s.text,
                      style: TextStyle(
                        fontWeight: s.bold || b.type == 'h' ? FontWeight.w800 : null,
                        fontStyle: s.italic || b.type == 'quote' ? FontStyle.italic : null,
                        color: s.href != null ? PivoColors.accent : null,
                        decoration: s.href != null ? TextDecoration.underline : null,
                      ),
                      recognizer: s.href == null
                          ? null
                          : (TapGestureRecognizer()..onTap = () => openExternal(context, s.href!)),
                    ),
                ],
              ),
              style: TextStyle(height: 1.45, fontSize: b.type == 'h' ? (b.level <= 1 ? 19 : 16) : 14.5),
            ),
          ),
      ],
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
                child: SoftBanner(
                  icon: Icons.alarm_rounded,
                  label: r.message,
                  color: PivoColors.ochre,
                  soft: PivoColors.ochreSoft,
                ),
              ),
            Wrap(
              spacing: 8,
              children: [
                ChoiceChip(
                  label: const Text('All'),
                  selected: !_onlyOpportunities,
                  onSelected: (_) => setState(() => _onlyOpportunities = false),
                ),
                ChoiceChip(
                  label: const Text('Opportunities'),
                  selected: _onlyOpportunities,
                  onSelected: (_) => setState(() => _onlyOpportunities = true),
                ),
              ],
            ),
            const SizedBox(height: 8),
            if (shown.isEmpty)
              const Padding(
                padding: EdgeInsets.all(24),
                child: Text('Nothing new.', textAlign: TextAlign.center),
              ),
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
                subtitle:
                    '${l.summary.isEmpty ? 'Guide' : l.summary}${l.minutes > 0 ? ' · ${l.minutes} min read' : ''}',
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
    title: 'Learn',
    body: ListView(
      padding: const EdgeInsets.all(20),
      children: [
        Text(l.title, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
        const SizedBox(height: 12),
        PostBody(l),
      ],
    ),
  );
}
