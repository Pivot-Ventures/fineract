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
        builder: (context, p, reload) {
          return ListView(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
            children: [
              Panel(
                child: Column(children: [
                  if (p.memberNo.isNotEmpty) InfoRow('Member number', p.memberNo, bold: true),
                  InfoRow('Status', memberStatusLabel(p.status)),
                  InfoRow('Category', p.category == 'founder' ? 'Founder' : 'Ordinary'),
                ]),
              ),
              const SectionTitle('Personal'),
              Panel(
                child: Column(children: [
                  InfoRow('Name', p.fullName),
                  InfoRow('Date of birth', fmtDate(p.dateOfBirth)),
                  if (p.nationality.isNotEmpty) InfoRow('Nationality', countryName(p.nationality)),
                  for (final i in p.identification)
                    InfoRow(i.type.isEmpty ? 'ID' : i.type, '${i.number}${i.expiry != null ? ' · expires ${fmtDate(i.expiry)}' : ''}'),
                  InfoRow('Phone', p.phone.isEmpty ? '—' : p.phone),
                  InfoRow('Email', p.email.isEmpty ? '—' : p.email),
                  InfoRow('Address', [p.street, p.district, if (p.country.isNotEmpty) countryName(p.country)].where((s) => s.isNotEmpty).join(', ')),
                ]),
              ),
              const SectionTitle('Next of kin'),
              Panel(
                child: Column(children: [
                  if (p.nextOfKin.isEmpty) const InfoRow('Next of kin', '—'),
                  for (final k in p.nextOfKin)
                    InfoRow(jStr(k['name'], '—'), [jStr(k['relationship']), jStr(k['phone'])].where((s) => s.isNotEmpty).join(' · ')),
                ]),
              ),
              if (p.requests.isNotEmpty) ...[
                const SectionTitle('Change requests'),
                for (final c in p.requests)
                  Card(
                    margin: const EdgeInsets.only(bottom: 8),
                    child: ListTile(
                      title: Text(c.label),
                      subtitle: Text('Requested ${fmtDate(c.createdAt)}${c.reason != null ? ' · ${c.reason}' : ''}'),
                      trailing: StatusPill(c.status == 'pending' ? 'Being reviewed' : c.status,
                          color: c.status == 'rejected' ? PivoColors.withdraw : PivoColors.ochre),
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
                label: const Text('Update my details'),
              ),
              const SizedBox(height: 8),
              const Text('Email and address change at once. Phone, next of kin and ID changes are checked by staff first.',
                  textAlign: TextAlign.center, style: TextStyle(fontSize: 12, color: PivoColors.muted)),
            ],
          );
        },
      ),
    );
  }
}

/// Update contact, address, next of kin, or send a renewed ID. Each changed section is sent as its
/// own change request (POST /v1/profile/change-requests); ID photos go to POST /v1/profile/documents.
class ChangeRequestScreen extends StatefulWidget {
  const ChangeRequestScreen({super.key, required this.current});
  final MemberProfile current;
  @override
  State<ChangeRequestScreen> createState() => _ChangeRequestScreenState();
}

class _ChangeRequestScreenState extends State<ChangeRequestScreen> {
  final _form = GlobalKey<FormState>();
  late String _email = widget.current.email;
  String _phone = '';
  late String _street = widget.current.street;
  late String _district = widget.current.district;
  late final String _country = widget.current.country.isEmpty ? 'UG' : widget.current.country;
  late String _kinName = widget.current.nextOfKin.isEmpty ? '' : jStr(widget.current.nextOfKin.first['name']);
  late String _kinRel = widget.current.nextOfKin.isEmpty ? '' : jStr(widget.current.nextOfKin.first['relationship']);
  String _kinPhone = '';
  String _idType = 'NATIONAL_ID';
  String _idNumber = '';
  DateTime? _idExpiry;
  final Map<String, UploadFile> _docs = {};
  bool _busy = false;

  static const _docKinds = {'id_front': 'ID front', 'id_back': 'ID back', 'passport': 'Passport photo page'};

  Map<String, Map<String, dynamic>> _changes() {
    final cur = widget.current;
    final out = <String, Map<String, dynamic>>{};
    final contact = <String, dynamic>{
      if (_email.trim().isNotEmpty && _email.trim() != cur.email) 'email': _email.trim(),
      if (_phone.isNotEmpty) 'phone': e164(_phone),
    };
    if (contact.isNotEmpty) out[ProfileChangeKind.contact] = contact;
    if (_street.trim() != cur.street || _district.trim() != cur.district || (_country != cur.country && cur.country.isNotEmpty)) {
      out[ProfileChangeKind.address] = {'street': _street.trim(), 'district': _district.trim(), 'country': _country};
    }
    if (_kinPhone.isNotEmpty) {
      out[ProfileChangeKind.nextOfKin] = {'name': _kinName.trim(), 'relationship': _kinRel.trim(), 'phone': e164(_kinPhone)};
    }
    if (_idNumber.trim().isNotEmpty) {
      out[ProfileChangeKind.identification] = {
        'type': _idType,
        'number': _idNumber.trim().toUpperCase(),
        'country': cur.nationality.isEmpty ? 'UG' : cur.nationality,
        if (_idExpiry != null) 'expiry': isoDate(_idExpiry!),
      };
    }
    return out;
  }

