import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import '../../api/gateway_api.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../models/models.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/pin_pad.dart';
import '../../widgets/ui.dart';
import '../content/content_screens.dart';
import '../dashboard/dashboard_api.dart';
import '../documents/document_picker.dart';
import 'countries.dart';
import 'draft_store.dart';
import 'registration_api.dart';
import 'registration_models.dart';

/// Steps of self-registration, in order.
enum RegStep { contact, otp, personal, nextOfKin, community, documents, review, terms, pin }

extension on RegStep {
  String get title => switch (this) {
        RegStep.contact => 'Your contact',
        RegStep.otp => 'Verify',
        RegStep.personal => 'About you',
        RegStep.nextOfKin => 'Next of kin',
        RegStep.community => '${Brand.current.communityName} & referral',
        RegStep.documents => 'Identity documents',
        RegStep.review => 'Review',
        RegStep.terms => 'Terms',
        RegStep.pin => 'Choose a PIN',
      };
}

/// Weak PINs the app refuses before the gateway does.
bool isWeakPin(String pin) {
  if (pin.split('').toSet().length == 1) return true;
  const seq = '01234567890';
  const rev = '09876543210';
  return seq.contains(pin) || rev.contains(pin);
}

/// Normalise a phone to E.164 digits without '+': Ugandan numbers to 2567XXXXXXXX, others kept
/// if they look international (`+` country code and number). Null when invalid.
String? normalisePhone(String raw) {
  final t = raw.trim();
  final d = t.replaceAll(RegExp(r'\D'), '');
  if (t.startsWith('+') && !d.startsWith('256')) return d.length >= 8 && d.length <= 15 ? d : null;
  var u = d;
  if (u.startsWith('0') && u.length == 10) u = '256${u.substring(1)}';
  if (u.length == 9 && u.startsWith('7')) u = '256$u';
  return RegExp(r'^2567\d{8}$').hasMatch(u) ? u : null;
}

bool looksLikeEmail(String v) => RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$').hasMatch(v.trim());

/// Multi-step self-registration for individuals (scope 3.1), web and app.
class RegistrationFlow extends StatefulWidget {
  const RegistrationFlow({super.key, this.store, this.initialDraft, this.scheme});

  /// Injected in tests.
  final DraftStore? store;
  final RegistrationDraft? initialDraft;
  final SchemePublic? scheme;

  @override
  State<RegistrationFlow> createState() => RegistrationFlowState();
}

class RegistrationFlowState extends State<RegistrationFlow> {
  late final DraftStore _store = widget.store ?? DraftStore();
  late RegistrationDraft d = widget.initialDraft ?? RegistrationDraft();
  SchemePublic? _scheme;
  bool _busy = false;
  String? _error;

  RegStep get step => RegStep.values[d.step.clamp(0, RegStep.values.length - 1)];
  GatewayApi get _api => context.read<AppState>().api;

  @override
  void initState() {
    super.initState();
    _scheme = widget.scheme;
    if (_scheme == null) {
      SchemeCache.get(context.read<AppState>().api).then((s) {
        if (mounted) setState(() => _scheme = s);
      }).catchError((_) {});
    }
  }

  SchemePublic get scheme => _scheme ?? SchemePublic(const {});

  Future<void> _go(RegStep s) async {
    setState(() {
      d.step = s.index;
      _error = null;
    });
    await _store.save(d);
  }

