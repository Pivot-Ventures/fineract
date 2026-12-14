import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../api/gateway_api.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../documents/document_picker.dart';
import '../documents/documents_api.dart';
import '../documents/statements_screen.dart';
import '../payments/payments_api.dart';
import '../payments/payments_hub_screen.dart';
import 'children_api.dart';

class ChildrenScreen extends StatelessWidget {
  const ChildrenScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    final key = GlobalKey<AsyncBodyState<List<Child>>>();
    return FeatureScaffold(
      title: 'Children',
      fab: FloatingActionButton.extended(
        onPressed: () async {
          final ok = await Navigator.of(context).push<bool>(MaterialPageRoute(builder: (_) => const RegisterChildScreen()));
          if (ok == true) key.currentState?.reload();
        },
        icon: const Icon(Icons.person_add_alt_1_rounded),
        label: const Text('Add a child'),
      ),
      body: AsyncBody<List<Child>>(
        key: key,
        load: api.children,
        builder: (context, kids, _) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 96),
          children: [
            const PageHeader('Savings for your children', subtitle: 'Each child has their own savings balance and can own shares.'),
            const SizedBox(height: 8),
            if (kids.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('No children registered yet.', textAlign: TextAlign.center)),
            for (final c in kids)
              NavTile(
                icon: Icons.child_care_rounded,
                title: c.name,
                subtitle: c.live ? '${fmtMoney(c.savingsBalance)} saved · ${c.shares} shares' : c.statusLabel,
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => ChildDetailScreen(id: c.id, name: c.name))),
              ),
          ],
        ),
      ),
    );
  }
}

