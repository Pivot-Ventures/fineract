import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Child accounts managed by the signed-in parent/guardian (WS-E).
/// ASSUMPTION: GET /v1/children → {items:[Child]}; GET /v1/children/{id} → Child + transactions;
/// Child = {id,firstName,lastName,name,dateOfBirth,ageYears,relationship,status,
///          savings:{id,accountNo,balance}, shares:{accountId,shares,value},
///          adultOn?, notice?, transactions:[{date,type,amount,credit}]}
/// POST /v1/children {firstName,lastName,dateOfBirth,gender,relationship,birthCertificateNo?} → {id,status}
/// POST /v1/children/{id}/documents multipart kind=birth_certificate|guardianship_proof|photo, file.
class Child {
  Child(Map<String, dynamic> m)
      : id = jStr(m['id']),
        name = jStr(m['name'] ?? '${jStr(m['firstName'])} ${jStr(m['lastName'])}').trim(),
        dateOfBirth = jDate(m['dateOfBirth']),
        ageYears = jIntOrNull(m['ageYears']),
        relationship = jStr(m['relationship']),
        status = jStr(m['status'], 'active'),
        savingsId = jIntOrNull(jMap(m['savings'])['id']),
        savingsAccountNo = jStr(jMap(m['savings'])['accountNo']),
        savingsBalance = jNum(jMap(m['savings'])['balance']),
        shareAccountId = jIntOrNull(jMap(m['shares'])['accountId']),
        shares = jInt(jMap(m['shares'])['shares']),
        shareValue = jNum(jMap(m['shares'])['value']),
        adultOn = jDate(m['adultOn']),
        notice = jStrOrNull(m['notice']),
        transactions = jList(m['transactions']);
  final String id;
  final String name;
  final DateTime? dateOfBirth;
  final int? ageYears;
  final String relationship;
  final String status;
  final int? savingsId;
  final String savingsAccountNo;
  final double savingsBalance;
  final int? shareAccountId;
  final int shares;
  final double shareValue;
  final DateTime? adultOn;
  final String? notice;
  final List<Map<String, dynamic>> transactions;
}

extension ChildrenApi on GatewayApi {
  Future<List<Child>> children() async => jItems(await request('GET', '/v1/children'), ['items', 'children']).map(Child.new).toList();

  Future<Child> child(String id) async => Child(jMap(await request('GET', '/v1/children/${Uri.encodeComponent(id)}')));

  Future<String> registerChild({
    required String firstName,
    required String lastName,
    required DateTime dateOfBirth,
    required String gender,
    required String relationship,
    String? birthCertificateNo,
  }) async =>
      jStr(jMap(await request('POST', '/v1/children', body: {
        'firstName': firstName,
        'lastName': lastName,
        'dateOfBirth': isoDate(dateOfBirth),
        'gender': gender,
        'relationship': relationship,
        'birthCertificateNo': ?birthCertificateNo,
      }))['id']);

  Future<void> uploadChildDocument(String childId, String kind, UploadFile file) =>
      upload('/v1/children/${Uri.encodeComponent(childId)}/documents', fields: {'kind': kind}, file: file);
}

