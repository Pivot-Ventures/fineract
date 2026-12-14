import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../../api/gateway_api.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/pin_pad.dart';
import '../../widgets/ui.dart';

/// "I already applied": sign in with the mobile number and PIN chosen at registration, on the
/// phone used to apply. Members with an activation code use "set up this device" instead.
class ApplicantSignInScreen extends StatefulWidget {
  const ApplicantSignInScreen({super.key});
  @override
  State<ApplicantSignInScreen> createState() => _ApplicantSignInScreenState();
}

class _ApplicantSignInScreenState extends State<ApplicantSignInScreen> {
  final _phone = TextEditingController();
  final _formKey = GlobalKey<FormState>();
  bool _askPin = false;
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _phone.dispose();
    super.dispose();
  }

  Future<void> _onPin(String pin) async {
    final state = context.read<AppState>();
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await state.signInApplicant(phone: _phone.text.trim(), pin: pin);
      if (mounted) Navigator.of(context).popUntil((r) => r.isFirst);
    } on ApiException catch (e) {
      HapticFeedback.heavyImpact();
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = e.message;
        // Unknown number or another phone: go back to the number so it can be corrected.
        if (e.code == 'not_registered' || e.code == 'device_not_registered') _askPin = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: PivoColors.darkSurface,
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        foregroundColor: Colors.white,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back_ios_new_rounded, size: 18),
          onPressed: _busy ? null : () => _askPin ? setState(() => _askPin = false) : Navigator.of(context).maybePop(),
        ),
      ),
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(24, 0, 24, 24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const BrandHero(logoSize: 64, showTagline: false),
                  const SizedBox(height: 14),
                  Text('Sign in to my application', textAlign: TextAlign.center, style: darkHeadline(24)),
                  const SizedBox(height: 6),
                  Text(
                    _askPin
                        ? 'Enter the PIN you chose when you applied.'
                        : 'Use the mobile number and PIN from your application, on the phone you applied with.',
                    textAlign: TextAlign.center,
                    style: TextStyle(color: Colors.white.withValues(alpha: 0.75), height: 1.4),
                  ),
                  const SizedBox(height: 24),
                  if (_askPin)
                    PinPad(onComplete: _onPin, dark: true, busy: _busy, error: _error)
                  else
                    Form(
                      key: _formKey,
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          TextFormField(
                            key: const Key('applicant-phone'),
                            controller: _phone,
                            keyboardType: TextInputType.phone,
                            inputFormatters: [
                              FilteringTextInputFormatter.allow(RegExp(r'[\d +]')),
                              LengthLimitingTextInputFormatter(16),
                            ],
                            decoration: const InputDecoration(labelText: 'Mobile number', hintText: 'e.g. 0772 123456'),
                            validator: (v) =>
                                (v ?? '').replaceAll(RegExp(r'\D'), '').length < 9 ? 'Enter your mobile number' : null,
                          ),
                          if (_error != null) ...[
                            const SizedBox(height: 10),
                            Text(
                              _error!,
                              textAlign: TextAlign.center,
                              style: const TextStyle(color: Color(0xFFFFB4AB)),
                            ),
                          ],
                          const SizedBox(height: 16),
                          FilledButton(
                            key: const Key('applicant-continue'),
                            style: FilledButton.styleFrom(
                              backgroundColor: PivoColors.secondary,
                              foregroundColor: PivoColors.darkSurface,
                            ),
                            onPressed: () {
                              if (!_formKey.currentState!.validate()) return;
                              FocusScope.of(context).unfocus();
                              setState(() {
                                _error = null;
                                _askPin = true;
                              });
                            },
                            child: const Text('Continue'),
                          ),
                          const SizedBox(height: 16),
                          Text(
                            'New phone, or forgot your PIN? Contact the Scheme office.',
                            textAlign: TextAlign.center,
                            style: TextStyle(color: PivoColors.onDarkLink, fontSize: 12.5),
                          ),
                        ],
                      ),
                    ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