  Future<void> _run(Future<void> Function() body) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await body();
    } on ApiException catch (e) {
      if (e.code == 'registration_expired' && d.applicationId != null && step.index > RegStep.otp.index) {
        // Registration token expired: verify the phone again, then continue where they were.
        _resumeAfterOtp = step;
        await _resendCode(silent: true);
        await _go(RegStep.otp);
        if (mounted) setState(() => _error = 'For your security, confirm your phone again to continue.');
      } else if (mounted) {
        setState(() => _error = e.message);
      }
    } catch (e) {
      if (mounted) setState(() => _error = '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  RegStep? _resumeAfterOtp;

  /// A new code for the same application (keeps the details and documents already sent).
  Future<void> _resendCode({bool silent = false}) async {
    final id = d.applicationId;
    if (id == null) {
      d.applicationId = await _api.registerStart(phone: e164(d.phone), email: d.email, channel: d.channel);
    } else {
      try {
        await _api.registerResend(id, channel: d.channel);
      } on ApiException catch (e) {
        // A code sent moments ago is still valid; anything else is shown to the applicant.
        if (e.code != 'resend_too_soon' || !silent) rethrow;
      }
    }
    await _store.save(d);
    if (!silent && mounted) showToast(context, 'We sent a new code.');
  }

  // ------------------------------------------------------------------ step actions

  Future<void> submitContact(String phone, String email, String channel) => _run(() async {
        d
          ..phone = phone
          ..email = email
          ..channel = channel
          ..details.phone = phone
          ..details.email = email.isEmpty ? d.details.email : email;
        d.applicationId = await _api.registerStart(phone: e164(phone), email: email, channel: channel);
        await _go(RegStep.otp);
      });

  Future<void> submitOtp(String code) => _run(() async {
        d.token = await _api.registerVerify(d.applicationId!, code);
        final next = _resumeAfterOtp ?? RegStep.personal;
        _resumeAfterOtp = null;
        await _go(next);
      });

  Future<void> _saveDetailsThen(RegStep next) => _run(() async {
        await _api.registerSaveDetails(d.applicationId!, d.token!, d.details);
        await _go(next);
      });

  Future<void> uploadDoc(String kind) async {
    final f = await pickDocumentImage(context, name: kind);
    if (f == null) return;
    await _run(() async {
      await _api.registerUploadDocument(d.applicationId!, d.token!, kind, f);
      d.uploaded.add(kind);
      await _store.save(d);
    });
  }

  Future<void> submitPin(String pin) => _run(() async {
        final state = context.read<AppState>();
        final res = await _api.registerSubmit(d.applicationId!, d.token!,
            termsVersion: scheme.termsVersion, pin: pin, deviceKey: state.api.deviceKey!, deviceName: AppState.deviceName);
        final appId = d.applicationId!;
        await _store.clear();
        await state.registrationSubmitted(
          applicationId: appId,
          status: jStr(res['status'], 'submitted'),
          memberNo: jStrOrNull(res['membershipNumber']),
          token: jStrOrNull(res['token']),
          firstName: d.details.firstName,
        );
        if (mounted) Navigator.of(context).popUntil((r) => r.isFirst);
      });

  Future<void> startOver() async {
    await _store.clear();
    setState(() => d = RegistrationDraft());
  }

  // ------------------------------------------------------------------ UI

  @override
  Widget build(BuildContext context) {
    final total = RegStep.values.length;
    return PopScope(
      canPop: step == RegStep.contact,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !_busy) _back();
      },
      child: Scaffold(
        appBar: AppBar(
          leading: IconButton(icon: const Icon(Icons.arrow_back_ios_new_rounded, size: 18), onPressed: _busy ? null : _back),
          title: Text('Join ${Brand.current.shortName}'),
          bottom: PreferredSize(
            preferredSize: const Size.fromHeight(30),
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('Step ${step.index + 1} of $total · ${step.title}',
                    key: const Key('reg-step-label'), style: const TextStyle(fontSize: 12, color: PivoColors.muted, fontWeight: FontWeight.w600)),
                const SizedBox(height: 6),
                LinearProgressIndicator(value: (step.index + 1) / total, minHeight: 4, borderRadius: BorderRadius.circular(4)),
              ]),
            ),
          ),
        ),
        body: SafeArea(
          child: MaxWidth(
            width: 640,
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 32),
              children: [
                if (_error != null)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: SoftBanner(icon: Icons.error_outline_rounded, label: _error!, color: PivoColors.withdraw, soft: PivoColors.withdrawSoft),
                  ),
                _stepBody(),
              ],
            ),
          ),
        ),
      ),
    );
  }

  void _back() {
    if (step == RegStep.contact) {
      Navigator.of(context).maybePop();
    } else if (step == RegStep.personal) {
      _go(RegStep.contact);
    } else {
      _go(RegStep.values[step.index - 1]);
    }
  }

  Widget _stepBody() => switch (step) {
        RegStep.contact => _ContactStep(draft: d, busy: _busy, onSubmit: submitContact),
        RegStep.otp => _OtpStep(draft: d, busy: _busy, onSubmit: submitOtp, onResend: () => _run(() => _resendCode()), onChange: () => _go(RegStep.contact)),
        RegStep.personal => _PersonalStep(
            draft: d,
            scheme: scheme,
            onNext: () async {
              await _store.save(d);
              await _go(RegStep.nextOfKin);
            }),
        RegStep.nextOfKin => _KinStep(draft: d, onNext: () => _go(RegStep.community)),
        RegStep.community => _CommunityStep(draft: d, scheme: scheme, busy: _busy, onNext: () => _saveDetailsThen(RegStep.documents)),
        RegStep.documents => _DocumentsStep(draft: d, busy: _busy, onPick: uploadDoc, onNext: () => _go(RegStep.review)),
        RegStep.review => _ReviewStep(draft: d, busy: _busy, onEdit: _go, onNext: () => _saveDetailsThen(RegStep.terms)),
        RegStep.terms => _TermsStep(scheme: scheme, onNext: () => _go(RegStep.pin)),
        RegStep.pin => _PinStep(busy: _busy, error: _error, onPin: submitPin),
      };
}

