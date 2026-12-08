import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Public scheme rules: GET /v1/scheme/public (WS-D/G). Used before sign-in (registration) too.
class SchemePublic {
  SchemePublic(this.raw);
  final Map<String, dynamic> raw;

  Map<String, dynamic> get _fees => jMap(raw['fees']);
  Map<String, dynamic> get _shares => jMap(raw['shares']);
  Map<String, dynamic> get _terms => jMap(raw['terms']);
  Map<String, dynamic> get eligibility => jMap(raw['eligibility']);

  String get brandName => jStr(jMap(raw['brand'])['name']);
  String get currency => jStr(jMap(raw['brand'])['currency'], 'UGX');
  int get joiningFee => jInt(_fees['joiningFee'], 50000);
  int get annualSubscription => jInt(_fees['annualSubscription'], 20000);
  int get shareUnitPrice => jInt(_shares['unitPrice'], 50000);
  int get minSharesForMembership => jInt(_shares['minSharesForMembership'], 1);

  /// maxShares is either a number or a map per category ({ordinary, founder}).
  int maxSharesFor(String category) {
    final v = _shares['maxShares'];
    if (v is Map) return jInt(v[category] ?? v['ordinary'], 100);
    return jInt(v, 100);
  }

  int get monthlySavingsMinimum => jInt(jMap(raw['savings'])['monthlyMinimum'], 20000);
  String get termsVersion => jStr(_terms['version'], 'current');
  String? get rulesUrl => jStrOrNull(_terms['rulesUrl']);
  String? get privacyUrl => jStrOrNull(_terms['privacyUrl']);
  String? get membershipTermsUrl => jStrOrNull(_terms['membershipTermsUrl']);

  int get minAgeYears => jInt(eligibility['minAgeYears'], 18);
  bool get requirePhanerooMembership => jBool(eligibility['requirePhanerooMembership']);

  List<String> idTypes({required bool ugandan}) {
    final v = eligibility[ugandan ? 'idTypesUganda' : 'idTypesForeign'];
    final list = v is List ? v.map((e) => '$e').where((e) => e.isNotEmpty).toList() : <String>[];
    return list.isEmpty ? (ugandan ? ['NATIONAL_ID'] : ['PASSPORT']) : list;
  }

  /// "any" or a list of ISO2 codes.
  bool nationalityAllowed(String iso2) {
    final v = eligibility['nationalities'];
    if (v is List) return v.map((e) => '$e'.toUpperCase()).contains(iso2.toUpperCase());
    return true;
  }
}

/// One membership obligation (joining fee, subscription, minimum shares, monthly savings).
class Obligation {
  Obligation(Map<String, dynamic> m)
      : kind = jStr(m['kind'] ?? m['type']),
        label = jStr(m['label'] ?? m['name']),
        amount = jNum(m['amount']),
        outstanding = jNum(m['outstanding'] ?? m['amountDue'] ?? m['amount']),
        status = jStr(m['status'], 'due'),
        dueDate = jDate(m['dueDate']),
        purpose = jStrOrNull(m['purpose']),
        targetId = jIntOrNull(m['targetId']),
        paidAt = jDate(m['paidAt']);

  final String kind;
  final String label;
  final double amount;
  final double outstanding;

  /// paid | due | overdue | upcoming | waived
  final String status;
  final DateTime? dueDate;

  /// Payment purpose to settle it (joining_fee, annual_subscription, share_purchase, savings_deposit).
  final String? purpose;
  final int? targetId;
  final DateTime? paidAt;

  bool get settled => status == 'paid' || status == 'waived' || outstanding <= 0;
  bool get overdue => status == 'overdue';
}

class Reminder {
  Reminder(Map<String, dynamic> m)
      : type = jStr(m['type']),
        message = jStr(m['message'] ?? m['text']),
        dueDate = jDate(m['dueDate']);
  final String type;
  final String message;
  final DateTime? dueDate;
}

/// GET /v1/obligations (WS-D).
/// ASSUMPTION: {currency, items:[{kind,label,amount,outstanding,status,dueDate,purpose,targetId,paidAt}],
///              subscription:{paidUntil,nextDueDate}, reminders:[{type,message,dueDate}]}
class Obligations {
  Obligations(Map<String, dynamic> m)
      : currency = jStr(m['currency'], 'UGX'),
        items = jItems(m, ['items', 'obligations']).map(Obligation.new).toList(),
        subscriptionPaidUntil = jDate(jMap(m['subscription'])['paidUntil']),
        nextSubscriptionDue = jDate(jMap(m['subscription'])['nextDueDate']),
        reminders = jList(m['reminders']).map(Reminder.new).toList();
  final String currency;
  final List<Obligation> items;
  final DateTime? subscriptionPaidUntil;
  final DateTime? nextSubscriptionDue;
  final List<Reminder> reminders;

