import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import 'support_api.dart';

class SupportScreen extends StatelessWidget {
  const SupportScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    final key = GlobalKey<AsyncBodyState<List<Enquiry>>>();
    return FeatureScaffold(
      title: 'Help & support',
      fab: FloatingActionButton.extended(
        onPressed: () async {
          final created = await Navigator.of(context).push<bool>(MaterialPageRoute(builder: (_) => const _NewEnquiryScreen()));
          if (created == true) key.currentState?.reload();
        },
        icon: const Icon(Icons.edit_rounded),
        label: const Text('New enquiry'),
      ),
      body: AsyncBody<List<Enquiry>>(
        key: key,
        load: api.enquiries,
        builder: (context, items, _) => ListView(
          padding: const EdgeInsets.fromLTRB(16, 8, 16, 96),
          children: [
            PageHeader('How can we help?', subtitle: 'Send ${Brand.current.orgName} a question. Staff will never ask for your PIN.'),
            const SizedBox(height: 8),
            if (items.isEmpty) const Padding(padding: EdgeInsets.all(24), child: Text('No enquiries yet.', textAlign: TextAlign.center)),
            for (final e in items)
              Card(
                margin: const EdgeInsets.only(bottom: 8),
                child: ListTile(
                  onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => _ThreadScreen(id: e.id, subject: e.subject))),
                  title: Text(e.subject, style: const TextStyle(fontWeight: FontWeight.w700)),
                  subtitle: Text('${fmtDateTime(e.updatedAt)}${e.lastMessage.isEmpty ? '' : ' · ${e.lastMessage}'}', maxLines: 1, overflow: TextOverflow.ellipsis),
                  trailing: StatusPill(e.status, color: e.status == 'closed' ? PivoColors.muted : PivoColors.accent),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _NewEnquiryScreen extends StatefulWidget {
  const _NewEnquiryScreen();
  @override
  State<_NewEnquiryScreen> createState() => _NewEnquiryScreenState();
}

class _NewEnquiryScreenState extends State<_NewEnquiryScreen> {
  final _subject = TextEditingController();
  final _message = TextEditingController();
  final _form = GlobalKey<FormState>();
  String _category = 'payments';
  bool _busy = false;

  static const _categories = {
    'payments': 'Payments & receipts',
    'membership': 'Membership & registration',
    'shares': 'Shares',
    'savings': 'Savings',
    'account': 'My account & app',
    'other': 'Something else',
  };

  @override
  Widget build(BuildContext context) {
    return FeatureScaffold(
      title: 'New enquiry',
      body: Form(
        key: _form,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          DropdownButtonFormField<String>(
            isExpanded: true,
            initialValue: _category,
            decoration: const InputDecoration(labelText: 'Topic'),
            items: [for (final e in _categories.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
            onChanged: (v) => setState(() => _category = v!),
          ),
          const SizedBox(height: 12),
          TextFormField(
            controller: _subject,
            decoration: const InputDecoration(labelText: 'Subject'),
            maxLength: 120,
            validator: (v) => (v ?? '').trim().length < 3 ? 'Enter a subject' : null,
          ),
          TextFormField(
            controller: _message,
            decoration: const InputDecoration(labelText: 'Message', alignLabelWithHint: true),
            minLines: 5,
            maxLines: 10,
            maxLength: 2000,
            validator: (v) => (v ?? '').trim().length < 5 ? 'Tell us a little more' : null,
          ),
          const SizedBox(height: 4),
          const Text('Do not include your PIN or mobile money PIN.', style: TextStyle(fontSize: 12, color: PivoColors.muted)),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: _busy
                ? null
                : () async {
                    if (!_form.currentState!.validate()) return;
                    setState(() => _busy = true);
                    final api = context.read<AppState>().api;
                    final id = await guard(context,
                        () => api.createEnquiry(subject: _subject.text.trim(), category: _category, message: _message.text.trim()),
                        success: 'Sent. We will reply here.');
                    if (!mounted) return;
                    setState(() => _busy = false);
                    if (id != null) Navigator.pop(this.context, true);
                  },
            child: const Text('Send'),
          ),
        ]),
      ),
    );
  }
}

class _ThreadScreen extends StatefulWidget {
  const _ThreadScreen({required this.id, required this.subject});
  final String id;
  final String subject;
  @override
  State<_ThreadScreen> createState() => _ThreadScreenState();
}

class _ThreadScreenState extends State<_ThreadScreen> {
  final _reply = TextEditingController();
  final _key = GlobalKey<AsyncBodyState<Enquiry>>();

  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: widget.subject,
      body: Column(children: [
        Expanded(
          child: AsyncBody<Enquiry>(
            key: _key,
            load: () => api.enquiry(widget.id),
            builder: (context, e, _) => ListView(
              padding: const EdgeInsets.all(16),
              children: [
                for (final m in e.messages)
                  Align(
                    alignment: m.fromMember ? Alignment.centerRight : Alignment.centerLeft,
                    child: Container(
                      margin: const EdgeInsets.only(bottom: 8),
                      padding: const EdgeInsets.all(12),
                      constraints: const BoxConstraints(maxWidth: 480),
                      decoration: BoxDecoration(
                        color: m.fromMember ? PivoColors.accent100 : Colors.white,
                        borderRadius: BorderRadius.circular(14),
                      ),
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text(m.body),
                        const SizedBox(height: 4),
                        Text('${m.fromMember ? 'You' : 'Support'} · ${fmtDateTime(m.at)}', style: const TextStyle(fontSize: 11, color: PivoColors.muted)),
                      ]),
                    ),
                  ),
              ],
            ),
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(12, 4, 12, 12),
          child: Row(children: [
            Expanded(child: TextField(controller: _reply, decoration: const InputDecoration(hintText: 'Reply…'), minLines: 1, maxLines: 4)),
            IconButton(
              icon: const Icon(Icons.send_rounded),
              onPressed: () async {
                final t = _reply.text.trim();
                if (t.isEmpty) return;
                final ok = await guard(context, () async {
                  await api.replyEnquiry(widget.id, t);
                  return true;
                });
                if (ok == true) {
                  _reply.clear();
                  _key.currentState?.reload();
                } else if (mounted) {
                  showToast(this.context, 'Not sent', error: true);
                }
              },
            ),
          ]),
        ),
      ]),
    );
  }
}