// ==================================================================== steps

class _ContactStep extends StatefulWidget {
  const _ContactStep({required this.draft, required this.busy, required this.onSubmit});
  final RegistrationDraft draft;
  final bool busy;
  final Future<void> Function(String phone, String email, String channel) onSubmit;
  @override
  State<_ContactStep> createState() => _ContactStepState();
}

class _ContactStepState extends State<_ContactStep> {
  final _form = GlobalKey<FormState>();
  late final _phone = TextEditingController(text: widget.draft.phone.isEmpty ? '' : '+${widget.draft.phone}');
  late final _email = TextEditingController(text: widget.draft.email);
  late String _channel = widget.draft.channel;

  @override
  Widget build(BuildContext context) {
    return Form(
      key: _form,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        PageHeader('Become a member', subtitle: 'Registration takes about 10 minutes. Have your ID or passport ready. ${Brand.current.tagline}'),
        const SizedBox(height: 16),
        TextFormField(
          key: const Key('reg-phone'),
          controller: _phone,
          keyboardType: TextInputType.phone,
          decoration: const InputDecoration(labelText: 'Mobile number', hintText: '0772 123456 or +44…'),
          validator: (v) => normalisePhone(v ?? '') == null ? 'Enter a valid mobile number' : null,
        ),
        const SizedBox(height: 12),
        TextFormField(
          key: const Key('reg-email'),
          controller: _email,
          keyboardType: TextInputType.emailAddress,
          decoration: InputDecoration(labelText: _channel == 'email' ? 'Email' : 'Email (optional)'),
          validator: (v) {
            final s = (v ?? '').trim();
            if (s.isEmpty) return _channel == 'email' ? 'Enter your email to receive the code' : null;
            return looksLikeEmail(s) ? null : 'Check the email address';
          },
        ),
        const SectionTitle('Send my code by'),
        SegmentedButton<String>(
          segments: const [
            ButtonSegment(value: 'sms', label: Text('SMS'), icon: Icon(Icons.sms_rounded)),
            ButtonSegment(value: 'email', label: Text('Email'), icon: Icon(Icons.email_rounded)),
          ],
          selected: {_channel},
          onSelectionChanged: (s) => setState(() => _channel = s.first),
        ),
        const SizedBox(height: 20),
        FilledButton(
          key: const Key('reg-next'),
          onPressed: widget.busy
              ? null
              : () {
                  if (!_form.currentState!.validate()) return;
                  widget.onSubmit(normalisePhone(_phone.text)!, _email.text.trim(), _channel);
                },
          child: widget.busy ? const _Spinner() : const Text('Send code'),
        ),
      ]),
    );
  }
}

class _OtpStep extends StatefulWidget {
  const _OtpStep({required this.draft, required this.busy, required this.onSubmit, required this.onResend, required this.onChange});
  final RegistrationDraft draft;
  final bool busy;
  final Future<void> Function(String code) onSubmit;
  final VoidCallback onResend;
  final VoidCallback onChange;
  @override
  State<_OtpStep> createState() => _OtpStepState();
}

class _OtpStepState extends State<_OtpStep> {
  final _code = TextEditingController();
  @override
  Widget build(BuildContext context) {
    final to = widget.draft.channel == 'email' ? widget.draft.email : '+${widget.draft.phone}';
    final demo = context.read<AppState>().demo;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      PageHeader('Enter the code', subtitle: 'We sent a 6-digit code to $to.${demo ? ' (Demo: use 123456.)' : ''}'),
      const SizedBox(height: 16),
      TextField(
        key: const Key('reg-otp'),
        controller: _code,
        autofocus: true,
        keyboardType: TextInputType.number,
        textAlign: TextAlign.center,
        style: const TextStyle(fontSize: 26, letterSpacing: 10, fontWeight: FontWeight.w800),
        inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(6)],
        onChanged: (v) {
          if (v.length == 6 && !widget.busy) widget.onSubmit(v);
        },
      ),
      const SizedBox(height: 16),
      FilledButton(
        key: const Key('reg-next'),
        onPressed: widget.busy || _code.text.length != 6 ? null : () => widget.onSubmit(_code.text),
        child: widget.busy ? const _Spinner() : const Text('Verify'),
      ),
      Row(mainAxisAlignment: MainAxisAlignment.center, children: [
        TextButton(onPressed: widget.busy ? null : widget.onResend, child: const Text('Send a new code')),
        TextButton(onPressed: widget.busy ? null : widget.onChange, child: const Text('Change number')),
      ]),
    ]);
  }
}

