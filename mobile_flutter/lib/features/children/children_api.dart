import 'dart:convert';
import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// A child account managed by the signed-in parent/guardian (gateway routers/children.py).
/// List item (GET /v1/children → {children:[...]}): {clientId, firstName, displayName, dateOfBirth,
/// ageYears, status submitted|active|transition_due|..., savingsId, shareId, transition{adultOn, daysLeft, ...},
/// balance?, shares?}. Detail (GET /v1/children/{id}) adds guardians, documents, flags, restrictions,
/// savings{id, accountNo, product, balance, available, currency, status, active, transactions[]},
/// shares{id, accountNo, product, shares, pendingShares, status, purchases[]}, profile{actions, payment}.
class Child {
  Child(Map<String, dynamic> m)
      : id = jInt(m['clientId']),
        firstName = jStr(m['firstName']),
        name = jStr(m['displayName'], jStr(m['firstName'])).trim(),
        dateOfBirth = jDate(m['dateOfBirth']),
        ageYears = jIntOrNull(m['ageYears']),
        status = jStr(m['status'], 'submitted'),
        savingsId = jIntOrNull(m['savingsId'] ?? jMap(m['savings'])['id']),
        savingsAccountNo = jStr(jMap(m['savings'])['accountNo']),
        savingsBalance = jNum(m['balance'] ?? jMap(m['savings'])['balance']),
        shareAccountId = jIntOrNull(m['shareId'] ?? jMap(m['shares'])['id']),
        shares = m['shares'] is Map ? jInt(jMap(m['shares'])['shares']) : jInt(m['shares']),
        pendingShares = jInt(jMap(m['shares'])['pendingShares']),
        shareStatus = jStr(jMap(m['shares'])['status']),
        adultOn = jDate(jMap(m['transition'])['adultOn']),
        daysToAdult = jIntOrNull(jMap(m['transition'])['daysLeft']),
        relationship = jStr(jMap(m['profile'])['guardianRelationship']),
        actions = jMap(jMap(m['profile'])['actions']),
        payment = jMap(jMap(m['profile'])['payment']),
        flags = [for (final f in (m['flags'] is List ? m['flags'] as List : const [])) '$f'],
        transactions = jList(jMap(m['savings'])['transactions']);
  final int id;
  final String firstName;
  final String name;
  final DateTime? dateOfBirth;
  final int? ageYears;
  final String status;
  final int? savingsId;
  final String savingsAccountNo;
  final double savingsBalance;
  final int? shareAccountId;
  final int shares;
  final int pendingShares;
  final String shareStatus;
  final DateTime? adultOn;
  final int? daysToAdult;
  final String relationship;
  final Map<String, dynamic> actions;

  /// {savingsPurpose, savingsTargetId, sharePurpose, shareTargetId} for POST /v1/payments.
  final Map<String, dynamic> payment;
  final List<String> flags;
  final List<Map<String, dynamic>> transactions;

  bool get live => status == 'active' || status == 'transition_due';
  bool get canDeposit => actions.isEmpty ? live : jBool(actions['deposit']);
  bool get canBuyShares => actions.isEmpty ? live && shareAccountId != null : jBool(actions['buyShares']);
  int? get savingsTarget => jIntOrNull(payment['savingsTargetId']) ?? savingsId;
  int? get shareTarget => jIntOrNull(payment['shareTargetId']) ?? shareAccountId;

  /// The share application opened at verification and not paid yet.
  bool get sharesFirstSubscription => pendingShares > 0 && !shareStatus.toLowerCase().contains('active');

  String get statusLabel => switch (status) {
        'submitted' => 'Waiting for verification',
        'active' => 'Active',
        'transition_due' => 'Turning adult',
        _ => status,
      };

  String? get notice => status == 'transition_due'
      ? '$firstName is now an adult. The account will move to them; contact the Scheme office to complete the handover.'
      : (daysToAdult != null && daysToAdult! <= 90 && daysToAdult! >= 0
          ? '$firstName becomes an adult on ${adultOn == null ? 'soon' : '${adultOn!.day}/${adultOn!.month}/${adultOn!.year}'}.'
          : null);
}

/// A document sent inline with POST /v1/children (DocIn: kind, fileName, contentType, dataBase64).
/// Kinds: birth_certificate | national_id | passport | guardianship_proof | other.
Map<String, dynamic> childDocument(String kind, UploadFile f) => {
      'kind': kind,
      'fileName': f.filename,
      'contentType': f.contentType,
      'dataBase64': base64Encode(f.bytes),
    };

extension ChildrenApi on GatewayApi {
  Future<List<Child>> children() async =>
      jItems(await request('GET', '/v1/children'), ['children']).map(Child.new).toList();

  Future<Child> child(int id) async => Child(jMap(await request('GET', '/v1/children/$id')));

  /// POST /v1/children {firstName, middleName?, lastName, dateOfBirth, relationship parent|guardian,
  /// documents[DocIn]} → child detail. An identity document (birth certificate, national ID or
  /// passport) is required; a guardian must also attach guardianship_proof.
  Future<Child> registerChild({
    required String firstName,
    String? middleName,
    required String lastName,
    required DateTime dateOfBirth,
    required String relationship,
    required Map<String, UploadFile> documents,
  }) async =>
      Child(jMap(await request('POST', '/v1/children', body: {
        'firstName': firstName,
        'middleName': ?middleName,
        'lastName': lastName,
        'dateOfBirth': isoDate(dateOfBirth),
        'relationship': relationship,
        'documents': [for (final e in documents.entries) childDocument(e.key, e.value)],
      })));

  /// POST /v1/children/{id}/documents with one DocIn body.
  Future<void> uploadChildDocument(int childId, String kind, UploadFile file) =>
      request('POST', '/v1/children/$childId/documents', body: childDocument(kind, file));
}
