import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../../api/gateway_api.dart';
import '../../models/json.dart';
import '../../screens/more_screen.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../dashboard/member_dashboard.dart';
import '../documents/document_picker.dart';
import '../registration/countries.dart';
import '../registration/registration_flow.dart' show normalisePhone, looksLikeEmail;
import '../registration/registration_models.dart';
import 'profile_api.dart';

/// Personal details and pending change requests (scope 3.1 "Update profile", 3.6).
class ProfileDetailsScreen extends StatelessWidget {
  const ProfileDetailsScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'My details',
      body: AsyncBody<MemberProfile>(
        load: api.profile,
        builder: (context, pr, reload) {
          final p = pr.details;
          return ListView(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
            children: [
              Panel(
                child: Column(children: [
                  InfoRow('Member number', pr.memberNo, bold: true),
                  InfoRow('Status', memberStatusLabel(pr.status)),
                  InfoRow('Category', pr.category == 'founder' ? 'Founder' : 'Ordinary'),
                  if (pr.memberSince != null) InfoRow('Member since', fmtDate(pr.memberSince)),
                ]),
              ),
              const SectionTitle('Personal'),
              Panel(
                child: Column(children: [
                  InfoRow('Name', p.fullName),
                  InfoRow('Date of birth', fmtDate(p.dateOfBirth)),
                  InfoRow('Nationality', countryName(p.nationality)),
                  InfoRow('ID', '${IdTypes.label(p.idType)} · ${_mask(p.idNumber)}'),
                  InfoRow('Phone', p.phone.isEmpty ? '—' : '+${p.phone}'),
                  InfoRow('Email', p.email.isEmpty ? '—' : p.email),
                  InfoRow('Address', [p.addressLine1, p.city, p.district].where((s) => s.isNotEmpty).join(', ')),
                ]),
              ),
              const SectionTitle('Next of kin'),
              Panel(
                child: Column(children: [
                  InfoRow('Name', p.kinName.isEmpty ? '—' : p.kinName),
                  InfoRow('Relationship', p.kinRelationship.isEmpty ? '—' : p.kinRelationship),
                  InfoRow('Phone', p.kinPhone.isEmpty ? '—' : '+${p.kinPhone}'),
                ]),
              ),
              if (pr.documents.isNotEmpty) ...[
                const SectionTitle('Documents on file'),
                Panel(child: Column(children: [
                  for (final d in pr.documents) InfoRow(documentKindLabels[jStr(d['kind'])] ?? jStr(d['kind']), jStr(d['status'], 'on file')),
                ])),
              ],
              if (pr.changeRequests.isNotEmpty) ...[
                const SectionTitle('Change requests'),
                for (final c in pr.changeRequests)
                  Card(
                    margin: const EdgeInsets.only(bottom: 8),
                    child: ListTile(
                      title: Text('Requested ${fmtDate(jDate(c['createdAt']))}'),
                      subtitle: Text(jMap(c['fields']).keys.join(', ')),
                      trailing: StatusPill(jStr(c['status'], 'pending'), color: PivoColors.ochre),
                    ),
                  ),
              ],
              const SizedBox(height: 16),
              FilledButton.icon(
                onPressed: () async {
                  final ok = await Navigator.of(context).push<bool>(MaterialPageRoute(builder: (_) => ChangeRequestScreen(current: p)));
                  if (ok == true) reload();
                },
                icon: const Icon(Icons.edit_note_rounded),
                label: const Text('Request a change'),
              ),
              const SizedBox(height: 8),
              const Text('Changes are checked by staff before they take effect.',
                  textAlign: TextAlign.center, style: TextStyle(fontSize: 12, color: PivoColors.muted)),
            ],
          );
        },
      ),
    );
  }

  static String _mask(String s) => s.length <= 4 ? s : '${'•' * (s.length - 4)}${s.substring(s.length - 4)}';
}

/// Edit contact, address, next of kin, or upload a renewed ID. Only changed fields are sent.
class ChangeRequestScreen extends StatefulWidget {
  const ChangeRequestScreen({super.key, required this.current});
  final PersonalDetails current;
  @override
  State<ChangeRequestScreen> createState() => _ChangeRequestScreenState();
}

class _ChangeRequestScreenState extends State<ChangeRequestScreen> {
  final _form = GlobalKey<FormState>();
  late final PersonalDetails _p = PersonalDetails.fromJson(widget.current.toJson());
  final _note = TextEditingController();
  final Map<String, UploadFile> _docs = {};
  bool _busy = false;

  Map<String, dynamic> _diff() {
    final a = widget.current.toJson(), b = _p.toJson();
    return {for (final k in b.keys) if ('${a[k]}' != '${b[k]}') k: b[k]};
  }