class _PersonalStep extends StatefulWidget {
  const _PersonalStep({required this.draft, required this.scheme, required this.onNext});
  final RegistrationDraft draft;
  final SchemePublic scheme;
  final Future<void> Function() onNext;
  @override
  State<_PersonalStep> createState() => _PersonalStepState();
}

class _PersonalStepState extends State<_PersonalStep> {
  final _form = GlobalKey<FormState>();
  PersonalDetails get p => widget.draft.details;

  int _age(DateTime dob) {
    final now = DateTime.now();
    var a = now.year - dob.year;
    if (now.month < dob.month || (now.month == dob.month && now.day < dob.day)) a--;
    return a;
  }

  void _setNationality(String iso) {
    setState(() {
      p.nationality = iso;
      final types = widget.scheme.idTypes(ugandan: p.ugandan);
      if (!types.contains(p.idType)) p.idType = types.first;
      p.idCountry = iso;
    });
  }

  @override
  Widget build(BuildContext context) {
    final types = widget.scheme.idTypes(ugandan: p.ugandan);
    if (!types.contains(p.idType)) p.idType = types.first;
    return Form(
      key: _form,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        const PageHeader('About you', subtitle: 'As written on your ID or passport.'),
        const SizedBox(height: 12),
        _text('First name', p.firstName, (v) => p.firstName = v, key: 'reg-first'),
        _text('Middle name (optional)', p.middleName, (v) => p.middleName = v, required: false),
        _text('Last name', p.lastName, (v) => p.lastName = v, key: 'reg-last'),
        FormField<DateTime>(
          initialValue: p.dateOfBirth,
          validator: (_) {
            if (p.dateOfBirth == null) return 'Choose your date of birth';
            if (_age(p.dateOfBirth!) < widget.scheme.minAgeYears) {
              return 'Members must be at least ${widget.scheme.minAgeYears}. Parents can open a child account after joining.';
            }
            return null;
          },
          builder: (f) => ListTile(
            key: const Key('reg-dob'),
            contentPadding: EdgeInsets.zero,
            title: const Text('Date of birth'),
            subtitle: Text(f.errorText ?? (p.dateOfBirth == null ? 'Choose' : fmtDate(p.dateOfBirth)),
                style: TextStyle(color: f.hasError ? PivoColors.withdraw : null)),
            trailing: const Icon(Icons.calendar_month_rounded),
            onTap: () async {
              final now = DateTime.now();
              final dt = await showDatePicker(
                context: context,
                firstDate: DateTime(1900),
                lastDate: now,
                initialDate: p.dateOfBirth ?? DateTime(now.year - 30),
                initialEntryMode: DatePickerEntryMode.input,
              );
              if (dt != null) {
                setState(() => p.dateOfBirth = dt);
                f.didChange(dt);
              }
            },
          ),
        ),
        DropdownButtonFormField<String>(
            isExpanded: true,
          initialValue: p.gender.isEmpty ? null : p.gender,
          decoration: const InputDecoration(labelText: 'Gender'),
          items: const [DropdownMenuItem(value: 'female', child: Text('Female')), DropdownMenuItem(value: 'male', child: Text('Male'))],
          onChanged: (v) => setState(() => p.gender = v!),
          validator: (v) => v == null ? 'Choose' : null,
        ),
        const SizedBox(height: 12),
        _CountryField(
          label: 'Nationality',
          value: p.nationality,
          onChanged: _setNationality,
          validator: (v) => widget.scheme.nationalityAllowed(v) ? null : 'The Scheme does not accept members of this nationality yet.',
        ),
        const SectionTitle('Identification'),
        DropdownButtonFormField<String>(
            isExpanded: true,
          key: ValueKey('idtype-${p.nationality}'),
          initialValue: p.idType,
          decoration: const InputDecoration(labelText: 'ID type'),
          items: [for (final t in types) DropdownMenuItem(value: t, child: Text(IdTypes.label(t)))],
          onChanged: (v) => setState(() => p.idType = v!),
        ),
        const SizedBox(height: 12),
        TextFormField(
          key: const Key('reg-idno'),
          initialValue: p.idNumber,
          textCapitalization: TextCapitalization.characters,
          decoration: InputDecoration(labelText: p.idType == 'NATIONAL_ID' ? 'NIN (national ID number)' : 'Document number'),
          onChanged: (v) => p.idNumber = v,
          validator: (v) => IdTypes.validateNumber(p.idType, v ?? ''),
        ),
        if (!p.ugandan || p.idType == 'PASSPORT') ...[
          const SizedBox(height: 12),
          _CountryField(label: 'Issuing country', value: p.idCountry, onChanged: (v) => setState(() => p.idCountry = v)),
        ],
        if (IdTypes.needsExpiry(p.idType))
          FormField<DateTime>(
            validator: (_) {
              if (p.idExpiry == null) return 'Enter the expiry date';
              return p.idExpiry!.isBefore(DateTime.now()) ? 'This document has expired' : null;
            },
            builder: (f) => ListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Expiry date'),
              subtitle: Text(f.errorText ?? (p.idExpiry == null ? 'Choose' : fmtDate(p.idExpiry)),
                  style: TextStyle(color: f.hasError ? PivoColors.withdraw : null)),
              trailing: const Icon(Icons.event_rounded),
              onTap: () async {
                final now = DateTime.now();
                final dt = await showDatePicker(context: context, firstDate: now, lastDate: DateTime(now.year + 20), initialDate: p.idExpiry ?? DateTime(now.year + 2));
                if (dt != null) {
                  setState(() => p.idExpiry = dt);
                  f.didChange(dt);
                }
              },
            ),
          ),
        const SectionTitle('Contact & address'),
        _text('Email', p.email, (v) => p.email = v, validator: (v) => looksLikeEmail(v) ? null : 'Enter a valid email', type: TextInputType.emailAddress),
        _text('Street / village', p.addressLine1, (v) => p.addressLine1 = v),
        _text('Town / city', p.city, (v) => p.city = v),
        _text(p.ugandan ? 'District' : 'Region / state', p.district, (v) => p.district = v, required: p.ugandan),
        _CountryField(label: 'Country of residence', value: p.country, onChanged: (v) => setState(() => p.country = v)),
        const SectionTitle('Membership category'),
        SegmentedButton<String>(
          segments: const [
            ButtonSegment(value: 'ordinary', label: Text('Ordinary')),
            ButtonSegment(value: 'founder', label: Text('Founder')),
          ],
          selected: {p.category},
          onSelectionChanged: (s) => setState(() => p.category = s.first),
        ),
        const SizedBox(height: 4),
        Text('Up to ${widget.scheme.maxSharesFor(p.category)} shares for this category. Founder status is confirmed by the Scheme.',
            style: const TextStyle(fontSize: 12, color: PivoColors.muted)),
        const SizedBox(height: 20),
        FilledButton(
          key: const Key('reg-next'),
          onPressed: () {
            if (_form.currentState!.validate()) widget.onNext();
          },
          child: const Text('Continue'),
        ),
      ]),
    );
  }

  Widget _text(String label, String initial, ValueChanged<String> onChanged,
      {bool required = true, String? Function(String)? validator, TextInputType? type, String? key}) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: TextFormField(
        key: key == null ? null : Key(key),
        initialValue: initial,
        keyboardType: type,
        textCapitalization: type == null ? TextCapitalization.words : TextCapitalization.none,
        decoration: InputDecoration(labelText: label),
        onChanged: onChanged,
        validator: (v) {
          final s = (v ?? '').trim();
          if (required && s.isEmpty) return 'Required';
          return validator == null || s.isEmpty ? null : validator(s);
        },
      ),
    );
  }
}

