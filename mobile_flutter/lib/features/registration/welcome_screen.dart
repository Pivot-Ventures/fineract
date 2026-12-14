import 'package:flutter/material.dart';

import '../../brand/brand.dart';
import '../../screens/login_screen.dart';
import '../../theme.dart';
import '../../widgets/ui.dart';
import 'applicant_sign_in.dart';
import 'draft_store.dart';
import 'registration_flow.dart';

/// First screen on a device with nothing registered: join, resume an application, or set up
/// an existing membership with an activation code.
class WelcomeScreen extends StatefulWidget {
  const WelcomeScreen({super.key, this.store});
  final DraftStore? store;
  @override
  State<WelcomeScreen> createState() => _WelcomeScreenState();
}

class _WelcomeScreenState extends State<WelcomeScreen> {
  late final DraftStore _store = widget.store ?? DraftStore();
  RegistrationDraft? _draft;

  @override
  void initState() {
    super.initState();
    _refreshDraft();
  }

  Future<void> _refreshDraft() async {
    final d = await _store.load();
    if (mounted) setState(() => _draft = d?.applicationId == null ? null : d);
  }

  Future<void> _open(Widget w) async {
    await Navigator.of(context).push(MaterialPageRoute(builder: (_) => w));
    _refreshDraft();
  }

  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    final link = TextStyle(color: PivoColors.onDarkLink, fontWeight: FontWeight.w700);
    return Scaffold(
      backgroundColor: PivoColors.darkSurface,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const BrandHero(logoSize: 104),
                  const SizedBox(height: 36),
                  if (_draft != null) ...[
                    FilledButton.icon(
                      key: const Key('welcome-resume'),
                      style: FilledButton.styleFrom(
                        backgroundColor: PivoColors.highlight,
                        foregroundColor: Colors.black87,
                      ),
                      onPressed: () => _open(RegistrationFlow(store: _store, initialDraft: _draft)),
                      icon: const Icon(Icons.play_arrow_rounded),
                      label: const Text('Continue my application'),
                    ),
                    const SizedBox(height: 12),
                  ],
                  FilledButton(
                    key: const Key('welcome-register'),
                    style: FilledButton.styleFrom(
                      backgroundColor: PivoColors.secondary,
                      foregroundColor: PivoColors.darkSurface,
                    ),
                    onPressed: () async {
                      if (_draft != null) await _store.clear();
                      await _open(RegistrationFlow(store: _store));
                    },
                    child: Text(_draft != null ? 'Start a new application' : 'Become a member'),
                  ),
                  const SizedBox(height: 12),
                  OutlinedButton(
                    key: const Key('welcome-activate'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: Colors.white,
                      side: BorderSide(color: Colors.white.withValues(alpha: 0.5)),
                      minimumSize: const Size.fromHeight(48),
                    ),
                    onPressed: () => _open(const ActivationScreen(standalone: true)),
                    child: const Text('I am a member — set up this device'),
                  ),
                  const SizedBox(height: 6),
                  TextButton(
                    key: const Key('welcome-applicant-sign-in'),
                    style: TextButton.styleFrom(foregroundColor: Colors.white),
                    onPressed: () => _open(const ApplicantSignInScreen()),
                    child: const Text('I already applied — sign in', style: TextStyle(fontWeight: FontWeight.w700)),
                  ),
                  const SizedBox(height: 10),
                  Text(
                    'Already a member? You need an activation code from ${b.branchWord}.',
                    textAlign: TextAlign.center,
                    style: link.copyWith(fontWeight: FontWeight.w500, fontSize: 12),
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
