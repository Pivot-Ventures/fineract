import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:qr_flutter/qr_flutter.dart';
import '../../brand/brand.dart';
import '../../models/json.dart';
import '../../state/app_state.dart';
import '../../theme.dart';
import '../../widgets/ui.dart';
import '../dashboard/member_dashboard.dart';
import 'member_card_api.dart';

/// Digital membership ID card with a verification QR code (scope 5.4).
class MemberCardScreen extends StatelessWidget {
  const MemberCardScreen({super.key});
  @override
  Widget build(BuildContext context) {
    final api = context.read<AppState>().api;
    return FeatureScaffold(
      title: 'Membership card',
      body: AsyncBody<MemberCard>(
        load: api.memberCard,
        builder: (context, c, _) => ListView(padding: const EdgeInsets.all(16), children: [MemberIdCard(card: c)]),
      ),
    );
  }
}

class MemberIdCard extends StatelessWidget {
  const MemberIdCard({super.key, required this.card});
  final MemberCard card;
  @override
  Widget build(BuildContext context) {
    final b = Brand.current;
    return AspectRatio(
      aspectRatio: 0.63,
      child: Container(
        padding: const EdgeInsets.all(20),
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(22),
          gradient: LinearGradient(colors: [PivoColors.accent, PivoColors.accent900], begin: Alignment.topLeft, end: Alignment.bottomRight),
          border: Border.all(color: PivoColors.highlight, width: 2),
        ),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            const BrandLogo(size: 40),
            const SizedBox(width: 10),
            Expanded(child: Text(b.name.toUpperCase(), style: TextStyle(color: PivoColors.highlight, fontWeight: FontWeight.w800, letterSpacing: 1.2, fontSize: 12))),
          ]),
          const Spacer(),
          Text(card.name, style: const TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          Text('Member no. ${card.memberNo}', style: const TextStyle(color: Colors.white, fontSize: 15, fontWeight: FontWeight.w600)),
          const SizedBox(height: 8),
          Wrap(spacing: 8, children: [
            _chip(card.category == 'founder' ? 'Founder member' : 'Ordinary member'),
            _chip(memberStatusLabel(card.status)),
          ]),
          const SizedBox(height: 16),
          Center(
            child: Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(14)),
              child: card.qrPayload.isEmpty
                  ? const SizedBox(width: 170, height: 170, child: Center(child: Text('QR unavailable')))
                  : QrImageView(data: card.qrPayload, size: 170, semanticsLabel: 'Membership verification code'),
            ),
          ),
          const Spacer(),
          Row(children: [
            Expanded(child: _meta('Member since', fmtDate(card.memberSince))),
            Expanded(child: _meta('Valid until', fmtDate(card.validUntil))),
          ]),
        ]),
      ),
    );
  }

  Widget _chip(String s) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
        decoration: BoxDecoration(color: Colors.white.withValues(alpha: 0.15), borderRadius: BorderRadius.circular(20)),
        child: Text(s, style: const TextStyle(color: Colors.white, fontSize: 11.5, fontWeight: FontWeight.w700)),
      );

  Widget _meta(String l, String v) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(l, style: TextStyle(color: Colors.white.withValues(alpha: 0.7), fontSize: 11)),
        Text(v, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700)),
      ]);
}
