import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../content/content_screens.dart';
import '../dashboard/dashboard_api.dart';
import '../dashboard/member_dashboard.dart';
import '../payments/payments_api.dart';
import '../payments/payments_hub_screen.dart';
import '../support/support_screens.dart';
import 'registration_api.dart';
import 'registration_models.dart';

/// Home for an applicant (submitted, not yet active): application status, joining fee,
/// announcements and support. Switches to the member app once the status turns active.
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
          child: AsyncBody<(ApplicationStatus, Obligations?, List<PaymentIntent>)>(
            load: () async {
              final s = await api.registerStatus(state.applicationId ?? '');
              if (s.status == 'active') {
                await state.becameActive(memberNo: s.memberNo);
              }
              Obligations? o;
              List<PaymentIntent> p = const [];
              try {
                o = await api.obligations();
              } catch (_) {}
              try {
                p = await api.payments(purpose: PaymentPurpose.joiningFee);
              } catch (_) {}
              return (s, o, p);
            },
            builder: (context, data, reload) {
              final (s, o, payments) = data;
              final joining = o?.byKind('joining_fee');
              final feePaid = s.joiningFeePaid || (joining?.settled ?? false) || payments.any((p) => p.isPosted);
              final feeInProgress = payments.any((p) => !p.isFinal);
              return ListView(
                padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
                children: [
                  PageHeader('Hello ${state.firstName ?? ''}'.trim(), subtitle: 'Your membership application'),
                  const SizedBox(height: 12),
                  Panel(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Row(children: [
                        const Expanded(child: Text('Application status', style: TextStyle(fontWeight: FontWeight.w800))),
                        StatusPill(memberStatusLabel(s.status), key: const Key('app-status'), color: memberStatusColor(s.status)),
                      ]),
                      const SizedBox(height: 12),
                      _Timeline(status: s.status, feePaid: feePaid),
                      if (s.reason != null) ...[
                        const SizedBox(height: 8),
                        Text(s.reason!, style: const TextStyle(color: PivoColors.withdraw)),
                      ],
                      if (s.submittedAt != null) InfoRow('Submitted', fmtDateTime(s.submittedAt)),
                      InfoRow('Application', state.applicationId ?? '—'),
                      if (s.memberNo != null) InfoRow('Member number', s.memberNo!),
                    ]),
                  ),
                  for (final n in s.nextSteps) Padding(padding: const EdgeInsets.only(top: 8), child: Text('• $n')),
                  const SectionTitle('Joining fee'),
                  if (s.status == 'rejected')
                    const Text('No payment is needed.', style: TextStyle(color: PivoColors.muted))
                  else if (feePaid)
                    const SoftBanner(icon: Icons.check_circle_rounded, label: 'Joining fee paid', color: PivoColors.deposit, soft: PivoColors.depositSoft)
                  else
                    NavTile(
                      key: const Key('pay-joining-fee'),
                      icon: Icons.how_to_reg_rounded,
                      color: PivoColors.ochre,
                      title: feeInProgress ? 'Payment in progress' : 'Pay joining fee',
                      subtitle: joining != null ? fmtMoney(joining.outstanding) : 'Required before your membership is activated',
                      onTap: () => payObligation(context, 'joining_fee', obligation: joining).then((_) => reload()),
                    ),
                  for (final p in payments.take(3)) PaymentHistoryTile(intent: p),
                  const SectionTitle('Meanwhile'),
                  NavTile(
                    icon: Icons.campaign_rounded,
                    title: 'Announcements',
                    onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const AnnouncementsScreen())),
                  ),
                  NavTile(
                    icon: Icons.support_agent_rounded,
                    title: 'Ask a question',
                    onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const SupportScreen())),
                  ),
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

class _Timeline extends StatelessWidget {
  const _Timeline({required this.status, required this.feePaid});
  final String status;
  final bool feePaid;
  @override
  Widget build(BuildContext context) {
    final rejected = status == 'rejected';
    final verified = status == 'verified' || status == 'active';
    final steps = [
      ('Application submitted', true),
      ('Joining fee paid', feePaid),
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
