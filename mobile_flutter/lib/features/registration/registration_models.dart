import '../../models/json.dart';

/// Identification document types. Which ones are offered comes from scheme eligibility
/// (idTypesUganda / idTypesForeign); these are the labels and rules for known codes.
class IdTypes {
  static const labels = {
    'NATIONAL_ID': 'National ID (NIN)',
    'PASSPORT': 'Passport',
    'REFUGEE_ID': 'Refugee ID',
    'ALIEN_ID': 'Alien / foreigner ID card',
    'WORK_PERMIT': 'Work permit',
    'DRIVING_PERMIT': 'Driving permit',
  };

  static String label(String t) => labels[t] ?? t.replaceAll('_', ' ');

  /// Document photos required for an ID type (kinds for POST /v1/register/{id}/documents).
  static List<String> requiredDocs(String type) => switch (type) {
        'PASSPORT' => const ['passport', 'selfie'],
        'NATIONAL_ID' || 'ALIEN_ID' || 'REFUGEE_ID' || 'DRIVING_PERMIT' => const ['id_front', 'id_back', 'selfie'],
        _ => const ['id_front', 'selfie'],
      };

  static bool needsExpiry(String type) => type != 'NATIONAL_ID';

  /// Light format checks; the gateway is authoritative.
  static String? validateNumber(String type, String v) {
    final s = v.trim().toUpperCase();
    if (s.isEmpty) return 'Enter the document number';
    if (type == 'NATIONAL_ID' && !RegExp(r'^C[MF][A-Z0-9]{12}$').hasMatch(s)) {
      return 'A Ugandan NIN has 14 characters and starts with CM or CF';
    }
    if (type == 'PASSPORT' && !RegExp(r'^[A-Z0-9]{6,12}$').hasMatch(s)) return 'Check the passport number';
    return null;
  }
}

const documentKindLabels = {
  'id_front': 'ID — front',
  'id_back': 'ID — back',
  'passport': 'Passport photo page',
  'selfie': 'Passport-size photo of you',
  'other': 'Other document',
};

/// Older drafts stored the selfie as `photo` (the gateway still accepts it as an alias).
String canonicalDocKind(String kind) => kind == 'photo' ? 'selfie' : kind;

/// Phone for the gateway: E.164 with `+` (the gateway reads digits without `+` as Ugandan only).
String e164(String digitsOrPlus) {
  final d = digitsOrPlus.replaceAll(RegExp(r'[^\d+]'), '');
  if (d.isEmpty || d.startsWith('+')) return d;
  return '+$d';
}

/// Digits only (how the app keeps phone numbers internally).
String phoneDigits(String v) => v.replaceAll(RegExp(r'\D'), '');

/// Personal details: body of PUT /v1/register/{id} (gateway `Details`).
class PersonalDetails {
  String firstName = '';
  String middleName = '';
  String lastName = '';
  DateTime? dateOfBirth;
  String gender = '';
  String nationality = 'UG';
  String phone = '';
  String email = '';
  String addressLine1 = '';
  String city = '';
  String district = '';
  String country = 'UG';
  String kinName = '';
  String kinRelationship = '';
  String kinPhone = '';
  String phanerooMemberNo = '';
  String phanerooBranch = '';
  String referralSource = '';
  String category = 'ordinary';
  String idType = 'NATIONAL_ID';
  String idNumber = '';
  String idCountry = 'UG';
  DateTime? idExpiry;

  bool get ugandan => nationality.toUpperCase() == 'UG';
  String get fullName => [firstName, middleName, lastName].where((s) => s.trim().isNotEmpty).join(' ');

  /// Street line sent to the gateway (`residentialAddress.street`): street plus town.
  String get street => [addressLine1.trim(), city.trim()].where((s) => s.isNotEmpty).join(', ');

  Map<String, dynamic> toJson() => {
        'firstName': firstName.trim(),
        'middleName': middleName.trim().isEmpty ? null : middleName.trim(),
        'lastName': lastName.trim(),
        'dateOfBirth': dateOfBirth == null ? null : isoDate(dateOfBirth!),
        'gender': gender,
        'nationality': nationality,
        'phone': e164(phone),
        'email': email.trim().isEmpty ? null : email.trim(),
        'residentialAddress': {'street': street, 'district': district.trim(), 'country': country},
        'nextOfKin': {'name': kinName.trim(), 'relationship': kinRelationship.trim(), 'phone': e164(kinPhone)},
        'phaneroo': {
          'memberNo': phanerooMemberNo.trim().isEmpty ? null : phanerooMemberNo.trim(),
          'branch': phanerooBranch.trim().isEmpty ? null : phanerooBranch.trim(),
        },
        'referralSource': referralSource.isEmpty ? null : referralSource,
        'memberCategory': category,
        'identification': {
          'type': idType,
          'number': idNumber.trim().toUpperCase(),
          'country': idCountry,
          'expiry': idExpiry == null ? null : isoDate(idExpiry!),
        },
      };

