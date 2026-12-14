import 'package:flutter/material.dart';
import '../../brand/brand.dart';
import '../../screens/login_screen.dart';
import '../../theme.dart';
import '../../widgets/ui.dart';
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
      backgroundColor: PivoColors.accent900,
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                const Center(child: BrandLogo(size: 84)),
                const SizedBox(height: 16),
                Text(b.name, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white, fontSize: 26, fontWeight: FontWeight.w800)),
                const SizedBox(height: 8),
                Text(b.tagline, textAlign: TextAlign.center, style: TextStyle(color: Colors.white.withValues(alpha: 0.75), height: 1.4)),
                const SizedBox(height: 32),
                if (_draft != null) ...[
                  FilledButton.icon(
                    key: const Key('welcome-resume'),
                    style: FilledButton.styleFrom(backgroundColor: PivoColors.highlight, foregroundColor: Colors.black87),
                    onPressed: () => _open(RegistrationFlow(store: _store, initialDraft: _draft)),
                    icon: const Icon(Icons.play_arrow_rounded),
                    label: const Text('Continue my application'),
                  ),
                  const SizedBox(height: 12),
                ],
                FilledButton(
                  key: const Key('welcome-register'),
                  style: FilledButton.styleFrom(backgroundColor: Colors.white, foregroundColor: PivoColors.accent900),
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
                const SizedBox(height: 20),
                Text('Already a member? You need an activation code from ${b.branchWord}.',
                    textAlign: TextAlign.center, style: link.copyWith(fontWeight: FontWeight.w500, fontSize: 12)),
              ]),
            ),
          ),
        ),
      ),
    );
  }
}
