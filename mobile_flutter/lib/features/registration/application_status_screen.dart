import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../models/models.dart' show fmtMoney;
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
              final reviewing = s.status == 'submitted' || s.status == 'verified';
              return RefreshIndicator(
                color: PivoColors.accent,
                onRefresh: reload,
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(16, 4, 16, 32),
                  children: [
                    _Hero(name: state.firstName, status: s.status, label: memberStatusLabel(status)),
                    const SizedBox(height: 14),
                    _Card(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Expanded(child: Text('Your progress', style: _cardTitle)),
                              StatusPill(
                                memberStatusLabel(status),
                                key: const Key('app-status'),
                                color: memberStatusColor(status),
                              ),
                            ],
                          ),
                          const SizedBox(height: 16),
                          _Stepper(status: s.status, submittedAt: s.submittedAt),
                          if (s.rejectionReason != null) ...[
                            const SizedBox(height: 12),
                            SoftBanner(
                              icon: Icons.info_outline_rounded,
                              label: s.rejectionReason!,
                              color: PivoColors.withdraw,
                              soft: PivoColors.withdrawSoft,
                            ),
                          ],
                        ],
                      ),
                    ),
                    const SizedBox(height: 10),
                    Align(
                      alignment: Alignment.centerRight,
                      child: TextButton.icon(
                        onPressed: reload,
                        style: TextButton.styleFrom(foregroundColor: PivoColors.accent),
                        icon: const Icon(Icons.refresh_rounded, size: 18),
                        label: const Text('Check for updates', style: TextStyle(fontWeight: FontWeight.w700)),
                      ),
                    ),
                    if (s.suspended)
                      const Padding(
                        padding: EdgeInsets.only(top: 12),
                        child: SoftBanner(
                          icon: Icons.pause_circle_filled_rounded,
                          label: 'Your membership is suspended. Contact the Scheme office.',
                          color: PivoColors.withdraw,
                          soft: PivoColors.withdrawSoft,
                        ),
                      ),
                    if (s.status == 'info_requested') _InfoRequested(status: s, onDone: reload),
                    if (reviewing) ...[const SizedBox(height: 12), const _NextSteps()],
                    const SizedBox(height: 12),
                    _Card(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text('Application details', style: _cardTitle),
                          const SizedBox(height: 6),
                          if (s.submittedAt != null) InfoRow('Submitted', fmtDateTime(s.submittedAt)),
                          _Reference(s.applicationId ?? state.applicationId ?? '—'),
                          if (s.memberNo != null) InfoRow('Member number', s.memberNo!),
                        ],
                      ),
                    ),
                    const SectionTitle('Meanwhile'),
                    NavTile(
                      icon: Icons.badge_rounded,
                      title: 'My details',
                      subtitle: 'What you sent with your application',
                      onTap: () =>
                          Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ProfileDetailsScreen())),
                    ),
                    if (news.isNotEmpty) ...[
                      const SectionTitle('From the Scheme'),
                      for (final a in news.take(3)) AnnouncementTile(a, public: true),
                    ],
                  ],
                ),
              );
            },
          ),
        ),
      ),
    );
  }
}

TextStyle get _cardTitle => TextStyle(fontWeight: FontWeight.w700, fontSize: 15, color: PivoColors.ink);

/// White rounded card used on this screen.
class _Card extends StatelessWidget {
  const _Card({required this.child});
  final Widget child;
  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.all(18),
    decoration: BoxDecoration(
      color: Colors.white,
      borderRadius: BorderRadius.circular(20),
      border: Border.all(color: PivoColors.ink.withValues(alpha: 0.06)),
      boxShadow: [BoxShadow(color: PivoColors.ink.withValues(alpha: 0.04), blurRadius: 18, offset: const Offset(0, 6))],
    ),
    child: child,
  );
}

