import '../../api/gateway_api.dart';
import '../../models/json.dart';

class ProfileRequest {
  ProfileRequest(Map<String, dynamic> m)
      : id = jInt(m['id']),
        kind = jStr(m['kind']),
        status = jStr(m['status'], 'pending'),
        createdAt = jDate(m['createdAt']),
        reason = jStrOrNull(m['reason']);
  final int id;

  /// identity | phone | next_of_kin | identification | id_document
  final String kind;
  final String status;
  final DateTime? createdAt;
  final String? reason;

  String get label => switch (kind) {
        'identity' => 'Name / date of birth',
        'phone' => 'Phone number',
        'next_of_kin' => 'Next of kin',
        'identification' => 'Identification',
        'id_document' => 'ID document',
        _ => kind,
      };
}

class ProfileId {
  ProfileId(Map<String, dynamic> m)
      : type = jStr(m['type']),
        number = jStr(m['number']),
        expiry = jDate(m['expiry']),
        status = jStr(m['status']);
  final String type;

  /// Masked by the gateway.
  final String number;
  final DateTime? expiry;
  final String status;
}

/// GET /v1/profile (gateway routers/profile.py; applicant or member session):
/// {clientId, membershipNumber, accountStatus, firstName, middleName, lastName, displayName, dateOfBirth,
///  gender, phone (masked), email, nationality, address{street, district, country}, memberCategory,
///  nextOfKin[{name, relationship, phone (masked)}], identification[{type, number (masked), expiry, status}],
///  requests[{id, kind, status, createdAt, reason}]}.
class MemberProfile {
  MemberProfile(Map<String, dynamic> m)
      : clientId = jIntOrNull(m['clientId']),
        memberNo = jStr(m['membershipNumber']),
        status = jStr(m['accountStatus'], 'active'),
        firstName = jStr(m['firstName']),
        middleName = jStr(m['middleName']),
        lastName = jStr(m['lastName']),
        displayName = jStr(m['displayName']),
        dateOfBirth = jDate(m['dateOfBirth']),
        gender = jStr(m['gender']),
        phone = jStr(m['phone']),
        email = jStr(m['email']),
        nationality = jStr(m['nationality']),
        street = jStr(jMap(m['address'])['street']),
        district = jStr(jMap(m['address'])['district']),
        country = jStr(jMap(m['address'])['country']),
        category = jStr(m['memberCategory'], 'ordinary'),
        nextOfKin = jList(m['nextOfKin']),
        identification = jList(m['identification']).map(ProfileId.new).toList(),
        requests = jList(m['requests']).map(ProfileRequest.new).toList();
  final int? clientId;
  final String memberNo;

  /// pending | verified | active | rejected | suspended
  final String status;
  final String firstName;
  final String middleName;
  final String lastName;
  final String displayName;
  final DateTime? dateOfBirth;
  final String gender;
  final String phone;
  final String email;
  final String nationality;
  final String street;
  final String district;
  final String country;
  final String category;
  final List<Map<String, dynamic>> nextOfKin;
  final List<ProfileId> identification;
  final List<ProfileRequest> requests;

  String get fullName {
    final n = [firstName, middleName, lastName].where((s) => s.isNotEmpty).join(' ');
    return n.isEmpty ? displayName : n;
  }
}

/// Result of a change: fields applied at once (email, address) and request ids staff must approve.
class ProfileChangeResult {
  ProfileChangeResult(Map<String, dynamic> m)
      : applied = [for (final a in (m['applied'] is List ? m['applied'] as List : const [])) '$a'],
        requests = [for (final r in (m['requests'] is List ? m['requests'] as List : const [])) jInt(r)];
  final List<String> applied;
  final List<int> requests;
}

/// Kinds accepted by POST /v1/profile/change-requests.
class ProfileChangeKind {
  static const contact = 'contact'; // {email?, phone?}: email applied at once, phone needs approval
  static const address = 'address'; // {street, district, country}: applied at once
  static const nextOfKin = 'next_of_kin'; // {name, relationship, phone}: approval
  static const identity = 'identity'; // {firstName?, middleName?, lastName?, dateOfBirth?}: approval
  static const identification = 'identification'; // {type, number, country, expiry?}: approval
}

extension ProfileApi on GatewayApi {
  Future<MemberProfile> profile() async => MemberProfile(jMap(await request('GET', '/v1/profile')));

  /// POST /v1/profile/change-requests {kind, changes} → {applied, requests, pending}.
  Future<ProfileChangeResult> requestProfileChange(String kind, Map<String, dynamic> changes) async =>
      ProfileChangeResult(jMap(await request('POST', '/v1/profile/change-requests', body: {'kind': kind, 'changes': changes})));

  /// POST /v1/profile/documents (multipart, parts id_front / id_back / passport / other): one
  /// request for staff to approve.
  Future<ProfileChangeResult> uploadProfileDocuments(Map<String, UploadFile> files) async =>
      ProfileChangeResult(jMap(await upload('/v1/profile/documents', files: files)));
}
