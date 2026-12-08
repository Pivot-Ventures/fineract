import '../../api/gateway_api.dart';
import '../../models/json.dart';
import '../registration/registration_models.dart';

/// GET /v1/profile (WS-A).
/// ASSUMPTION: {memberNo,status,category,memberSince, details:{…same shape as PUT /v1/register/{id}…},
///   documents:[{kind,status,uploadedAt}], changeRequests:[{id,status,createdAt,fields}]}.
/// The personal fields may also sit at the top level; both are accepted.
class MemberProfile {
  MemberProfile(Map<String, dynamic> m)
      : memberNo = jStr(m['memberNo']),
        status = jStr(m['status'], 'active'),
        category = jStr(m['category'], 'ordinary'),
        memberSince = jDate(m['memberSince']),
        details = PersonalDetails.fromJson(m['details'] is Map ? jMap(m['details']) : m),
        documents = jList(m['documents']),
        changeRequests = jList(m['changeRequests']);
  final String memberNo;
  final String status;
  final String category;
  final DateTime? memberSince;
  final PersonalDetails details;
  final List<Map<String, dynamic>> documents;
  final List<Map<String, dynamic>> changeRequests;
}

extension ProfileApi on GatewayApi {
  Future<MemberProfile> profile() async => MemberProfile(jMap(await request('GET', '/v1/profile')));

  /// POST /v1/profile/change-requests {fields:{…changed parts only…}, note?} → {id,status}.
  /// Staff review it in Desk; nothing changes until approved.
  Future<String> requestProfileChange(Map<String, dynamic> fields, {String? note}) async =>
      jStr(jMap(await request('POST', '/v1/profile/change-requests', body: {
        'fields': fields,
        if (note != null && note.isNotEmpty) 'note': note,
      }))['id']);

  /// ASSUMPTION: supporting documents go to POST /v1/profile/change-requests/{id}/documents
  /// (multipart kind + file), like registration documents.
  Future<void> uploadChangeRequestDocument(String requestId, String kind, UploadFile file) =>
      upload('/v1/profile/change-requests/${Uri.encodeComponent(requestId)}/documents', fields: {'kind': kind}, file: file);
}
