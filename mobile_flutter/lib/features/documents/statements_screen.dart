import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import 'documents_api.dart';
import 'download.dart';

class StatementTarget {
  const StatementTarget(this.accountType, this.accountId, this.label, {this.childId});
  final String accountType;
  final int accountId;
  final String label;

  /// Set for a child's account: the guardian downloads it with ?childId=.
  final int? childId;
}

/// Download a PDF statement for an account and period (share/save on mobile, download on web).
class StatementsScreen extends StatefulWidget {
  const StatementsScreen({super.key, required this.targets});
  final List<StatementTarget> targets;

  static Future<void> open(BuildContext context, StatementTarget t) =>
      Navigator.of(context).push(MaterialPageRoute(builder: (_) => StatementsScreen(targets: [t])));

  /// Member's own accounts from /v1/me (savings, loans); shares are added by the caller.
  static List<StatementTarget> ownTargets(AppState state) => [
        for (final s in state.bundle?.savings ?? const [])
          StatementTarget(StatementAccountType.savings, s.id, '${s.productName} · ${s.accountNo}'),
        for (final l in state.bundle?.loans ?? const [])
          StatementTarget(StatementAccountType.loan, l.id, '${l.productName} · ${l.accountNo}'),
      ];

  @override
  State<StatementsScreen> createState() => _StatementsScreenState();
}

class _StatementsScreenState extends State<StatementsScreen> {
  late StatementTarget? _target = widget.targets.firstOrNull;
  late DateTimeRange _range = _preset(3);

  static DateTimeRange _preset(int months) {
    final now = DateTime.now();
    return DateTimeRange(start: DateTime(now.year, now.month - months, now.day), end: now);
  }

  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Statements',
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
        children: [
          const PageHeader('Download a statement', subtitle: 'A PDF of every transaction in the period you choose.'),
          const SectionTitle('Account'),
          if (widget.targets.isEmpty) const Text('No accounts yet.', style: TextStyle(color: PivoColors.muted)),
          for (final t in widget.targets)
            Card(
              margin: const EdgeInsets.only(bottom: 8),
              child: ListTile(
                onTap: () => setState(() => _target = t),
                title: Text(t.label, style: const TextStyle(fontWeight: FontWeight.w700)),
                trailing: Icon(_target == t ? Icons.radio_button_checked : Icons.radio_button_off, color: PivoColors.accent),
              ),
            ),
          const SectionTitle('Period'),
          Wrap(spacing: 8, children: [
            for (final m in const [1, 3, 6, 12])
              ChoiceChip(label: Text(m == 12 ? '1 year' : '$m months'), selected: false, onSelected: (_) => setState(() => _range = _preset(m))),
            ActionChip(
              avatar: const Icon(Icons.date_range_rounded, size: 16),
              label: const Text('Custom'),
              onPressed: () async {
                final r = await showDateRangePicker(context: context, firstDate: DateTime(2020), lastDate: DateTime.now(), initialDateRange: _range);
                if (r != null) setState(() => _range = r);
              },
            ),
          ]),
          const SizedBox(height: 8),
          Text('${fmtDate(_range.start)} – ${fmtDate(_range.end)}', style: const TextStyle(fontWeight: FontWeight.w700)),
          const SizedBox(height: 20),
          FilledButton.icon(
            onPressed: _target == null
                ? null
                : () => downloadAndSave(
                      context,
                      () => api.statementPdf(
                          accountType: _target!.accountType,
                          accountId: _target!.accountId,
                          childId: _target!.childId,
                          from: _range.start,
                          to: _range.end),
                      'statement-${_target!.accountType}-${isoDate(_range.start)}-${isoDate(_range.end)}.pdf',
                    ),
            icon: const Icon(Icons.download_rounded),
            label: const Text('Download PDF'),
          ),
        ],
      ),
    );
  }
}