/// Country picker with search (249 entries).
class _CountryField extends StatelessWidget {
  const _CountryField({required this.label, required this.value, required this.onChanged, this.validator});
  final String label;
  final String value;
  final ValueChanged<String> onChanged;
  final String? Function(String)? validator;

  @override
  Widget build(BuildContext context) {
    return FormField<String>(
      initialValue: value,
      validator: (_) => validator?.call(value),
      builder: (f) => Padding(
        padding: const EdgeInsets.only(bottom: 12),
        child: InkWell(
          onTap: () async {
            final v = await showDialog<String>(context: context, builder: (_) => const _CountrySearch());
            if (v != null) {
              onChanged(v);
              f.didChange(v);
            }
          },
          child: InputDecorator(
            decoration: InputDecoration(labelText: label, errorText: f.errorText, suffixIcon: const Icon(Icons.arrow_drop_down)),
            child: Text(countryName(value)),
          ),
        ),
      ),
    );
  }
}

class _CountrySearch extends StatefulWidget {
  const _CountrySearch();
  @override
  State<_CountrySearch> createState() => _CountrySearchState();
}

class _CountrySearchState extends State<_CountrySearch> {
  String _q = '';
  @override
  Widget build(BuildContext context) {
    final list = kCountries.entries.where((e) => _q.isEmpty || e.value.toLowerCase().contains(_q) || e.key.toLowerCase() == _q).toList();
    return Dialog(
      child: SizedBox(
        width: 420,
        height: 520,
        child: Column(children: [
          Padding(
            padding: const EdgeInsets.all(12),
            child: TextField(
              autofocus: true,
              decoration: const InputDecoration(prefixIcon: Icon(Icons.search), hintText: 'Search country'),
              onChanged: (v) => setState(() => _q = v.trim().toLowerCase()),
            ),
          ),
          Expanded(
            child: ListView.builder(
              itemCount: list.length,
              itemBuilder: (_, i) => ListTile(title: Text(list[i].value), trailing: Text(list[i].key), onTap: () => Navigator.pop(context, list[i].key)),
            ),
          ),
        ]),
      ),
    );
  }
}