/// Greeting card in the brand's dark green with the emblem as a watermark.
class _Hero extends StatelessWidget {
  const _Hero({required this.name, required this.status, required this.label});
  final String? name;
  final String status;
  final String label;

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final accent = b.colors.secondary ?? b.colors.onDarkLink;
    final display = b.fonts.display;
    final first = (name ?? '').trim();
    final (headline, body) = switch (status) {
      'active' => ('Welcome aboard', 'Your membership is active.'),
      'rejected' => ('Not approved', 'Your application was not approved. See the reason below.'),
      'info_requested' => ('One more step', 'The Scheme office needs a little more information.'),
      _ => ('Under review', 'Thank you for applying. We will let you know as soon as it is approved.'),
    };
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(24),
        gradient: LinearGradient(
          colors: [PivoColors.accent, PivoColors.darkSurface],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
      ),
      child: Stack(
        children: [
          Positioned(right: -28, bottom: -36, child: Opacity(opacity: 0.13, child: BrandLogo(size: 170))),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 18, 20, 22),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const BrandLogo(size: 26),
                    const SizedBox(width: 8),
                    Flexible(
                      child: Text(
                        b.wordmark,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: accent,
                          fontSize: 10.5,
                          fontWeight: FontWeight.w700,
                          letterSpacing: 1.8,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 18),
                Text(
                  first.isEmpty ? 'Hello' : 'Hello $first',
                  style: TextStyle(
                    color: Colors.white.withValues(alpha: 0.8),
                    fontSize: 14,
                    fontWeight: FontWeight.w500,
                  ),
                ),
                const SizedBox(height: 2),
                Text(
                  headline,
                  style: display == null
                      ? const TextStyle(color: Colors.white, fontSize: 28, fontWeight: FontWeight.w800)
                      : TextStyle(color: Colors.white, fontSize: 38, fontFamily: display, height: 1.05),
                ),
                const SizedBox(height: 8),
                Text(body, style: TextStyle(color: Colors.white.withValues(alpha: 0.82), height: 1.4, fontSize: 13.5)),
                const SizedBox(height: 14),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                  decoration: BoxDecoration(
                    color: Colors.white.withValues(alpha: 0.12),
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Container(
                        width: 8,
                        height: 8,
                        decoration: BoxDecoration(color: accent, shape: BoxShape.circle),
                      ),
                      const SizedBox(width: 8),
                      Flexible(
                        child: Text(
                          'Application · $label',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w600, fontSize: 12.5),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// Vertical tracker: done steps in brand green, the current one ringed in the highlight colour.
class _Stepper extends StatelessWidget {
  const _Stepper({required this.status, required this.submittedAt});
  final String status;
  final DateTime? submittedAt;

  @override
  Widget build(BuildContext context) {
    final rejected = status == 'rejected';
    final verified = status == 'verified' || status == 'active';
    final active = status == 'active';
    final steps = <(String, String, bool, bool)>[
      (
        'Application submitted',
        submittedAt == null ? 'Received by the Scheme office' : fmtDateTime(submittedAt),
        true,
        false,
      ),
      (
        rejected ? 'Not approved' : 'Details verified',
        rejected
            ? 'See the reason below'
            : (verified ? 'Your ID and details are confirmed' : 'The office checks your ID and details'),
        verified || rejected,
        !verified && !rejected,
      ),
      (
        'Membership active',
        active ? 'You can pay fees and buy shares' : 'Pay the joining fee and buy your first share',
        active,
        verified && !active,
      ),
    ];
    return Column(
      children: [
        for (var i = 0; i < steps.length; i++)
          IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SizedBox(
                  width: 28,
                  child: Column(
                    children: [
                      _Dot(done: steps[i].$3, current: steps[i].$4, failed: rejected && i == 1),
                      if (i < steps.length - 1)
                        Expanded(
                          child: Container(
                            width: 2,
                            margin: const EdgeInsets.symmetric(vertical: 3),
                            color: steps[i].$3 ? PivoColors.accent : PivoColors.ink.withValues(alpha: 0.12),
                          ),
                        ),
                    ],
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Padding(
                    padding: EdgeInsets.only(bottom: i < steps.length - 1 ? 16 : 0),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          steps[i].$1,
                          style: TextStyle(
                            fontWeight: steps[i].$3 || steps[i].$4 ? FontWeight.w700 : FontWeight.w500,
                            color: steps[i].$3 || steps[i].$4 ? PivoColors.ink : PivoColors.muted,
                            fontSize: 14.5,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(steps[i].$2, style: const TextStyle(color: PivoColors.muted, fontSize: 12.5, height: 1.3)),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
      ],
    );
  }
}

class _Dot extends StatelessWidget {
  const _Dot({required this.done, required this.current, required this.failed});
  final bool done;
  final bool current;
  final bool failed;
  @override
  Widget build(BuildContext context) {
    if (failed) return const Icon(Icons.cancel_rounded, size: 26, color: PivoColors.withdraw);
    if (done) {
      return Container(
        width: 26,
        height: 26,
        decoration: BoxDecoration(color: PivoColors.accent, shape: BoxShape.circle),
        child: const Icon(Icons.check_rounded, size: 16, color: Colors.white),
      );
    }
    if (current) {
      return Container(
        width: 26,
        height: 26,
        decoration: BoxDecoration(
          color: PivoColors.highlight.withValues(alpha: 0.15),
          shape: BoxShape.circle,
          border: Border.all(color: PivoColors.highlight, width: 2),
        ),
        child: Center(
          child: Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(color: PivoColors.highlight, shape: BoxShape.circle),
          ),
        ),
      );
    }
    return Container(
      width: 26,
      height: 26,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        border: Border.all(color: PivoColors.ink.withValues(alpha: 0.18), width: 2),
      ),
    );
  }
}

/// What the applicant pays and does once approved, from the Scheme's own settings.
class _NextSteps extends StatelessWidget {
  const _NextSteps();
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FutureBuilder<SchemePublic>(
      future: SchemeCache.get(api),
      builder: (context, snap) {
        final sc = snap.data;
        String money(int v) => fmtMoney(v, sc?.currency ?? 'UGX');
        final items = <(IconData, String, String)>[
          (Icons.fact_check_rounded, 'The office reviews your application', 'Usually within a few working days'),
          (
            Icons.verified_rounded,
            'Pay your joining fee',
            sc == null ? 'One-time fee' : '${money(sc.joiningFee)} once, plus ${money(sc.annualSubscription)} a year',
          ),
          (
            Icons.pie_chart_rounded,
            'Buy your first share',
            sc == null
                ? 'At least one share'
                : '${money(sc.shareUnitPrice)} per share, at least ${sc.minSharesForMembership}',
          ),
          (
            Icons.savings_rounded,
            'Start saving every month',
            sc == null ? 'A monthly minimum applies' : 'At least ${money(sc.monthlySavingsMinimum)} a month',
          ),
        ];
        return Container(
          padding: const EdgeInsets.all(18),
          decoration: BoxDecoration(
            color: PivoColors.accent50,
            borderRadius: BorderRadius.circular(20),
            border: Border.all(color: PivoColors.accent.withValues(alpha: 0.14)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('What happens next', style: _cardTitle),
              const SizedBox(height: 12),
              for (var i = 0; i < items.length; i++)
                Padding(
                  padding: EdgeInsets.only(bottom: i < items.length - 1 ? 12 : 0),
                  child: Row(
                    children: [
                      Container(
                        width: 38,
                        height: 38,
                        decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(12)),
                        child: Icon(items[i].$1, size: 20, color: i == 0 ? PivoColors.highlight : PivoColors.accent),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              items[i].$2,
                              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5, color: PivoColors.ink),
                            ),
                            const SizedBox(height: 1),
                            Text(items[i].$3, style: const TextStyle(color: PivoColors.muted, fontSize: 12.5)),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
            ],
          ),
        );
      },
    );
  }
}

/// Application reference: one line, monospaced, with a copy button.
class _Reference extends StatelessWidget {
  const _Reference(this.value);
  final String value;
  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        children: [
          const Expanded(
            child: Text('Reference', style: TextStyle(color: PivoColors.muted)),
          ),
          Flexible(
            flex: 2,
            child: Text(
              value,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              textAlign: TextAlign.right,
              style: TextStyle(
                fontWeight: FontWeight.w700,
                fontFamily: 'monospace',
                fontSize: 12.5,
                color: PivoColors.ink,
              ),
            ),
          ),
          IconButton(
            tooltip: 'Copy reference',
            visualDensity: VisualDensity.compact,
            icon: Icon(Icons.copy_rounded, size: 18, color: PivoColors.accent),
            onPressed: () {
              Clipboard.setData(ClipboardData(text: value));
              showToast(context, 'Reference copied');
            },
          ),
        ],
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
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SectionTitle('More information needed'),
        if (s.infoRequestMessage != null)
          SoftBanner(
            icon: Icons.info_outline_rounded,
            label: s.infoRequestMessage!,
            color: PivoColors.ochre,
            soft: PivoColors.ochreSoft,
          ),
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
      ],
    );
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
      await state.api.registerResubmit(
        widget.status.applicationId ?? state.applicationId!,
        termsVersion: scheme.termsVersion,
      );
      return true;
    }, success: 'Sent. We will let you know once it is reviewed.');
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok == true) await widget.onDone();
  }
}
