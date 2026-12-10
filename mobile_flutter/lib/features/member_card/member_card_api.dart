import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// GET /v1/member-card (gateway routers/engagement.py):
/// {name, memberNo, status, validUntil, memberSince, photoUrl, scheme{name, short}, qr, issuedAt}.
/// `qr` is an opaque, gateway-signed string (staff scan it to verify); the app only renders it.
/// The photo (GET /v1/member-card/photo) is not shown: photoUrl is hard-coded to the web path.
class MemberCard {
  MemberCard(Map<String, dynamic> m)
      : name = jStr(m['name']),
        memberNo = jStr(m['memberNo']),
        schemeName = jStr(jMap(m['scheme'])['name']),
        status = jStr(m['status'], 'active'),
        memberSince = jDate(m['memberSince']),
        validUntil = jDate(m['validUntil']),
        photoUrl = jStrOrNull(m['photoUrl']),
        qrPayload = jStr(m['qr']);
  final String name;
  final String memberNo;
  final String schemeName;
  final String status;
  final DateTime? memberSince;
  final DateTime? validUntil;
  final String? photoUrl;
  final String qrPayload;
}

extension MemberCardApi on GatewayApi {
  Future<MemberCard> memberCard() async => MemberCard(jMap(await request('GET', '/v1/member-card')));
}