class ChildDetailScreen extends StatelessWidget {
  const ChildDetailScreen({super.key, required this.id, required this.name});
  final int id;
  final String name;
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: name,
      body: AsyncBody<Child>(
        load: () => api.child(id),
        builder: (context, c, reload) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
          children: [
            if (c.notice != null) SoftBanner(icon: Icons.cake_rounded, label: c.notice!, color: PivoColors.ochre, soft: PivoColors.ochreSoft),
            const SizedBox(height: 8),
            Panel(
              child: Column(children: [
                InfoRow('Savings', fmtMoney(c.savingsBalance), bold: true),
                InfoRow('Shares', c.pendingShares > 0 ? '${c.shares} (+${c.pendingShares} pending)' : '${c.shares}'),
                if (c.dateOfBirth != null) InfoRow('Date of birth', fmtDate(c.dateOfBirth)),
                if (c.adultOn != null) InfoRow('Account moves to them on', fmtDate(c.adultOn)),
                if (c.savingsAccountNo.isNotEmpty) InfoRow('Savings account', c.savingsAccountNo),
                InfoRow('Status', c.statusLabel),
              ]),
            ),
            const SizedBox(height: 12),
            Row(children: [
              Expanded(
                child: FilledButton.icon(
                  onPressed: !c.canDeposit || c.savingsTarget == null
                      ? null
                      : () => openSavingsDeposit(context,
                              savingsId: c.savingsTarget,
                              purpose: jStr(c.payment['savingsPurpose'], PaymentPurpose.childSavingsDeposit),
                              forWhom: c.name)
                          .then((_) => reload()),
                  icon: const Icon(Icons.savings_rounded),
                  label: const Text('Deposit'),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: OutlinedButton.icon(
                  style: OutlinedButton.styleFrom(minimumSize: const Size.fromHeight(48)),
                  onPressed: !c.canBuyShares || c.shareTarget == null
                      ? null
                      : () => openSharePurchase(context,
                              shareAccountId: c.shareTarget,
                              forWhom: c.name,
                              owned: c.shares + c.pendingShares,
                              pendingFirst: c.sharesFirstSubscription ? c.pendingShares : null)
                          .then((_) => reload()),
                  icon: const Icon(Icons.pie_chart_rounded),
                  label: const Text('Buy shares'),
                ),
              ),
            ]),
            if (c.live && c.savingsTarget != null)
              TextButton.icon(
                onPressed: () => StatementsScreen.open(
                    context,
                    StatementTarget(StatementAccountType.savings, c.savingsTarget!, '${c.name} · ${c.savingsAccountNo}',
                        childId: c.id)),
                icon: const Icon(Icons.description_rounded),
                label: const Text('Download statement'),
              ),
            const SectionTitle('Recent activity'),
            if (c.transactions.isEmpty) const Text('No transactions yet.', style: TextStyle(color: PivoColors.muted)),
            for (final t in c.transactions)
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

class RegisterChildScreen extends StatefulWidget {
  const RegisterChildScreen({super.key});
  @override
  State<RegisterChildScreen> createState() => _RegisterChildScreenState();
}

class _RegisterChildScreenState extends State<RegisterChildScreen> {
  final _form = GlobalKey<FormState>();
  final _first = TextEditingController();
  final _last = TextEditingController();
  final _middle = TextEditingController();
  DateTime? _dob;
  String _idKind = 'birth_certificate';
  String _relationship = 'parent';
  UploadFile? _certificate;
  UploadFile? _guardianship;
  bool _busy = false;

  @override
  Widget build(BuildContext context) {
    return FeatureScaffold(
      title: 'Add a child',
      body: Form(
        key: _form,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          TextFormField(controller: _first, decoration: const InputDecoration(labelText: 'First name'), validator: _req),
          const SizedBox(height: 12),
          TextFormField(controller: _middle, decoration: const InputDecoration(labelText: 'Middle name (optional)')),
          const SizedBox(height: 12),
          TextFormField(controller: _last, decoration: const InputDecoration(labelText: 'Last name'), validator: _req),
          const SizedBox(height: 12),
          ListTile(
            contentPadding: EdgeInsets.zero,
            title: const Text('Date of birth'),
            subtitle: Text(_dob == null ? 'Choose' : fmtDate(_dob)),
            trailing: const Icon(Icons.calendar_month_rounded),
            onTap: () async {
              final now = DateTime.now();
              final d = await showDatePicker(context: context, firstDate: DateTime(now.year - 18), lastDate: now, initialDate: _dob ?? DateTime(now.year - 5));
              if (d != null) setState(() => _dob = d);
            },
          ),
          DropdownButtonFormField<String>(
            isExpanded: true,
            initialValue: _relationship,
            decoration: const InputDecoration(labelText: 'You are the child\'s'),
            items: const [
              DropdownMenuItem(value: 'parent', child: Text('Parent')),
              DropdownMenuItem(value: 'guardian', child: Text('Legal guardian')),
            ],
            onChanged: (v) => setState(() => _relationship = v!),
          ),
          const SectionTitle('Documents'),
          DropdownButtonFormField<String>(
            isExpanded: true,
            initialValue: _idKind,
            decoration: const InputDecoration(labelText: 'Child\'s identity document'),
            items: const [
              DropdownMenuItem(value: 'birth_certificate', child: Text('Birth certificate')),
              DropdownMenuItem(value: 'national_id', child: Text('National ID')),
              DropdownMenuItem(value: 'passport', child: Text('Passport')),
            ],
            onChanged: (v) => setState(() => _idKind = v!),
          ),
          const SizedBox(height: 8),
          _DocRow(label: 'Photo or PDF of the document', file: _certificate, onPick: () async {
            final f = await pickDocumentImage(context, name: _idKind);
            if (f != null) setState(() => _certificate = f);
          }),
          if (_relationship == 'guardian')
            _DocRow(label: 'Proof of guardianship', file: _guardianship, onPick: () async {
              final f = await pickDocumentImage(context, name: 'guardianship_proof');
              if (f != null) setState(() => _guardianship = f);
            }),
          const SizedBox(height: 16),
          FilledButton(onPressed: _busy ? null : _submit, child: const Text('Register child')),
        ]),
      ),
    );
  }

  String? _req(String? v) => (v ?? '').trim().isEmpty ? 'Required' : null;

  Future<void> _submit() async {
    if (!_form.currentState!.validate()) return;
    if (_dob == null) return showToast(context, 'Choose the date of birth', error: true);
    if (_certificate == null) return showToast(context, 'Add a photo of the child\'s identity document', error: true);
    if (_relationship == 'guardian' && _guardianship == null) return showToast(context, 'Add proof of guardianship', error: true);
    final api = context.read<AppState>().api;
    setState(() => _busy = true);
    final ok = await guard(context, () async {
      await api.registerChild(
        firstName: _first.text.trim(),
        middleName: _middle.text.trim().isEmpty ? null : _middle.text.trim(),
        lastName: _last.text.trim(),
        dateOfBirth: _dob!,
        relationship: _relationship,
        documents: {_idKind: _certificate!, if (_relationship == 'guardian' && _guardianship != null) 'guardianship_proof': _guardianship!},
      );
      return true;
    }, success: 'Child registered. We will confirm once verified.');
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok == true) Navigator.pop(context, true);
  }
}

class _DocRow extends StatelessWidget {
  const _DocRow({required this.label, required this.file, required this.onPick});
  final String label;
  final UploadFile? file;
  final VoidCallback onPick;
  @override
  Widget build(BuildContext context) => NavTile(
        icon: file == null ? Icons.upload_file_rounded : Icons.check_circle_rounded,
        color: file == null ? PivoColors.accent : PivoColors.deposit,
        title: label,
        subtitle: file == null ? 'Tap to add' : '${file!.filename} · ${(file!.bytes.lengthInBytes / 1024).round()} KB',
        onTap: onPick,
      );
}