  Widget _field(String label, String initial, ValueChanged<String> set, {String? Function(String)? validator, TextInputType? type}) => Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: TextFormField(
          initialValue: initial,
          keyboardType: type,
          decoration: InputDecoration(labelText: label),
          onChanged: set,
          validator: validator == null ? null : (v) => validator(v ?? ''),
        ),
      );

  @override
  Widget build(BuildContext context) {
    return FeatureScaffold(
      title: 'Request a change',
      body: Form(
        key: _form,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          const SectionTitle('Contact'),
          _field('Phone', _p.phone.isEmpty ? '' : '+${_p.phone}', (v) => _p.phone = normalisePhone(v) ?? v,
              type: TextInputType.phone, validator: (v) => normalisePhone(v) == null ? 'Enter a valid phone' : null),
          _field('Email', _p.email, (v) => _p.email = v.trim(),
              type: TextInputType.emailAddress, validator: (v) => v.isEmpty || looksLikeEmail(v) ? null : 'Check the email'),
          const SectionTitle('Address'),
          _field('Street / village', _p.addressLine1, (v) => _p.addressLine1 = v),
          _field('Town / city', _p.city, (v) => _p.city = v),
          _field('District / region', _p.district, (v) => _p.district = v),
          const SectionTitle('Next of kin'),
          _field('Name', _p.kinName, (v) => _p.kinName = v),
          _field('Relationship', _p.kinRelationship, (v) => _p.kinRelationship = v),
          _field('Phone', _p.kinPhone.isEmpty ? '' : '+${_p.kinPhone}', (v) => _p.kinPhone = normalisePhone(v) ?? v, type: TextInputType.phone),
          const SectionTitle('Renewed identification (optional)'),
          _field('New document number', '', (v) {
            if (v.trim().isNotEmpty) _p.idNumber = v.trim();
          }),
          for (final k in IdTypes.requiredDocs(_p.idType))
            NavTile(
              icon: _docs.containsKey(k) ? Icons.check_circle_rounded : Icons.add_a_photo_rounded,
              color: _docs.containsKey(k) ? PivoColors.deposit : PivoColors.accent,
              title: documentKindLabels[k] ?? k,
              subtitle: _docs.containsKey(k) ? 'Ready to send' : 'Tap to add',
              onTap: () async {
                final f = await pickDocumentImage(context, name: k);
                if (f != null) setState(() => _docs[k] = f);
              },
            ),
          TextField(controller: _note, decoration: const InputDecoration(labelText: 'Note for staff (optional)'), maxLines: 2),
          const SizedBox(height: 16),
          FilledButton(onPressed: _busy ? null : _submit, child: const Text('Send request')),
        ]),
      ),
    );
  }

  Future<void> _submit() async {
    if (!_form.currentState!.validate()) return;
    final fields = _diff();
    if (fields.isEmpty && _docs.isEmpty) {
      showToast(context, 'Nothing has changed.', warn: true);
      return;
    }
    final api = context.read<AppState>().api;
    setState(() => _busy = true);
    final ok = await guard(context, () async {
      final id = await api.requestProfileChange(fields, note: _note.text.trim());
      for (final e in _docs.entries) {
        await api.uploadChangeRequestDocument(id, e.key, e.value);
      }
      return true;
    }, success: 'Request sent. We will let you know once it is reviewed.');
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok == true) Navigator.pop(context, true);
  }
}

/// PIN, biometrics and devices.
class SecurityScreen extends StatelessWidget {
  const SecurityScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    return FeatureScaffold(
      title: 'PIN & security',
      body: ListView(padding: const EdgeInsets.all(16), children: [
        Text(
          'The app locks after ${AppState.idleLock.inMinutes} minutes without activity'
          '${kIsWeb ? ' or 30 seconds in another tab' : ' or 1 minute in the background'}.',
          style: const TextStyle(color: PivoColors.muted, fontSize: 12),
        ),
        const SizedBox(height: 12),
        NavTile(
          icon: Icons.password_rounded,
          title: 'Change PIN',
          onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ChangePinScreen())),
        ),
        if (!kIsWeb)
          Card(
            margin: const EdgeInsets.only(bottom: 8),
            child: SwitchListTile(
              key: const Key('biometric-switch'),
              secondary: Icon(Icons.fingerprint_rounded, color: PivoColors.accent),
              title: const Text('Sign in with biometrics', style: TextStyle(fontWeight: FontWeight.w700)),
              subtitle: const Text('Fingerprint or face on this phone. Payments still need your PIN.'),
              value: state.biometricEnabled,
              onChanged: (on) async {
                if (!on) return state.disableBiometrics();
                final pin = await _askPin(context);
                if (pin == null || !context.mounted) return;
                // Check the PIN with the gateway before storing it.
                final ok = await guard(context, () async {
                  await state.api.login(memberNo: state.memberNo, applicationId: state.memberNo == null ? state.applicationId : null, pin: pin, deviceKey: state.api.deviceKey!).then((r) => state.api.token = '${r['token']}');
                  return true;
                });
                if (ok != true || !context.mounted) return;
                final enabled = await state.enableBiometrics(pin);
                if (!enabled && context.mounted) showToast(context, 'Biometrics are not available on this phone.', warn: true);
              },
            ),
          ),
        const SectionTitle('This device'),
        Panel(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            InfoRow('Registered device', state.session?.device.isNotEmpty == true ? state.session!.device : AppState.deviceName),
            if (kIsWeb)
              const Padding(
                padding: EdgeInsets.only(top: 6),
                child: Text(
                  'In a web browser the device key is kept in this browser\'s storage, which is weaker than a phone\'s '
                  'secure keystore. Sessions are shorter here; use the app on your own phone where you can, and never '
                  'sign in on a shared computer.',
                  style: TextStyle(fontSize: 12, color: PivoColors.ochre),
                ),
              ),
          ]),
        ),
        const SizedBox(height: 8),
        NavTile(
          icon: Icons.phonelink_erase_rounded,
          color: PivoColors.withdraw,
          title: 'Unlink this device',
          subtitle: 'Lost or changing phones? You will need a new activation code.',
          onTap: () => showSecuritySheet(context),
        ),
      ]),
    );
  }

  static Future<String?> _askPin(BuildContext context) {
    final c = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (d) => AlertDialog(
        title: const Text('Enter your PIN'),
        content: TextField(controller: c, obscureText: true, keyboardType: TextInputType.number, maxLength: 4, autofocus: true),
        actions: [
          TextButton(onPressed: () => Navigator.pop(d), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(d, c.text.length == 4 ? c.text : null), child: const Text('OK')),
        ],
      ),
    );
  }
}
