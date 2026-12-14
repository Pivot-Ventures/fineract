import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../api/gateway_api.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/pin_pad.dart';
import '../../widgets/ui.dart';
import '../documents/documents_api.dart';
import '../documents/statements_screen.dart';
import '../payments/payments_api.dart';
import '../payments/payments_hub_screen.dart';
import 'institutions_api.dart';

class InstitutionsScreen extends StatelessWidget {
  const InstitutionsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'My institutions',
      actions: [
        IconButton(
          tooltip: 'Approvals',
          icon: const Icon(Icons.fact_check_rounded),
          onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ApprovalsScreen())),
        ),
      ],
      body: AsyncBody<List<Institution>>(
        load: api.institutions,
        builder: (context, items, _) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            const PageHeader('Institutions & groups', subtitle: 'Accounts you sign for or manage.'),
            const SizedBox(height: 8),
            if (items.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('You are not a signatory of any institution.', textAlign: TextAlign.center)),
            for (final i in items)
              NavTile(
                icon: i.kind == 'informal' ? Icons.groups_rounded : Icons.apartment_rounded,
                title: i.name,
                subtitle: '${i.kindLabel}${i.role.isNotEmpty ? ' · ${i.role}' : ''}${i.active ? '' : ' · ${i.status}'}',
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => InstitutionDetailScreen(id: i.id, name: i.name))),
              ),
          ],
        ),
      ),
    );
  }
}

class InstitutionDetailScreen extends StatelessWidget {
  const InstitutionDetailScreen({super.key, required this.id, required this.name});
  final int id;
  final String name;
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: name,
      body: AsyncBody<Institution>(
        load: () => api.institution(id),
        builder: (context, i, reload) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            Panel(
              child: Column(children: [
                InfoRow('Savings balance', fmtMoney(i.savingsBalance), bold: true),
                if (i.shares > 0) InfoRow('Shares', '${i.shares}'),
                InfoRow('Type', i.kindLabel),
                InfoRow('Your role', i.role.isEmpty ? '—' : i.role),
                if (!i.active) InfoRow('Status', i.status),
                InfoRow('Approvals needed', '${i.approvalsRequired} signatories'),
                if (i.savingsAccountNo.isNotEmpty) InfoRow('Account', i.savingsAccountNo),
              ]),
            ),
            const SizedBox(height: 12),
            Row(children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: i.savingsId == null || !i.active
                      ? null
                      : () => openSavingsDeposit(context, savingsId: i.savingsId, purpose: PaymentPurpose.institutionSavingsDeposit, forWhom: i.name).then((_) => reload()),
                  icon: const Icon(Icons.savings_rounded),
                  label: const Text('Deposit'),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: OutlinedButton.icon(
                  style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(48)),
                  onPressed: !i.isSignatory || i.savingsId == null
                      ? null
                      : () => StatementsScreen.open(context, StatementTarget(StatementAccountType.institution, i.id, '${i.name} · all accounts')),
                  icon: const Icon(Icons.description_outlined),
                  label: const Text('Statement'),
                ),
              ),
            ]),
            if (i.pendingApprovals > 0)
              Padding(
                padding: const EdgeInsets.only(top: 10),
                child: NavTile(
                  icon: Icons.fact_check_rounded,
                  color: PivoColors.ochre,
                  title: '${i.pendingApprovals} waiting for approval',
                  onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ApprovalsScreen())),
                ),
              ),
            const SectionTitle('Recent activity'),
            if (i.transactions.isEmpty) const Text('No transactions yet.', style: TextStyle(color: PivoColors.muted)),
            for (final t in i.transactions)
              ListTile(
                dense: true,
                title: Text(jStr(t['type'], 'Transaction')),
                subtitle: Text(fmtDate(jDate(t['date']))),
                trailing: Text(fmtAmt(jBool(t['credit']) ? jNum(t['amount']) : -jNum(t['amount'])),
                    style: TextStyle(fontWeight: FontWeight.w800, color: amountColor(jBool(t['credit'])))),
              ),
          ],
        ),
      ),
    );
  }
}