class _KinStep extends StatefulWidget {
  const _KinStep({required this.draft, required this.onNext});
  final RegistrationDraft draft;
  final VoidCallback onNext;
  @override
  State<_KinStep> createState() => _KinStepState();
}

class _KinStepState extends State<_KinStep> {
  final _form = GlobalKey<FormState>();
  static const _relationships = ['Spouse', 'Parent', 'Child', 'Sibling', 'Relative', 'Friend', 'Other'];
  @override
  Widget build(BuildContext context) {
    final p = widget.draft.details;
    return Form(
      key: _form,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        const PageHeader('Next of kin', subtitle: 'Someone we can contact, and who is recorded for your savings and shares.'),
        const SizedBox(height: 12),
        TextFormField(
          key: const Key('reg-kin-name'),
          initialValue: p.kinName,
          textCapitalization: TextCapitalization.words,
          decoration: const InputDecoration(labelText: 'Full name'),
          onChanged: (v) => p.kinName = v,
          validator: (v) => (v ?? '').trim().length < 3 ? 'Enter their full name' : null,
        ),
        const SizedBox(height: 12),
        DropdownButtonFormField<String>(
            isExpanded: true,
          key: const Key('reg-kin-rel'),
          initialValue: _relationships.contains(p.kinRelationship) ? p.kinRelationship : null,
          decoration: const InputDecoration(labelText: 'Relationship to you'),
          items: [for (final r in _relationships) DropdownMenuItem(value: r, child: Text(r))],
          onChanged: (v) => p.kinRelationship = v!,
          validator: (v) => v == null ? 'Choose' : null,
        ),
        const SizedBox(height: 12),
        TextFormField(
          key: const Key('reg-kin-phone'),
          initialValue: p.kinPhone.isEmpty ? '' : '+${p.kinPhone}',
          keyboardType: TextInputType.phone,
          decoration: const InputDecoration(labelText: 'Their phone number'),
          onChanged: (v) => p.kinPhone = normalisePhone(v) ?? '',
          validator: (v) {
            final n = normalisePhone(v ?? '');
            if (n == null) return 'Enter a valid phone number';
            return n == widget.draft.phone ? 'Use someone else\'s number' : null;
          },
        ),
        const SizedBox(height: 20),
        FilledButton(
          key: const Key('reg-next'),
          onPressed: () {
            if (_form.currentState!.validate()) widget.onNext();
          },
          child: const Text('Continue'),
        ),
      ]),
    );
  }
}

class _CommunityStep extends StatefulWidget {
  const _CommunityStep({required this.draft, required this.scheme, required this.busy, required this.onNext});
  final RegistrationDraft draft;
  final SchemePublic scheme;
  final bool busy;
  final VoidCallback onNext;
  @override
  State<_CommunityStep> createState() => _CommunityStepState();
}

class _CommunityStepState extends State<_CommunityStep> {
  final _form = GlobalKey<FormState>();
  @override
  Widget build(BuildContext context) {
    final p = widget.draft.details;
    final community = Brand.current.communityName;
    final required = widget.scheme.requirePhanerooMembership;
    return Form(
      key: _form,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        PageHeader('$community membership', subtitle: required ? 'Membership of $community is required to join.' : 'Optional, but helps us verify your eligibility.'),
        const SizedBox(height: 12),
        TextFormField(
          initialValue: p.phanerooMemberNo,
          decoration: InputDecoration(labelText: '$community membership number${required ? '' : ' (optional)'}'),
          onChanged: (v) => p.phanerooMemberNo = v,
          validator: (v) => required && (v ?? '').trim().isEmpty ? 'Required' : null,
        ),
        const SizedBox(height: 12),
        TextFormField(
          initialValue: p.phanerooBranch,
          textCapitalization: TextCapitalization.words,
          decoration: InputDecoration(labelText: '$community branch / fellowship (optional)'),
          onChanged: (v) => p.phanerooBranch = v,
        ),
        const SectionTitle('How did you hear about us?'),
        DropdownButtonFormField<String>(
            isExpanded: true,
          key: const Key('reg-referral'),
          initialValue: referralSources.containsKey(p.referralSource) ? p.referralSource : null,
          decoration: const InputDecoration(labelText: 'Referral source'),
          items: [for (final e in referralSources.entries) DropdownMenuItem(value: e.key, child: Text(e.value))],
          onChanged: (v) => setState(() => p.referralSource = v!),
          validator: (v) => v == null ? 'Choose one' : null,
        ),
        const SizedBox(height: 20),
        FilledButton(
          key: const Key('reg-next'),
          onPressed: widget.busy
              ? null
              : () {
                  if (_form.currentState!.validate()) widget.onNext();
                },
          child: widget.busy ? const _Spinner() : const Text('Save and continue'),
        ),
      ]),
    );
  }
}