  List<Obligation> get outstanding => items.where((o) => !o.settled).toList();
  double get totalOutstanding => outstanding.fold(0, (a, o) => a + o.outstanding);

  Obligation? byKind(String kind) {
    for (final o in items) {
      if (o.kind == kind) return o;
    }
    return null;
  }
}

class ShareTxn {
  ShareTxn(Map<String, dynamic> m)
      : date = jDate(m['date']),
        type = jStr(m['type'], 'Purchase'),
        shares = jInt(m['shares']),
        amount = jNum(m['amount']),
        status = jStr(m['status'], 'approved');
  final DateTime? date;
  final String type;
  final int shares;
  final double amount;
  final String status;
}

/// GET /v1/shares (WS-D).
/// ASSUMPTION: {accountId, accountNo, product, category, unitPrice, shares, pendingShares, value,
///              minShares, maxShares, transactions:[{date,type,shares,amount,status}]}
class ShareHolding {
  ShareHolding(Map<String, dynamic> m)
      : accountId = jIntOrNull(m['accountId']),
        accountNo = jStr(m['accountNo']),
        product = jStr(m['product'], 'Share capital'),
        category = jStr(m['category'], 'ordinary'),
        unitPrice = jInt(m['unitPrice'], 50000),
        shares = jInt(m['shares'] ?? m['approvedShares']),
        pendingShares = jInt(m['pendingShares']),
        value = jNum(m['value'] ?? (jInt(m['shares']) * jInt(m['unitPrice'], 50000))),
        minShares = jInt(m['minShares'], 1),
        maxShares = jInt(m['maxShares'], 100),
        currency = jStr(m['currency'], 'UGX'),
        transactions = jList(m['transactions']).map(ShareTxn.new).toList();

  final int? accountId;
  final String accountNo;
  final String product;
  final String category;
  final int unitPrice;
  final int shares;
  final int pendingShares;
  final double value;
  final int minShares;
  final int maxShares;
  final String currency;
  final List<ShareTxn> transactions;

  /// Shares the member can still buy under their category limit.
  int get headroom => (maxShares - shares - pendingShares).clamp(0, maxShares);
}

class SavingsAccountSummary {
  SavingsAccountSummary(Map<String, dynamic> m)
      : id = jInt(m['id']),
        accountNo = jStr(m['accountNo']),
        product = jStr(m['product'], 'Savings'),
        balance = jNum(m['balance']),
        kind = jStr(m['kind'], 'member');
  final int id;
  final String accountNo;
  final String product;
  final double balance;

  /// member | child | institution
  final String kind;
}

/// GET /v1/savings/summary (WS-D).
/// ASSUMPTION: {currency,total,monthlyMinimum,thisMonth:{paid,due,month},streakMonths,
///              accounts:[{id,accountNo,product,balance,kind}]}
class SavingsSummary {
  SavingsSummary(Map<String, dynamic> m)
      : currency = jStr(m['currency'], 'UGX'),
        total = jNum(m['total'] ?? m['totalBalance']),
        monthlyMinimum = jNum(m['monthlyMinimum'], 20000),
        paidThisMonth = jNum(jMap(m['thisMonth'])['paid']),
        streakMonths = jInt(m['streakMonths']),
        accounts = jList(m['accounts']).map(SavingsAccountSummary.new).toList();
  final String currency;
  final double total;
  final double monthlyMinimum;
  final double paidThisMonth;
  final int streakMonths;
  final List<SavingsAccountSummary> accounts;

  double get monthProgress => monthlyMinimum <= 0 ? 1 : (paidThisMonth / monthlyMinimum).clamp(0, 1);

  SavingsAccountSummary? get primary {
    for (final a in accounts) {
      if (a.kind == 'member') return a;
    }
    return accounts.isEmpty ? null : accounts.first;
  }
}

extension DashboardApi on GatewayApi {
  Future<SchemePublic> schemePublic() async => SchemePublic(jMap(await request('GET', '/v1/scheme/public')));
  Future<Obligations> obligations() async => Obligations(jMap(await request('GET', '/v1/obligations')));
  Future<ShareHolding> shares() async => ShareHolding(jMap(await request('GET', '/v1/shares')));
  Future<SavingsSummary> savingsSummary() async => SavingsSummary(jMap(await request('GET', '/v1/savings/summary')));
}

/// Scheme rules change rarely; keep one copy per app run (refetched on failure).
class SchemeCache {
  static Future<SchemePublic>? _f;
  static Future<SchemePublic> get(GatewayApi api) {
    return _f ??= api.schemePublic().catchError((Object e) {
      _f = null;
      throw e;
    });
  }

  static void clear() => _f = null;
}
