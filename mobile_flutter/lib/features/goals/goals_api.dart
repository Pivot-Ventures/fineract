import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Savings goals (gateway routers/engagement.py).
/// GET /v1/goals → {items:[{id, name, targetAmount, targetDate, savingsAccountId, saved, progress (0..1),
/// reached, reachedAt, monthsLeft, monthlyNeeded, createdAt, archived}]}. `saved` is worked out by the
/// gateway (posted deposits to the linked account since the goal started, or tagged deposits).
class Goal {
  Goal(Map<String, dynamic> m)
      : id = jInt(m['id']),
        name = jStr(m['name']),
        targetAmount = jNum(m['targetAmount']),
        savedAmount = jNum(m['saved']),
        progress = jNum(m['progress']).clamp(0, 1).toDouble(),
        reached = jBool(m['reached']),
        targetDate = jDate(m['targetDate']),
        monthlyNeeded = jNum(m['monthlyNeeded']),
        archived = jBool(m['archived']),
        accountId = jIntOrNull(m['savingsAccountId']);
  final int id;
  final String name;
  final double targetAmount;
  final double savedAmount;
  final double progress;
  final bool reached;
  final DateTime? targetDate;

  /// Monthly amount still needed to reach the goal on time (from the gateway).
  final double monthlyNeeded;
  final bool archived;
  final int? accountId;
}

extension GoalsApi on GatewayApi {
  Future<List<Goal>> goals() async => jItems(await request('GET', '/v1/goals')).map(Goal.new).toList();

  /// POST /v1/goals {name, targetAmount (>= 1000), targetDate (future), savingsAccountId?} → goal.
  Future<Goal> createGoal({required String name, required int targetAmount, required DateTime targetDate, int? savingsAccountId}) async =>
      Goal(jMap(await request('POST', '/v1/goals', body: {
        'name': name,
        'targetAmount': targetAmount,
        'targetDate': isoDate(targetDate),
        'savingsAccountId': ?savingsAccountId,
      })));

  Future<void> deleteGoal(int id) => request('DELETE', '/v1/goals/$id');
}