  /// Reads the gateway `Details` shape (also what [toJson] writes, so drafts round-trip).
  static PersonalDetails fromJson(Map<String, dynamic> m) {
    final p = PersonalDetails();
    final a = jMap(m['residentialAddress'] ?? m['address']), k = jMap(m['nextOfKin']), ph = jMap(m['phaneroo']), id = jMap(m['identification']);
    p
      ..firstName = jStr(m['firstName'])
      ..middleName = jStr(m['middleName'])
      ..lastName = jStr(m['lastName'])
      ..dateOfBirth = jDate(m['dateOfBirth'])
      ..gender = jStr(m['gender'])
      ..nationality = jStr(m['nationality'], 'UG')
      ..phone = phoneDigits(jStr(m['phone']))
      ..email = jStr(m['email'])
      ..addressLine1 = jStr(a['street'] ?? a['line1'])
      ..city = jStr(a['city'])
      ..district = jStr(a['district'])
      ..country = jStr(a['country'], 'UG')
      ..kinName = jStr(k['name'])
      ..kinRelationship = jStr(k['relationship'])
      ..kinPhone = phoneDigits(jStr(k['phone']))
      ..phanerooMemberNo = jStr(ph['memberNo'])
      ..phanerooBranch = jStr(ph['branch'])
      ..referralSource = jStr(m['referralSource'])
      ..category = jStr(m['memberCategory'] ?? m['category'], 'ordinary')
      ..idType = jStr(id['type'], 'NATIONAL_ID')
      ..idNumber = jStr(id['number'])
      ..idCountry = jStr(id['country'], 'UG')
      ..idExpiry = jDate(id['expiry']);
    return p;
  }
}

/// Where a member heard about the Scheme (scope 5.4 referral tracking).
const referralSources = {
  'phaneroo_service': 'Announcement at a church service',
  'friend_family': 'A friend or family member',
  'social_media': 'Social media',
  'whatsapp': 'WhatsApp group',
  'website': 'Website',
  'event': 'Event or seminar',
  'other': 'Other',
};

/// Application status view (GET /v1/register/{id}/status, GET /v1/register/me, and the answer to
/// PUT details / POST documents / POST submit):
/// {applicationId, kind, status, accountStatus, detailsComplete, missingDocuments, documents,
///  submittedAt, membershipNumber, infoRequest:{message, documents}, rejectionReason, checks?}.
/// status: applied | otp_verified | submitted | verified | info_requested | active | rejected.
/// accountStatus: pending | verified | active | rejected | suspended.
class ApplicationStatus {
  ApplicationStatus(Map<String, dynamic> m)
      : applicationId = jStrOrNull(m['applicationId']),
        status = jStr(m['status'], 'submitted'),
        accountStatus = jStr(m['accountStatus'], 'pending'),
        memberNo = jStrOrNull(m['membershipNumber']),
        rejectionReason = jStrOrNull(m['rejectionReason']),
        infoRequestMessage = jStrOrNull(jMap(m['infoRequest'])['message']),
        infoRequestDocuments = (jMap(m['infoRequest'])['documents'] is List)
            ? (jMap(m['infoRequest'])['documents'] as List).map((e) => '$e').toList()
            : const [],
        submittedAt = jDate(m['submittedAt']),
        missingDocuments = (m['missingDocuments'] is List) ? (m['missingDocuments'] as List).map((e) => '$e').toList() : const [],
        documents = jList(m['documents']),
        checks = jList(m['checks']);
  final String? applicationId;
  final String status;
  final String accountStatus;
  final String? memberNo;
  final String? rejectionReason;
  final String? infoRequestMessage;
  final List<String> infoRequestDocuments;
  final DateTime? submittedAt;
  final List<String> missingDocuments;
  final List<Map<String, dynamic>> documents;

  /// Eligibility checks [{check, ok, message}] (PUT details only).
  final List<Map<String, dynamic>> checks;

  bool get suspended => accountStatus == 'suspended';
  bool get active => status == 'active' && !suspended;

  /// What to show the applicant: suspended wins over the application status.
  String get displayStatus => suspended ? 'suspended' : status;
}
