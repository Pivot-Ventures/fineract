import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// GET /v1/member-card (WS-G).
/// ASSUMPTION: {name,memberNo,category,status,memberSince,validUntil,photoUrl?,qrPayload}.
/// qrPayload is an opaque, gateway-signed string (staff scan it to verify); the app only renders it.
class MemberCard {
  MemberCard(Map<String, dynamic> m)
      : name = jStr(m['name']),
        memberNo = jStr(m['memberNo']),
        category = jStr(m['category'], 'ordinary'),
        status = jStr(m['status'], 'active'),
        memberSince = jDate(m['memberSince']),
        validUntil = jDate(m['validUntil']),
        photoUrl = jStrOrNull(m['photoUrl']),
        qrPayload = jStr(m['qrPayload'] ?? m['qr']);
  final String name;
  final String memberNo;
  final String category;
  final String status;
  final DateTime? memberSince;
  final DateTime? validUntil;
  final String? photoUrl;
  final String qrPayload;
}

extension MemberCardApi on GatewayApi {
  Future<MemberCard> memberCard() async => MemberCard(jMap(await request('GET', '/v1/member-card')));
}
