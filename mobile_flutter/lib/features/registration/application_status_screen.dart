import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../content/content_api.dart';
import '../content/content_screens.dart';
import '../dashboard/dashboard_api.dart';
import '../dashboard/member_dashboard.dart';
import '../documents/document_picker.dart';
import '../profile/profile_screens.dart';
import 'registration_api.dart';
import 'registration_models.dart';

/// Home for an applicant (submitted, not yet approved). Applicants have a session that only the
/// applicant routes accept (GET /v1/register/me, /v1/register/{id}/status, documents and
/// resubmit, GET /v1/profile) plus public content; member routes (payments, support, obligations)
/// answer 423 until approval, so they are not offered here. The joining fee is charged at approval
/// and paid from the member app. Switches to the member app once the status turns active.
class ApplicationStatusScreen extends StatelessWidget {
  const ApplicationStatusScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final api = state.api;
    return Listener(
      behavior: HitTestBehavior.translucent,
      onPointerDown: (_) => state.touch(),
      child: Scaffold(
        appBar: AppBar(
          title: Text(Brand.current.shortName),
          actions: [
            IconButton(tooltip: 'Lock', onPressed: () => state.lock(), icon: const Icon(Icons.lock_outline_rounded)),
          ],
        ),
        body: MaxWidth(
          child: AsyncBody<(ApplicationStatus, List<Announcement>)>(
            load: () async {
              final s = await api.registerMe();
              if (s.active && s.memberNo != null) {
                await state.becameActive(memberNo: s.memberNo);
              }
              List<Announcement> news = const [];
              try {
                news = await api.publicAnnouncements();
              } catch (_) {}
              return (s, news);
            },
            builder: (context, data, reload) {
              final (s, news) = data;
              final status = s.displayStatus;
              return ListView(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
                children: [
                  PageHeader('Hello ${state.firstName ?? ''}'.trim(), subtitle: 'Your membership application'),
                  const SizedBox(height: 12),
                  Panel(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Row(children: [
                        const Expanded(child: Text('Application status', style: TextStyle(fontWeight: FontWeight.w800))),
                        StatusPill(memberStatusLabel(status), key: const Key('app-status'), color: memberStatusColor(status)),
                      ]),
                      const SizedBox(height: 12),
                      _Timeline(status: s.status),
                      if (s.rejectionReason != null) ...[
                        const SizedBox(height: 8),
                        Text(s.rejectionReason!, style: const TextStyle(color: PivoColors.withdraw)),
                      ],
                      if (s.submittedAt != null) InfoRow('Submitted', fmtDateTime(s.submittedAt)),
                      InfoRow('Application', s.applicationId ?? state.applicationId ?? '—'),
                      if (s.memberNo != null) InfoRow('Member number', s.memberNo!),
                    ]),
                  ),
                  if (s.suspended)
                    const Padding(
                      padding: EdgeInsets.only(top: 10),
                      child: SoftBanner(
                        icon: Icons.pause_circle_filled_rounded,
                        label: 'Your membership is suspended. Contact the Scheme office.',
                        color: PivoColors.withdraw,
                        soft: PivoColors.withdrawSoft,
                      ),
                    ),
                  if (s.status == 'info_requested') _InfoRequested(status: s, onDone: reload),
                  if (s.status == 'submitted' || s.status == 'verified')
                    const Padding(
                      padding: EdgeInsets.only(top: 10),
                      child: Text(
                        'The Scheme office is reviewing your application. Once it is approved you can pay the '
                        'joining fee and buy your first shares in the app.',
                        style: TextStyle(color: PivoColors.muted, height: 1.4),
                      ),
                    ),
                  const SectionTitle('Meanwhile'),
                  NavTile(
                    icon: Icons.person_rounded,
                    title: 'My details',
                    subtitle: 'What you sent with your application',
                    onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ProfileDetailsScreen())),
                  ),
                  for (final a in news.take(3)) AnnouncementTile(a, public: true),
                  const SizedBox(height: 12),
                  TextButton.icon(onPressed: reload, icon: const Icon(Icons.refresh_rounded), label: const Text('Check for updates')),
                ],
              );
            },
          ),
        ),
      ),
    );
  }
}

/// Staff asked for more information: upload the requested documents, then resubmit.
class _InfoRequested extends StatefulWidget {
  const _InfoRequested({required this.status, required this.onDone});
  final ApplicationStatus status;
  final Future<void> Function() onDone;
  @override
  State<_InfoRequested> createState() => _InfoRequestedState();
}

class _InfoRequestedState extends State<_InfoRequested> {
  final Set<String> _sent = {};
  bool _busy = false;

  @override
  Widget build(BuildContext context) {
    final s = widget.status;
    final kinds = {...s.infoRequestDocuments, ...s.missingDocuments}.map(canonicalDocKind).toList();
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      const SectionTitle('More information needed'),
      if (s.infoRequestMessage != null)
        SoftBanner(icon: Icons.info_outline_rounded, label: s.infoRequestMessage!, color: PivoColors.ochre, soft: PivoColors.ochreSoft),
      for (final k in kinds)
        NavTile(
          key: Key('info-doc-$k'),
          icon: _sent.contains(k) ? Icons.check_circle_rounded : Icons.add_a_photo_rounded,
          color: _sent.contains(k) ? PivoColors.deposit : PivoColors.accent,
          title: documentKindLabels[k] ?? k,
          subtitle: _sent.contains(k) ? 'Uploaded' : 'Tap to add',
          onTap: _busy ? null : () => _upload(k),
        ),
      const SizedBox(height: 8),
      FilledButton(
        key: const Key('resubmit'),
        onPressed: _busy ? null : _resubmit,
        child: const Text('Send my application again'),
      ),
    ]);
  }

  Future<void> _upload(String kind) async {
    final state = context.read<AppState>();
    final f = await pickDocumentImage(context, name: kind);
    if (f == null || !mounted) return;
    setState(() => _busy = true);
    final ok = await guard(context, () async {
      await state.api.registerUploadDocument(widget.status.applicationId ?? state.applicationId!, null, kind, f);
      return true;
    });
    if (!mounted) return;
    setState(() {
      _busy = false;
      if (ok == true) _sent.add(kind);
    });
  }

  Future<void> _resubmit() async {
    final state = context.read<AppState>();
    setState(() => _busy = true);
    final ok = await guard(context, () async {
      final scheme = await SchemeCache.get(state.api);
      await state.api.registerResubmit(widget.status.applicationId ?? state.applicationId!, termsVersion: scheme.termsVersion);
      return true;
    }, success: 'Sent. We will let you know once it is reviewed.');
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok == true) await widget.onDone();
  }
}

class _Timeline extends StatelessWidget {
  const _Timeline({required this.status});
  final String status;
  @override
  Widget build(BuildContext context) {
    final rejected = status == 'rejected';
    final verified = status == 'verified' || status == 'active';
    final steps = [
      ('Application submitted', true),
      (rejected ? 'Not approved' : 'Details verified', verified || rejected),
      ('Membership active', status == 'active'),
    ];
    return Column(children: [
      for (final (label, done) in steps)
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 3),
          child: Row(children: [
            Icon(done ? (rejected && label == 'Not approved' ? Icons.cancel_rounded : Icons.check_circle_rounded) : Icons.radio_button_unchecked,
                size: 18, color: done ? (rejected && label == 'Not approved' ? PivoColors.withdraw : PivoColors.deposit) : PivoColors.muted),
            const SizedBox(width: 8),
            Text(label, style: TextStyle(fontWeight: done ? FontWeight.w700 : FontWeight.w500)),
          ]),
        ),
    ]);
  }
}
