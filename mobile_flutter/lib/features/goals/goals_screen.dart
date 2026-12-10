import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../payments/payments_hub_screen.dart';
import 'goals_api.dart';

class GoalsScreen extends StatelessWidget {
  const GoalsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    final key = GlobalKey<AsyncBodyState<List<Goal>>>();
    return FeatureScaffold(
      title: 'Savings goals',
      fab: FloatingActionButton.extended(
        onPressed: () async {
          final ok = await showModalBottomSheet<bool>(context: context, isScrollControlled: true, builder: (_) => const _NewGoalSheet());
          if (ok == true) key.currentState?.reload();
        },
        icon: const Icon(Icons.flag_rounded),
        label: const Text('New goal'),
      ),
      body: AsyncBody<List<Goal>>(
        key: key,
        load: api.goals,
        builder: (context, goals, reload) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 96),
          children: [
            const PageHeader('Save towards something', subtitle: 'Set a target and watch your progress with every deposit.'),
            const SizedBox(height: 8),
            if (goals.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('No goals yet.', textAlign: TextAlign.center)),
            for (final g in goals.where((g) => !g.archived))
              Panel(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Row(children: [
                    Expanded(child: Text(g.name, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15))),
                    if (g.reached) const StatusPill('Reached', color: PivoColors.deposit, icon: Icons.emoji_events_rounded),
                    PopupMenuButton<String>(
                      onSelected: (_) async {
                        await guard(context, () => api.deleteGoal(g.id), success: 'Goal removed');
                        reload();
                      },
                      itemBuilder: (_) => const [PopupMenuItem(value: 'delete', child: Text('Remove goal'))],
                    ),
                  ]),
                  const SizedBox(height: 6),
                  LinearProgressIndicator(value: g.progress, minHeight: 10, borderRadius: BorderRadius.circular(8)),
                  const SizedBox(height: 6),
                  Text('${fmtMoney(g.savedAmount)} of ${fmtMoney(g.targetAmount)} · ${(g.progress * 100).round()}%'),
                  if (g.targetDate != null)
                    Text(
                      g.reached ? 'Target date ${fmtDate(g.targetDate)}' : 'By ${fmtDate(g.targetDate)} · about ${fmtMoney(g.monthlyNeeded)} a month',
                      style: const TextStyle(fontSize: 12, color: PivoColors.muted),
                    ),
                  if (!g.reached)
                    Align(
                      alignment: Alignment.centerRight,
                      child: TextButton(onPressed: () => openSavingsDeposit(context, savingsId: g.accountId), child: const Text('Add money')),
                    ),
                ]),
              ),
          ],
        ),
      ),
    );
  }
}

class _NewGoalSheet extends StatefulWidget {
  const _NewGoalSheet();
  @override
  State<_NewGoalSheet> createState() => _NewGoalSheetState();
}

class _NewGoalSheetState extends State<_NewGoalSheet> {
  final _name = TextEditingController();
  final _amount = TextEditingController();
  final _form = GlobalKey<FormState>();
  DateTime _date = DateTime(DateTime.now().year + 1, DateTime.now().month, 1);

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + MediaQuery.viewInsetsOf(context).bottom),
      child: Form(
        key: _form,
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          const Text('New goal', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
          const SizedBox(height: 12),
          TextFormField(
              controller: _name,
              maxLength: 60,
              decoration: const InputDecoration(labelText: 'What are you saving for?'),
              validator: (v) => (v ?? '').trim().isEmpty ? 'Name your goal' : null),
          const SizedBox(height: 12),
          TextFormField(
            controller: _amount,
            decoration: const InputDecoration(labelText: 'Target amount', prefixText: 'UGX '),
            keyboardType: TextInputType.number,
            inputFormatters: [FilteringTextInputFormatter.digitsOnly],
            validator: (v) => (int.tryParse(v ?? '') ?? 0) < 1000 ? 'At least UGX 1,000' : null,
          ),
          const SizedBox(height: 8),
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: const Text('Target date'),
            subtitle: Text(fmtDate(_date)),
            trailing: const Icon(Icons.calendar_month_rounded),
            onTap: () async {
              final d = await showDatePicker(context: context, firstDate: DateTime.now().add(const Duration(days: 1)), lastDate: DateTime(DateTime.now().year + 30), initialDate: _date);
              if (d != null) setState(() => _date = d);
            },
          ),
          const SizedBox(height: 8),
          FilledButton(
            onPressed: () async {
              if (!_form.currentState!.validate()) return;
              final api = context.read<AppState>().api;
              final savingsId = context.read<AppState>().bundle?.savings.firstOrNull?.id;
              final g = await guard(
                  context,
                  () => api.createGoal(name: _name.text.trim(), targetAmount: int.parse(_amount.text), targetDate: _date, savingsAccountId: savingsId),
                  success: 'Goal created');
              if (g != null && context.mounted) Navigator.pop(context, true);
            },
            child: const Text('Create goal'),
          ),
        ]),
      ),
    );
  }
}
