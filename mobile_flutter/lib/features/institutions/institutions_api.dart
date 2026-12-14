import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Institutions / groups the member belongs to (gateway routers/institutions.py).
/// List (GET /v1/institutions → {institutions:[...]}): {id, kind legal|informal, category, name, status,
/// approvalsRequired, savingsId, shareId, createdAt, myRole{representative, signatory, member}}.
/// Detail (GET /v1/institutions/{id}) adds registrationNo, people, documents, flags, pendingApprovals,
/// myRole.mandateLimit, savings{id, accountNo, product, balance, available, currency, status, active,
/// transactions[{id, date, type, credit, amount, runningBalance}]}, shares{id, accountNo, shares, ...}.
class Institution {
  Institution(Map<String, dynamic> m)
      : id = jInt(m['id']),
        name = jStr(m['name']),
        kind = jStr(m['kind'], 'legal'),
        category = jStr(m['category']),
        status = jStr(m['status'], 'active'),
        myRole = jMap(m['myRole']),
        savingsId = jIntOrNull(m['savingsId'] ?? jMap(m['savings'])['id']),
        savingsAccountNo = jStr(jMap(m['savings'])['accountNo']),
        savingsBalance = jNum(jMap(m['savings'])['balance']),
        shareId = jIntOrNull(m['shareId'] ?? jMap(m['shares'])['id']),
        shares = jInt(jMap(m['shares'])['shares']),
        approvalsRequired = jInt(m['approvalsRequired'], 2),
        pendingApprovals = jInt(m['pendingApprovals']),
        transactions = jList(jMap(m['savings'])['transactions']);
  final int id;
  final String name;

  /// legal | informal
  final String kind;
  final String category;

  /// submitted | active | suspended | ...
  final String status;
  final Map<String, dynamic> myRole;
  final int? savingsId;
  final String savingsAccountNo;
  final double savingsBalance;
  final int? shareId;
  final int shares;
  final int approvalsRequired;
  final int pendingApprovals;
  final List<Map<String, dynamic>> transactions;

  bool get isSignatory => jBool(myRole['signatory']);
  bool get active => status == 'active';
  int? get mandateLimit => jIntOrNull(myRole['mandateLimit']);

  String get kindLabel => kind == 'informal' ? 'Savings group' : 'Registered institution';
  String get role => [
        if (jBool(myRole['representative'])) 'Representative',
        if (jBool(myRole['signatory'])) 'Signatory',
        if (jBool(myRole['member'])) 'Member',
      ].join(', ');
}

/// GET /v1/approvals?all=true → {approvals:[{id, institution{id, name}, action, payload, amount, required,
/// approvals, status pending|executing|executed|rejected|failed|expired|cancelled, initiatorClientId,
/// votes[{clientId, decision, at}], myVote, result, error, expiresAt, createdAt, executedAt}]}.
/// POST /v1/approvals/{id}/approve | /reject {pin, reason}.
class ApprovalRequest {
  ApprovalRequest(Map<String, dynamic> m)
      : id = jStr(m['id']),
        institutionName = jStr(jMap(m['institution'])['name']),
        action = jStr(m['action']),
        payload = jMap(m['payload']),
        amount = jNum(m['amount']),
        approvals = jInt(m['approvals']),
        required = jInt(m['required'], 2),
        status = jStr(m['status'], 'pending'),
        myVote = jStrOrNull(m['myVote']),
        error = jStrOrNull(m['error']),
        createdAt = jDate(m['createdAt']),
        expiresAt = jDate(m['expiresAt']);
  final String id;
  final String institutionName;

  /// internal_transfer | share_purchase_from_savings | signatory_change
  final String action;
  final Map<String, dynamic> payload;
  final double amount;
  final int approvals;
  final int required;
  final String status;
  final String? myVote;
  final String? error;
  final DateTime? createdAt;
  final DateTime? expiresAt;

  bool get awaitingMe => status == 'pending' && myVote == null;

  String get actionLabel => switch (action) {
        'internal_transfer' => 'Transfer',
        'share_purchase_from_savings' => 'Buy shares from savings',
        'signatory_change' => 'Change of signatories',
        _ => action.replaceAll('_', ' '),
      };

  String get description {
    final note = jStr(payload['note'] ?? payload['reason'] ?? payload['narration']);
    return note;
  }
}

extension InstitutionsApi on GatewayApi {
  Future<List<Institution>> institutions() async =>
      jItems(await request('GET', '/v1/institutions'), ['institutions']).map(Institution.new).toList();

  Future<Institution> institution(int id) async => Institution(jMap(await request('GET', '/v1/institutions/$id')));

  /// Every request on institutions where the member signs (all=true), newest first.
  Future<List<ApprovalRequest>> approvals() async =>
      jItems(await request('GET', '/v1/approvals', query: {'all': 'true'}), ['approvals']).map(ApprovalRequest.new).toList();

  Future<void> decideApproval(String id, {required bool approve, required String pin, String? reason}) => request(
        'POST',
        '/v1/approvals/${Uri.encodeComponent(id)}/${approve ? 'approve' : 'reject'}',
        body: {'pin': pin, 'reason': reason ?? ''},
      );
}