class _DocumentsStep extends StatelessWidget {
  const _DocumentsStep({required this.draft, required this.busy, required this.onPick, required this.onNext});
  final RegistrationDraft draft;
  final bool busy;
  final Future<void> Function(String kind) onPick;
  final VoidCallback onNext;

  @override
  Widget build(BuildContext context) {
    final kinds = IdTypes.requiredDocs(draft.details.idType);
    final done = kinds.every(draft.uploaded.contains);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      PageHeader('Upload your documents',
          subtitle: 'Clear photos, all four corners visible, no glare. Each file is compressed to 5 MB or less before upload.'),
      const SizedBox(height: 12),
      for (final k in kinds)
        NavTile(
          key: Key('doc-$k'),
          icon: draft.uploaded.contains(k) ? Icons.check_circle_rounded : Icons.add_a_photo_rounded,
          color: draft.uploaded.contains(k) ? PivoColors.deposit : PivoColors.accent,
          title: documentKindLabels[k] ?? k,
          subtitle: draft.uploaded.contains(k) ? 'Uploaded · tap to replace' : 'Tap to add',
          onTap: busy ? null : () => onPick(k),
        ),
      if (busy) const Padding(padding: EdgeInsets.all(8), child: LinearProgressIndicator()),
      const SizedBox(height: 16),
      FilledButton(key: const Key('reg-next'), onPressed: done && !busy ? onNext : null, child: const Text('Continue')),
    ]);
  }
}

class _ReviewStep extends StatelessWidget {
  const _ReviewStep({required this.draft, required this.busy, required this.onEdit, required this.onNext});
  final RegistrationDraft draft;
  final bool busy;
  final void Function(RegStep) onEdit;
  final VoidCallback onNext;

  @override
  Widget build(BuildContext context) {
    final p = draft.details;
    Widget section(String title, RegStep step, List<Widget> rows) => Panel(
          padding: const EdgeInsets.fromLTRB(16, 8, 8, 12),
          child: Column(children: [
            Row(children: [
              Expanded(child: Text(title, style: const TextStyle(fontWeight: FontWeight.w800))),
              TextButton(onPressed: () => onEdit(step), child: const Text('Edit')),
            ]),
            ...rows,
          ]),
        );
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      const PageHeader('Check your details', subtitle: 'Make sure everything matches your ID.'),
      const SizedBox(height: 12),
      section('Personal', RegStep.personal, [
        InfoRow('Name', p.fullName),
        InfoRow('Date of birth', fmtDate(p.dateOfBirth)),
        InfoRow('Gender', p.gender.isEmpty ? '' : p.gender[0].toUpperCase() + p.gender.substring(1)),
        InfoRow('Nationality', countryName(p.nationality)),
        InfoRow('ID', '${IdTypes.label(p.idType)} · ${p.idNumber.toUpperCase()}'),
        if (p.idExpiry != null) InfoRow('Expires', fmtDate(p.idExpiry)),
        InfoRow('Phone', '+${p.phone}'),
        InfoRow('Email', p.email),
        InfoRow('Address', [p.addressLine1, p.city, p.district, countryName(p.country)].where((s) => s.isNotEmpty).join(', ')),
        InfoRow('Category', p.category == 'founder' ? 'Founder' : 'Ordinary'),
      ]),
      const SizedBox(height: 8),
      section('Next of kin', RegStep.nextOfKin, [
        InfoRow('Name', p.kinName),
        InfoRow('Relationship', p.kinRelationship),
        InfoRow('Phone', p.kinPhone.isEmpty ? '—' : '+${p.kinPhone}'),
      ]),
      const SizedBox(height: 8),
      section(Brand.current.communityName, RegStep.community, [
        InfoRow('Membership no.', p.phanerooMemberNo.isEmpty ? '—' : p.phanerooMemberNo),
        InfoRow('Branch', p.phanerooBranch.isEmpty ? '—' : p.phanerooBranch),
        InfoRow('Heard about us', referralSources[p.referralSource] ?? '—'),
      ]),
      const SizedBox(height: 8),
      section('Documents', RegStep.documents, [
        for (final k in draft.uploaded) InfoRow(documentKindLabels[k] ?? k, 'Uploaded'),
      ]),
      const SizedBox(height: 16),
      FilledButton(key: const Key('reg-next'), onPressed: busy ? null : onNext, child: busy ? const _Spinner() : const Text('Looks right')),
    ]);
  }
}