  Widget _field(String label, String initial, ValueChanged<String> set, {String? Function(String)? validator, TextInputType? type, Key? key}) =>
      Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: TextFormField(
          key: key,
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
      title: 'Update my details',
      body: Form(
        key: _form,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          const SectionTitle('Contact'),
          _field('Email', _email, (v) => _email = v,
              type: TextInputType.emailAddress, validator: (v) => v.trim().isEmpty || looksLikeEmail(v) ? null : 'Check the email'),
          _field('New phone number (leave empty to keep ${widget.current.phone.isEmpty ? 'it' : widget.current.phone})', '',
              (v) => _phone = v.trim().isEmpty ? '' : (normalisePhone(v) ?? v),
              type: TextInputType.phone, validator: (v) => v.trim().isEmpty || normalisePhone(v) != null ? null : 'Enter a valid phone'),
          const SectionTitle('Address'),
          _field('Street / village / town', _street, (v) => _street = v,
              validator: (v) => v.trim().length >= 2 || (v.trim().isEmpty && widget.current.street.isEmpty) ? null : 'Enter your address'),
          _field('District / region', _district, (v) => _district = v,
              validator: (v) => v.trim().length >= 2 || (v.trim().isEmpty && widget.current.district.isEmpty) ? null : 'Enter your district'),
          const SectionTitle('Next of kin'),
          const Text('Enter the phone number to send a next-of-kin change.', style: TextStyle(fontSize: 12, color: PivoColors.muted)),
          const SizedBox(height: 8),
          _field('Name', _kinName, (v) => _kinName = v),
          _field('Relationship', _kinRel, (v) => _kinRel = v),
          _field('Phone', '', (v) => _kinPhone = v.trim().isEmpty ? '' : (normalisePhone(v) ?? v), type: TextInputType.phone,
              validator: (v) => v.trim().isEmpty || (normalisePhone(v) != null && _kinName.trim().length >= 2 && _kinRel.trim().length >= 2)
                  ? null
                  : 'Enter a valid phone, name and relationship'),
          const SectionTitle('Renewed identification (optional)'),
          DropdownButtonFormField<String>(
            initialValue: _idType,
            decoration: const InputDecoration(labelText: 'Document type'),
            items: [for (final e in IdTypes.labels.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
            onChanged: (v) => setState(() => _idType = v ?? _idType),
          ),
          const SizedBox(height: 12),
          _field('New document number', '', (v) => _idNumber = v,
              validator: (v) => v.trim().isEmpty ? null : IdTypes.validateNumber(_idType, v)),
          if (IdTypes.needsExpiry(_idType))
            NavTile(
              icon: Icons.event_rounded,
              title: _idExpiry == null ? 'Expiry date' : 'Expires ${fmtDate(_idExpiry)}',
              onTap: () async {
                final now = DateTime.now();
                final d = await showDatePicker(context: context, firstDate: now, lastDate: DateTime(now.year + 20), initialDate: now.add(const Duration(days: 365)));
                if (d != null) setState(() => _idExpiry = d);
              },
            ),
          for (final k in _docKinds.entries)
            NavTile(
              icon: _docs.containsKey(k.key) ? Icons.check_circle_rounded : Icons.add_a_photo_rounded,
              color: _docs.containsKey(k.key) ? PivoColors.deposit : PivoColors.accent,
              title: k.value,
              subtitle: _docs.containsKey(k.key) ? 'Ready to send' : 'Tap to add',
              onTap: () async {
                final f = await pickDocumentImage(context, name: k.key);
                if (f != null) setState(() => _docs[k.key] = f);
              },
            ),
          const SizedBox(height: 16),
          FilledButton(onPressed: _busy ? null : _submit, child: const Text('Send')),
        ]),
      ),
    );
  }

  Future<void> _submit() async {
    if (!_form.currentState!.validate()) return;
    final changes = _changes();
    if (changes.isEmpty && _docs.isEmpty) {
      showToast(context, 'Nothing has changed.', warn: true);
      return;
    }
    final api = context.read<AppState>().api;
    setState(() => _busy = true);
    var applied = 0, review = 0;
    final ok = await guard(context, () async {
      for (final e in changes.entries) {
        final r = await api.requestProfileChange(e.key, e.value);
        applied += r.applied.length;
        review += r.requests.length;
      }
      if (_docs.isNotEmpty) review += (await api.uploadProfileDocuments(_docs)).requests.length;
      return true;
    });
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok == true) {
      showToast(
          context,
          review > 0
              ? 'Sent. ${applied > 0 ? 'Some changes are saved; ' : ''}staff will review the rest.'
              : 'Your details are updated.');
      Navigator.pop(context, true);
    }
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
                  await state.verifyPin(pin);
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
