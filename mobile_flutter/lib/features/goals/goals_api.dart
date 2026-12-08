import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Savings goals (WS-G).
/// ASSUMPTION: GET /v1/goals → {items:[{id,name,targetAmount,targetDate,savedAmount,accountId?}]};
/// POST /v1/goals {name,targetAmount,targetDate,accountId?} → goal; DELETE /v1/goals/{id}.
/// savedAmount is computed by the gateway (posted deposits since the goal started).
class Goal {
  Goal(Map<String, dynamic> m)
      : id = jStr(m['id']),
        name = jStr(m['name']),
        targetAmount = jNum(m['targetAmount']),
        savedAmount = jNum(m['savedAmount'] ?? m['progress']),
        targetDate = jDate(m['targetDate']),
        accountId = jIntOrNull(m['accountId']);
  final String id;
  final String name;
  final double targetAmount;
  final double savedAmount;
  final DateTime? targetDate;
  final int? accountId;

  double get progress => targetAmount <= 0 ? 0 : (savedAmount / targetAmount).clamp(0, 1);
  bool get reached => savedAmount >= targetAmount && targetAmount > 0;

  /// Monthly amount still needed to reach the goal on time.
  double monthlyNeeded(DateTime now) {
    final d = targetDate;
    if (d == null || reached) return 0;
    final months = ((d.year - now.year) * 12 + d.month - now.month).clamp(1, 1200);
    return (targetAmount - savedAmount) / months;
  }
}

extension GoalsApi on GatewayApi {
  Future<List<Goal>> goals() async => jItems(await request('GET', '/v1/goals'), ['items', 'goals']).map(Goal.new).toList();

  Future<Goal> createGoal({required String name, required int targetAmount, required DateTime targetDate, int? accountId}) async =>
      Goal(jMap(await request('POST', '/v1/goals', body: {
        'name': name,
        'targetAmount': targetAmount,
        'targetDate': isoDate(targetDate),
        'accountId': ?accountId,
      })));

  Future<void> deleteGoal(String id) => request('DELETE', '/v1/goals/${Uri.encodeComponent(id)}');
}
