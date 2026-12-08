import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/ui.dart';
import '../dashboard/dashboard_api.dart';
import '../feature_entry.dart';
import 'documents_api.dart';
import 'statements_screen.dart';

/// Statements for the member's savings accounts and share account.
class MyStatementsScreen extends StatelessWidget {
  const MyStatementsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final state = context.read<AppState>();
    return Material(
      color: PivoColors.bg,
      child: AsyncBody<List<StatementTarget>>(
      load: () async {
        final targets = StatementsScreen.ownTargets(state);
        try {
          final h = await state.api.shares();
          if (h.accountId != null) targets.add(StatementTarget(StatementAccountType.shares, h.accountId!, 'Shares · ${h.accountNo}'));
        } catch (_) {}
        return targets;
      },
      builder: (context, t, _) => StatementsScreen(targets: t),
      ),
    );
  }
}

final List<FeatureEntry> documentsEntries = [
  FeatureEntry(
    id: 'statements',
    title: 'Statements',
    subtitle: 'Download PDF statements',
    icon: Icons.description_rounded,
    section: FeatureSection.account,
    order: 30,
    builder: (_) => const MyStatementsScreen(),
  ),
];
