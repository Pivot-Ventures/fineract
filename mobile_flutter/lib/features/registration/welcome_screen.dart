import 'package:flutter/material.dart';

import '../../brand/brand.dart';
import '../../screens/login_screen.dart';
import '../../theme.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import '../../screens/portal_shell.dart';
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

  /// Members (activation code from the office) and applicants (number + PIN) sign in differently.
  Future<void> _chooseSignIn() async {
    final b = Brand.current;
    final choice = await showModalBottomSheet<String>(
      context: context,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const PageHeader('Sign in'),
              const SizedBox(height: 10),
              NavTile(
                key: const Key('welcome-activate'),
                icon: Icons.verified_user_rounded,
                title: 'I am a member',
                subtitle: 'Set up this phone with the activation code from ${b.branchWord}',
                onTap: () => Navigator.pop(ctx, 'member'),
              ),
              NavTile(
                key: const Key('welcome-applicant-sign-in'),
                icon: Icons.hourglass_top_rounded,
                title: 'I already applied',
                subtitle: 'Check my application with my mobile number and PIN',
                onTap: () => Navigator.pop(ctx, 'applicant'),
              ),
            ],
          ),
        ),
      ),
    );
    if (!mounted || choice == null) return;
    await _open(choice == 'member' ? const ActivationScreen(standalone: true) : const ApplicantSignInScreen());
  }

  @override
  Widget build(BuildContext context) {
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
                  // On the wide portal the brand panel beside this already carries the tagline.
                  BrandHero(logoSize: 104, showTagline: !isPortalWidth(context)),
                  const SizedBox(height: 36),
                  if (_draft != null) ...[
                    Material(
                      color: Colors.white.withValues(alpha: 0.08),
                      borderRadius: BorderRadius.circular(16),
                      child: InkWell(
                        key: const Key('welcome-resume'),
                        borderRadius: BorderRadius.circular(16),
                        onTap: () => _open(RegistrationFlow(store: _store, initialDraft: _draft)),
                        child: Padding(
                          padding: const EdgeInsets.fromLTRB(14, 12, 10, 12),
                          child: Row(
                            children: [
                              Container(
                                width: 36,
                                height: 36,
                                decoration: BoxDecoration(color: PivoColors.highlight, shape: BoxShape.circle),
                                child: const Icon(Icons.play_arrow_rounded, color: Colors.white),
                              ),
                              const SizedBox(width: 12),
                              const Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      'Continue my application',
                                      style: TextStyle(color: Colors.white, fontWeight: FontWeight.w700),
                                    ),
                                    Text(
                                      'Pick up where you left off',
                                      style: TextStyle(color: Colors.white70, fontSize: 12.5),
                                    ),
                                  ],
                                ),
                              ),
                              const Icon(Icons.chevron_right_rounded, color: Colors.white70),
                            ],
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 14),
                  ],
                  FilledButton(
                    key: const Key('welcome-register'),
                    style: FilledButton.styleFrom(
                      backgroundColor: PivoColors.secondary,
                      foregroundColor: PivoColors.darkSurface,
                      minimumSize: const Size.fromHeight(52),
                    ),
                    onPressed: () async {
                      if (_draft != null) await _store.clear();
                      await _open(RegistrationFlow(store: _store));
                    },
                    child: Text(_draft != null ? 'Start a new application' : 'Become a member'),
                  ),
                  const SizedBox(height: 12),
                  OutlinedButton(
                    key: const Key('welcome-sign-in'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: Colors.white,
                      side: BorderSide(color: Colors.white.withValues(alpha: 0.5)),
                      minimumSize: const Size.fromHeight(52),
                    ),
                    onPressed: _chooseSignIn,
                    child: const Text('Sign in'),
                  ),
                  const SizedBox(height: 18),
                  Text(
                    'Staff will never ask for your PIN.',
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