class _TermsStep extends StatefulWidget {
  const _TermsStep({required this.scheme, required this.onNext});
  final SchemePublic scheme;
  final VoidCallback onNext;
  @override
  State<_TermsStep> createState() => _TermsStepState();
}

class _TermsStepState extends State<_TermsStep> {
  bool _rules = false, _privacy = false, _terms = false;

  Widget _check(String key, bool value, ValueChanged<bool> onChanged, String label, String? url) => CheckboxListTile(
        key: Key(key),
        contentPadding: EdgeInsets.zero,
        controlAffinity: ListTileControlAffinity.leading,
        value: value,
        onChanged: (v) => setState(() => onChanged(v ?? false)),
        title: Text(label),
        subtitle: url == null
            ? null
            : Align(
                alignment: Alignment.centerLeft,
                child: TextButton(
                  style: TextButton.styleFrom(padding: EdgeInsets.zero),
                  onPressed: () => openExternal(context, url),
                  child: const Text('Read it'),
                ),
              ),
      );

  @override
  Widget build(BuildContext context) {
    final s = widget.scheme;
    final all = _rules && _privacy && _terms;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      const PageHeader('Rules and terms', subtitle: 'Please read and accept to continue.'),
      const SizedBox(height: 12),
      Panel(
        color: PivoColors.accent50,
        child: Column(children: [
          InfoRow('Joining fee (once)', fmtMoney(s.joiningFee)),
          InfoRow('Annual subscription', fmtMoney(s.annualSubscription)),
          InfoRow('Share price', '${fmtMoney(s.shareUnitPrice)} · minimum ${s.minSharesForMembership}'),
          InfoRow('Monthly savings minimum', fmtMoney(s.monthlySavingsMinimum)),
        ]),
      ),
      const SizedBox(height: 8),
      _check('accept-rules', _rules, (v) => _rules = v, 'I accept the Scheme rules', s.rulesUrl),
      _check('accept-privacy', _privacy, (v) => _privacy = v, 'I accept the privacy policy and consent to processing of my personal data', s.privacyUrl),
      _check('accept-terms', _terms, (v) => _terms = v, 'I accept the membership terms', s.membershipTermsUrl),
      Text('Terms version ${s.termsVersion}', style: const TextStyle(fontSize: 11, color: PivoColors.muted)),
      const SizedBox(height: 16),
      FilledButton(key: const Key('reg-next'), onPressed: all ? widget.onNext : null, child: const Text('I agree')),
    ]);
  }
}

class _PinStep extends StatefulWidget {
  const _PinStep({required this.busy, required this.error, required this.onPin});
  final bool busy;
  final String? error;
  final Future<void> Function(String pin) onPin;
  @override
  State<_PinStep> createState() => _PinStepState();
}

class _PinStepState extends State<_PinStep> {
  String? _first;
  String? _localError;
  int _round = 0;

  @override
  Widget build(BuildContext context) {
    final confirming = _first != null;
    return Column(children: [
      PageHeader(confirming ? 'Confirm your PIN' : 'Choose a 4-digit PIN',
          subtitle: 'You will use it to sign in and to approve payments. Never share it — staff will never ask for it.'),
      const SizedBox(height: 20),
      PinPad(
        key: ValueKey('pin-$_round-$confirming'),
        busy: widget.busy,
        error: _localError ?? widget.error,
        onComplete: (pin) async {
          if (!confirming) {
            if (isWeakPin(pin)) {
              setState(() {
                _localError = 'That PIN is too easy to guess. Avoid repeated or consecutive digits.';
                _round++;
              });
              return;
            }
            setState(() {
              _first = pin;
              _localError = null;
            });
            return;
          }
          if (pin != _first) {
            setState(() {
              _first = null;
              _localError = 'The PINs did not match. Choose your PIN again.';
              _round++;
            });
            return;
          }
          setState(() => _localError = null);
          await widget.onPin(pin);
          if (mounted) {
            setState(() {
              _first = null;
              _round++;
            });
          }
        },
      ),
    ]);
  }
}

class _Spinner extends StatelessWidget {
  const _Spinner();
  @override
  Widget build(BuildContext context) =>
      const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white));
}

