import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Institutions / groups where the member is a signatory or admin (WS-E).
/// ASSUMPTION: GET /v1/institutions → {items:[Institution]}; GET /v1/institutions/{id} → Institution
/// + transactions; Institution = {id,name,kind:"legal"|"informal_group",role,status,
///   savings:{id,accountNo,balance}, shares:{accountId,shares,value}, approvalsRequired,
///   pendingApprovals, transactions:[{date,type,amount,credit}]}
class Institution {
  Institution(Map<String, dynamic> m)
      : id = jStr(m['id']),
        name = jStr(m['name']),
        kind = jStr(m['kind'], 'legal'),
        role = jStr(m['role'], 'signatory'),
        status = jStr(m['status'], 'active'),
        savingsId = jIntOrNull(jMap(m['savings'])['id']),
        savingsAccountNo = jStr(jMap(m['savings'])['accountNo']),
        savingsBalance = jNum(jMap(m['savings'])['balance']),
        shares = jInt(jMap(m['shares'])['shares']),
        shareValue = jNum(jMap(m['shares'])['value']),
        approvalsRequired = jInt(m['approvalsRequired'], 2),
        pendingApprovals = jInt(m['pendingApprovals']),
        transactions = jList(m['transactions']);
  final String id;
  final String name;
  final String kind;
  final String role;
  final String status;
  final int? savingsId;
  final String savingsAccountNo;
  final double savingsBalance;
  final int shares;
  final double shareValue;
  final int approvalsRequired;
  final int pendingApprovals;
  final List<Map<String, dynamic>> transactions;

  String get kindLabel => kind == 'informal_group' ? 'Savings group' : 'Registered institution';
}

/// GET /v1/approvals → {items:[{id,institutionId,institutionName,kind,amount,description,
///   requestedBy,requestedAt,approvals,required,status,myDecision?}]}
/// POST /v1/approvals/{id}/approve | /reject {pin, note?}
class ApprovalRequest {
  ApprovalRequest(Map<String, dynamic> m)
      : id = jStr(m['id']),
        institutionName = jStr(m['institutionName']),
        kind = jStr(m['kind'], 'withdrawal'),
        amount = jNum(m['amount']),
        description = jStr(m['description']),
        requestedBy = jStr(m['requestedBy']),
        requestedAt = jDate(m['requestedAt']),
        approvals = jInt(m['approvals']),
        required = jInt(m['required'], 2),
        status = jStr(m['status'], 'pending'),
        myDecision = jStrOrNull(m['myDecision']);
  final String id;
  final String institutionName;
  final String kind;
  final double amount;
  final String description;
  final String requestedBy;
  final DateTime? requestedAt;
  final int approvals;
  final int required;
  final String status;
  final String? myDecision;
  bool get awaitingMe => status == 'pending' && myDecision == null;
}

extension InstitutionsApi on GatewayApi {
  Future<List<Institution>> institutions() async =>
      jItems(await request('GET', '/v1/institutions'), ['items', 'institutions']).map(Institution.new).toList();

  Future<Institution> institution(String id) async =>
      Institution(jMap(await request('GET', '/v1/institutions/${Uri.encodeComponent(id)}')));

  Future<List<ApprovalRequest>> approvals() async =>
      jItems(await request('GET', '/v1/approvals'), ['items', 'approvals']).map(ApprovalRequest.new).toList();

  Future<void> decideApproval(String id, {required bool approve, required String pin, String? note}) => request(
        'POST',
        '/v1/approvals/${Uri.encodeComponent(id)}/${approve ? 'approve' : 'reject'}',
        body: {'pin': pin, if (note != null && note.isNotEmpty) 'note': note},
      );
}