/// Approvals inbox: requests from institutions where the member is a signatory.
class ApprovalsScreen extends StatelessWidget {
  const ApprovalsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Approvals',
      body: AsyncBody<List<ApprovalRequest>>(
        load: api.approvals,
        builder: (context, items, reload) {
          final mine = items.where((a) => a.awaitingMe).toList();
          final rest = items.where((a) => !a.awaitingMe).toList();
          return ListView(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
            children: [
              const SectionTitle('Waiting for you'),
              if (mine.isEmpty) const Text('Nothing to approve.', style: TextStyle(color: PivoColors.muted)),
              for (final a in mine) _ApprovalCard(a: a, onDone: reload),
              if (rest.isNotEmpty) const SectionTitle('Earlier'),
              for (final a in rest) _ApprovalCard(a: a, onDone: reload),
            ],
          );
        },
      ),
    );
  }
}

class _ApprovalCard extends StatelessWidget {
  const _ApprovalCard({required this.a, required this.onDone});
  final ApprovalRequest a;
  final Future<void> Function() onDone;

  @override
  Widget build(BuildContext context) {
    return Panel(
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(child: Text(a.institutionName, style: const TextStyle(fontWeight: FontWeight.w800))),
          StatusPill(a.status == 'pending' && a.myVote != null ? 'You: ${a.myVote}' : a.status,
              color: a.status == 'rejected' || a.status == 'failed' ? PivoColors.withdraw : (a.status == 'executed' ? PivoColors.deposit : PivoColors.ochre)),
        ]),
        const SizedBox(height: 6),
        InfoRow(a.actionLabel, a.amount > 0 ? fmtMoney(a.amount) : '', bold: true),
        if (a.description.isNotEmpty) Text(a.description),
        Text('Requested ${fmtDateTime(a.createdAt)}${a.status == 'pending' && a.expiresAt != null ? ' · expires ${fmtDateTime(a.expiresAt)}' : ''}',
            style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
        if (a.error != null) Text(a.error!, style: const TextStyle(fontSize: 12, color: PivoColors.withdraw)),
        Text('${a.approvals} of ${a.required} approvals', style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
        if (a.awaitingMe) ...[
          const SizedBox(height: 10),
          Row(children: [
            Expanded(
              child: OutlinedButton(
                style: OutlinedButton.styleFrom(foregroundColor: PivoColors.withdraw, minimumSize: const Size.fromHeight(44)),
                onPressed: () => _decide(context, false),
                child: const Text('Reject'),
              ),
            ),
            const SizedBox(width: 10),
            Expanded(child: FilledButton(onPressed: () => _decide(context, true), child: const Text('Approve'))),
          ]),
        ],
      ]),
    );
  }

  Future<void> _decide(BuildContext context, bool approve) async {
    final api = context.read<AppState>().api;
    final done = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (_) => PinConfirmSheet(
        title: approve ? (a.amount > 0 ? 'Approve ${fmtMoney(a.amount)}?' : 'Approve this request?') : 'Reject this request?',
        action: (pin) => api.decideApproval(a.id, approve: approve, pin: pin),
      ),
    );
    if (done == true && context.mounted) {
      showToast(context, approve ? 'Approved' : 'Rejected');
      await onDone();
    }
  }
}

/// Bottom sheet that asks for the PIN and runs [action]; pops true on success.
class PinConfirmSheet extends StatefulWidget {
  const PinConfirmSheet({super.key, required this.title, required this.action});
  final String title;
  final Future<void> Function(String pin) action;
  @override
  State<PinConfirmSheet> createState() => _PinConfirmSheetState();
}

class _PinConfirmSheetState extends State<PinConfirmSheet> {
  bool _busy = false;
  String? _error;
  int _attempt = 0;

  @override
  Widget build(BuildContext context) {
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 20, 16, 16),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Text(widget.title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          const Text('Enter your PIN to confirm', style: TextStyle(color: PivoColors.muted)),
          const SizedBox(height: 16),
          PinPad(
            key: ValueKey(_attempt),
            busy: _busy,
            error: _error,
            onComplete: (pin) async {
              final state = context.read<AppState>();
              setState(() => _busy = true);
              try {
                await widget.action(pin);
                if (mounted) Navigator.pop(this.context, true);
              } catch (e) {
                if (state.handleSessionError(e)) {
                  if (mounted) Navigator.pop(this.context, false);
                  return;
                }
                if (mounted) {
                  setState(() {
                    _busy = false;
                    _error = e is ApiException ? e.message : '$e';
                    _attempt++;
                  });
                }
              }
            },
          ),
        ]),
      ),
    );
  }
}
