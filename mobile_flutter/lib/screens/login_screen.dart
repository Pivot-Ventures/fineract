import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import '../api/gateway_api.dart';
import '../brand/brand.dart';
import '../state/app_state.dart';
import '../theme.dart';
import '../widgets/common.dart';
import '../widgets/pin_pad.dart';
import '../widgets/ui.dart';

/// PIN unlock for a phone that is already registered.
class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});
  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    // Offer the biometric prompt straight away when it is set up (not after an auto-lock message).
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final s = context.read<AppState>();
      if (s.biometricEnabled && s.lockReason == null) _biometric();
    });
  }

  Future<void> _biometric() async {
    final state = context.read<AppState>();
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await state.unlockWithBiometrics();
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.suspended ? null : e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// After the first PIN sign-in on a device with biometrics, offer to turn them on.
  static Future<void> offerBiometrics(BuildContext context, AppState state, String pin) async {
    if (!await state.shouldOfferBiometrics() || !context.mounted) return;
    final yes = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Sign in with biometrics?'),
        content: const Text('Use your fingerprint or face to sign in on this phone. You will still need your PIN '
            'to approve payments.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Not now')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Turn on')),
        ],
      ),
    );
    if (yes == true) {
      await state.enableBiometrics(pin);
    } else if (yes == false) {
      await state.declineBiometrics();
    }
  }

  Future<void> _unlock(String pin) async {
    final state = context.read<AppState>();
    final nav = Navigator.of(context);
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await state.unlock(pin);
      final ctx = nav.context;
      if (ctx.mounted) await offerBiometrics(ctx, state, pin);
    } on ApiException catch (e) {
      HapticFeedback.heavyImpact();
      if (e.code == 'device_not_registered' || e.code == 'not_registered') {
        await state.forgetDevice();
        if (mounted) showToast(context, e.message, error: true);
        return;
      }
      // Suspension is shown as a notice above the PIN pad, not as a PIN error.
      if (mounted) setState(() => _error = e.suspended ? null : e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _forgotPin() async {
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Forgot your PIN?'),
        content: Text(
          'For your security, PINs can only be reset at ${Brand.current.branchWord}. Bring your ID; '
          'staff will give you a new activation code to set a new PIN on this device.',
        ),
        actions: [FilledButton(onPressed: () => Navigator.pop(ctx), child: const Text('OK'))],
      ),
    );
  }

  Future<void> _notYou() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Use a different account?'),
        content: Text('This removes the saved membership from this device. '
            'You will need an activation code from ${Brand.current.branchWord} to sign in again.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Continue')),
        ],
      ),
    );
    if (ok == true && mounted) await context.read<AppState>().forgetDevice();
  }

  @override
  Widget build(BuildContext context) {
    final state = context.watch<AppState>();
    final name = (state.firstName ?? '').isEmpty ? 'back' : state.firstName!;
    return Scaffold(
      backgroundColor: PivoColors.accent900,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 16),
            child: Column(
              children: [
                const _Brand(),
                const SizedBox(height: 28),
                Text('Welcome $name',
                    style: const TextStyle(color: Colors.white, fontSize: 24, fontWeight: FontWeight.w700)),
                const SizedBox(height: 6),
                Text(
                    state.memberNo != null
                        ? 'Member ${state.memberNo} · Enter your PIN'
                        : 'Application ${state.applicationId ?? ''} · Enter your PIN',
                    style: TextStyle(color: Colors.white.withValues(alpha: 0.7))),
                if (state.suspended) ...[
                  const SizedBox(height: 14),
                  const SuspendedNotice(),
                ] else if (state.lockReason != null && _error == null) ...[
                  const SizedBox(height: 10),
                  Text(state.lockReason!,
                      textAlign: TextAlign.center,
                      style: TextStyle(color: Colors.white.withValues(alpha: 0.6), fontSize: 12)),
                ],
                const SizedBox(height: 24),
                PinPad(onComplete: _unlock, dark: true, busy: _busy, error: _error),
                if (state.biometricEnabled)
                  TextButton.icon(
                    key: const Key('biometric-unlock'),
                    onPressed: _busy ? null : _biometric,
                    icon: Icon(Icons.fingerprint_rounded, color: PivoColors.onDarkLink),
                    label: Text('Use biometrics', style: TextStyle(color: PivoColors.onDarkLink)),
                  ),
                const SizedBox(height: 8),
                Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    TextButton(
                      onPressed: _forgotPin,
                      child: Text('Forgot PIN?', style: TextStyle(color: PivoColors.onDarkLink)),
                    ),
                    const Text('·', style: TextStyle(color: Colors.white38)),
                    TextButton(
                      onPressed: _notYou,
                      child: Text('Not you?', style: TextStyle(color: PivoColors.onDarkLink)),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// First-time setup: member number + activation code from the branch, then a new PIN (twice).
class ActivationScreen extends StatefulWidget {
  const ActivationScreen({super.key, this.standalone = false});

  /// Pushed from the welcome screen (shows a back button; closes itself after activation).
  final bool standalone;
  @override
  State<ActivationScreen> createState() => _ActivationScreenState();
}

enum _ActStep { details, pin, confirmPin }

class _ActivationScreenState extends State<ActivationScreen> {
  final _member = TextEditingController();
  final _code = TextEditingController();
  final _formKey = GlobalKey<FormState>();
  _ActStep _step = _ActStep.details;
  String _firstPin = '';
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _member.dispose();
    _code.dispose();
    super.dispose();
  }

  static bool _weak(String pin) {
    if (pin.split('').toSet().length == 1) return true;
    const seq = '01234567890';
    const rev = '09876543210';
    return seq.contains(pin) || rev.contains(pin);
  }

  Future<void> _onPin(String pin) async {
    if (_step == _ActStep.pin) {
      if (_weak(pin)) {
        HapticFeedback.heavyImpact();
        setState(() => _error = 'That PIN is too easy to guess. Avoid repeated or consecutive digits.');
        return;
      }
      setState(() {
        _firstPin = pin;
        _error = null;
        _step = _ActStep.confirmPin;
      });
      return;
    }
    if (pin != _firstPin) {
      HapticFeedback.heavyImpact();
      setState(() {
        _error = 'The PINs did not match. Choose your PIN again.';
        _step = _ActStep.pin;
      });
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    final nav = Navigator.of(context);
    try {
      await context.read<AppState>().activate(
            memberNo: _member.text.trim(),
            code: _code.text.replaceAll(RegExp(r'\D'), ''),
            pin: pin,
          );
      if (widget.standalone) nav.popUntil((r) => r.isFirst);
    } on ApiException catch (e) {
      HapticFeedback.heavyImpact();
      if (!mounted) return;
      setState(() {
        _busy = false;
        _error = e.message;
        // A PIN problem keeps the member on the PIN step; anything else goes back to the details.
        _step = e.code == 'weak_pin' ? _ActStep.pin : _ActStep.details;
      });
      if (_step == _ActStep.details) showToast(context, e.message, error: true);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: PivoColors.accent900,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: _step == _ActStep.details ? _details() : _pinStep(),
            ),
          ),
        ),
      ),
    );
  }

  Widget _details() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (widget.standalone)
          Align(
            alignment: Alignment.centerLeft,
            child: IconButton(
              onPressed: () => Navigator.of(context).maybePop(),
              icon: const Icon(Icons.arrow_back_ios_new_rounded, color: Colors.white, size: 18),
            ),
          ),
        const _Brand(),
        const SizedBox(height: 10),
        const Text('Set up this device',
            style: TextStyle(color: Colors.white, fontSize: 26, fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        Text(
          Brand.current.tagline,
          style: TextStyle(color: Colors.white.withValues(alpha: 0.7), height: 1.4),
        ),
        const SizedBox(height: 24),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Form(
              key: _formKey,
              autovalidateMode: AutovalidateMode.onUserInteraction,
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  TextFormField(
                    controller: _member,
                    decoration: const InputDecoration(labelText: 'Member number', hintText: 'e.g. 000000123'),
                    keyboardType: TextInputType.number,
                    inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(12)],
                    validator: (v) => (v == null || v.trim().isEmpty) ? 'Enter your member number' : null,
                  ),
                  const SizedBox(height: 12),
                  TextFormField(
                    controller: _code,
                    decoration: const InputDecoration(
                      labelText: 'Activation code',
                      hintText: '8 digits from your branch',
                    ),
                    keyboardType: TextInputType.number,
                    inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[\d ]')), LengthLimitingTextInputFormatter(9)],
                    validator: (v) =>
                        (v ?? '').replaceAll(RegExp(r'\D'), '').length != 8 ? 'Enter the 8-digit code' : null,
                  ),
                  const SizedBox(height: 20),
                  FilledButton(
                    onPressed: () {
                      if (!_formKey.currentState!.validate()) return;
                      FocusScope.of(context).unfocus();
                      setState(() {
                        _error = null;
                        _step = _ActStep.pin;
                      });
                    },
                    child: const Text('Continue'),
                  ),
                ],
              ),
            ),
          ),
        ),
        const SizedBox(height: 16),
        Text(
          'No activation code? Visit ${Brand.current.branchWord} with your ID. '
          'Staff will never ask for your PIN.',
          textAlign: TextAlign.center,
          style: TextStyle(color: Colors.white.withValues(alpha: 0.6), fontSize: 12, height: 1.4),
        ),
      ],
    );
  }

  Widget _pinStep() {
    final confirming = _step == _ActStep.confirmPin;
    return Column(
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: IconButton(
            onPressed: _busy ? null : () => setState(() => _step = _ActStep.details),
            icon: const Icon(Icons.arrow_back_ios_new_rounded, color: Colors.white, size: 18),
          ),
        ),
        Text(confirming ? 'Confirm your PIN' : 'Create a 4-digit PIN',
            style: const TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        Text(
          confirming ? 'Enter the same PIN again.' : 'You will use it to sign in and to approve every payment.',
          textAlign: TextAlign.center,
          style: TextStyle(color: Colors.white.withValues(alpha: 0.7)),
        ),
        const SizedBox(height: 24),
        PinPad(key: ValueKey(_step), onComplete: _onPin, dark: true, busy: _busy, error: _error),
      ],
    );
  }
}

class _Brand extends StatelessWidget {
  const _Brand();
  @override
  Widget build(BuildContext context) {
    return Column(children: [
      const BrandLogo(size: 56),
      const SizedBox(height: 10),
      Text(Brand.current.wordmark,
          textAlign: TextAlign.center,
          style: TextStyle(color: PivoColors.onDarkLink, fontWeight: FontWeight.w800, letterSpacing: 2, fontSize: 13)),
    ]);
  }
}

/// Shown on the PIN screen when the gateway answered 423 `suspended`.
class SuspendedNotice extends StatelessWidget {
  const SuspendedNotice({super.key});
  @override
  Widget build(BuildContext context) {
    return Container(
      key: const Key('suspended-notice'),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: PivoColors.highlight.withValues(alpha: 0.6)),
      ),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(Icons.pause_circle_filled_rounded, color: PivoColors.highlight),
        const SizedBox(width: 10),
        const Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('Membership suspended',
                style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 15)),
            SizedBox(height: 4),
            Text(
              'Your membership is suspended, so you cannot sign in or make payments. '
              'Please contact the Scheme office.',
              style: TextStyle(color: Colors.white70, height: 1.35),
            ),
          ]),
        ),
      ]),
    );
  }
}
