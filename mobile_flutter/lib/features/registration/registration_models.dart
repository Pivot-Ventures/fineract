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
        'PASSPORT' => const ['passport', 'photo'],
        'NATIONAL_ID' || 'ALIEN_ID' || 'REFUGEE_ID' || 'DRIVING_PERMIT' => const ['id_front', 'id_back', 'photo'],
        _ => const ['id_front', 'photo'],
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
  'photo': 'Passport-size photo of you',
  'other': 'Other document',
};

/// Personal details: body of PUT /v1/register/{id} and of GET /v1/profile (WS-A).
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

  Map<String, dynamic> toJson() => {
        'firstName': firstName.trim(),
        if (middleName.trim().isNotEmpty) 'middleName': middleName.trim(),
        'lastName': lastName.trim(),
        'dateOfBirth': dateOfBirth == null ? null : isoDate(dateOfBirth!),
        'gender': gender,
        'nationality': nationality,
        'phone': phone,
        'email': email.trim(),
        'address': {'line1': addressLine1.trim(), 'city': city.trim(), 'district': district.trim(), 'country': country},
        'nextOfKin': {'name': kinName.trim(), 'relationship': kinRelationship.trim(), 'phone': kinPhone},
        'phaneroo': {
          if (phanerooMemberNo.trim().isNotEmpty) 'memberNo': phanerooMemberNo.trim(),
          if (phanerooBranch.trim().isNotEmpty) 'branch': phanerooBranch.trim(),
        },
        if (referralSource.isNotEmpty) 'referralSource': referralSource,
        'category': category,
        'identification': {
          'type': idType,
          'number': idNumber.trim().toUpperCase(),
          'country': idCountry,
          if (idExpiry != null) 'expiry': isoDate(idExpiry!),
        },
      };

  static PersonalDetails fromJson(Map<String, dynamic> m) {
    final p = PersonalDetails();
    final a = jMap(m['address']), k = jMap(m['nextOfKin']), ph = jMap(m['phaneroo']), id = jMap(m['identification']);
    p
      ..firstName = jStr(m['firstName'])
      ..middleName = jStr(m['middleName'])
      ..lastName = jStr(m['lastName'])
      ..dateOfBirth = jDate(m['dateOfBirth'])
      ..gender = jStr(m['gender'])
      ..nationality = jStr(m['nationality'], 'UG')
      ..phone = jStr(m['phone'])
      ..email = jStr(m['email'])
      ..addressLine1 = jStr(a['line1'])
      ..city = jStr(a['city'])
      ..district = jStr(a['district'])
      ..country = jStr(a['country'], 'UG')
      ..kinName = jStr(k['name'])
      ..kinRelationship = jStr(k['relationship'])
      ..kinPhone = jStr(k['phone'])
      ..phanerooMemberNo = jStr(ph['memberNo'])
      ..phanerooBranch = jStr(ph['branch'])
      ..referralSource = jStr(m['referralSource'])
      ..category = jStr(m['category'], 'ordinary')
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

/// GET /v1/register/{id}/status (WS-A). ASSUMPTION: {status, memberNo?, reason?, submittedAt?,
/// joiningFeePaid?, nextSteps?: [string]}.
class ApplicationStatus {
  ApplicationStatus(Map<String, dynamic> m)
      : status = jStr(m['status'], 'submitted'),
        memberNo = jStrOrNull(m['memberNo']),
        reason = jStrOrNull(m['reason']),
        submittedAt = jDate(m['submittedAt']),
        joiningFeePaid = jBool(m['joiningFeePaid']),
        nextSteps = (m['nextSteps'] is List) ? (m['nextSteps'] as List).map((e) => '$e').toList() : const [];
  final String status;
  final String? memberNo;
  final String? reason;
  final DateTime? submittedAt;
  final bool joiningFeePaid;
  final List<String> nextSteps;
}
