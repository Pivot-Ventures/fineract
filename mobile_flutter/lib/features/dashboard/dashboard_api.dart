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

/// One membership obligation, normalised from the sections of GET /v1/obligations.
class Obligation {
  Obligation({
    required this.kind,
    required this.label,
    this.amount = 0,
    this.outstanding = 0,
    this.status = 'paid',
    this.rawStatus = '',
    this.dueDate,
    this.purpose,
    this.payAmount,
    this.shares,
    this.targetId,
  });

  /// joining_fee | annual_subscription | shares | savings
  final String kind;
  final String label;
  final double amount;
  final double outstanding;

  /// Normalised: paid | due | overdue | upcoming | not_required
  final String status;

  /// The gateway's own status for this section.
  final String rawStatus;
  final DateTime? dueDate;

  /// Payment purpose that settles it (joining_fee, annual_subscription, share_purchase, savings_deposit).
  final String? purpose;

  /// Exact amount to send to POST /v1/payments, when the gateway would accept a payment now
  /// (fee charges must be paid exactly; null while the charge has not been raised yet).
  final int? payAmount;

  /// Shares still needed (shares only).
  final int? shares;

  /// The fee charge to settle (oldest open subscription charge). Null lets the gateway pick the
  /// oldest one, or raise this period's charge when none has been raised yet.
  final int? targetId;

  bool get settled => status == 'paid' || status == 'not_required' || status == 'upcoming';
  bool get overdue => status == 'overdue';
  bool get payable => !settled && (payAmount ?? 0) > 0;
}

class Reminder {
  Reminder({required this.type, required this.message, this.dueDate});
  final String type;
  final String message;
  final DateTime? dueDate;
}

/// GET /v1/obligations (gateway routers/obligations.py):
/// {clientId, memberNo, name, memberType, joinedOn, currency, asOf, status good_standing|action_needed|overdue,
///  joiningFee{status paid|outstanding|not_raised|not_required|not_configured, amount, paid, outstanding, dueDate},
///  subscription{status paid|due|grace|overdue|not_due|not_required, amount, periodStart, periodEnd, dueDate,
///               graceEndsOn, renewalDate, outstanding, arrears, dueCharges[{chargeId, dueDate, amount}]},
///  shares{held, pending, required, limit, kind, unitPrice, status ok|below_minimum|over_limit},
///  savings{applies, monthlyMinimum, month, thisMonth, metThisMonth, shortfallThisMonth, ...}, actions[...]}
class Obligations {
  Obligations(Map<String, dynamic> m)
      : currency = jStr(m['currency'], 'UGX'),
        status = jStr(m['status'], 'good_standing'),
        memberType = jStr(m['memberType'], 'ordinary'),
        joinedOn = jDate(m['joinedOn']),
        joiningFee = jMap(m['joiningFee']),
        subscription = jMap(m['subscription']),
        sharesInfo = jMap(m['shares']),
        savings = jMap(m['savings']);

  final String currency;

  /// good_standing | action_needed | overdue
  final String status;
  final String memberType;
  final DateTime? joinedOn;
  final Map<String, dynamic> joiningFee;
  final Map<String, dynamic> subscription;
  final Map<String, dynamic> sharesInfo;
  final Map<String, dynamic> savings;

  Obligation? get _joining {
    if (joiningFee.isEmpty) return null;
    final raw = jStr(joiningFee['status']);
    final out = jNum(joiningFee['outstanding']);
    final status = switch (raw) {
      'paid' => 'paid',
      'outstanding' => this.status == 'overdue' ? 'overdue' : 'due',
      _ => 'not_required', // not_raised | not_required | not_configured
    };
    return Obligation(
      kind: 'joining_fee',
      label: 'Joining fee',
      amount: jNum(joiningFee['amount']),
      outstanding: out,
      status: status,
      rawStatus: raw,
      dueDate: jDate(joiningFee['dueDate']),
      purpose: 'joining_fee',
      payAmount: out > 0 ? out.round() : null,
    );
  }

  Obligation? get _subscription {
    if (subscription.isEmpty) return null;
    final raw = jStr(subscription['status']);
    final out = jNum(subscription['outstanding']);
    final arrears = jNum(subscription['arrears']);
    final status = switch (raw) {
      'paid' => 'paid',
      'due' || 'grace' => 'due',
      'overdue' => 'overdue',
      'not_due' => 'upcoming',
      _ => 'not_required',
    };
    // A payment settles one charge, oldest first, for its exact amount (subscription.dueCharges).
    // With none raised yet but the period owed, paying without a target raises it first.
    final due = jList(subscription['dueCharges']);
    final next = due.isEmpty ? null : due.first;
    final pay = next != null ? jNum(next['amount']) : out;
    return Obligation(
      kind: 'annual_subscription',
      label: 'Annual subscription',
      amount: jNum(subscription['amount']),
      outstanding: out + arrears,
      status: status,
      rawStatus: raw,
      dueDate: jDate(subscription['dueDate']),
      purpose: 'annual_subscription',
      payAmount: pay > 0 ? pay.round() : null,
      targetId: next == null ? null : jInt(next['chargeId']),
    );
  }

  Obligation? get _shares {
    if (sharesInfo.isEmpty) return null;
    final raw = jStr(sharesInfo['status'], 'ok');
    final need = (jInt(sharesInfo['required']) - jInt(sharesInfo['held'])).clamp(0, 1 << 30);
    final unit = jNum(sharesInfo['unitPrice']);
    return Obligation(
      kind: 'shares',
      label: 'Minimum shares',
      amount: jInt(sharesInfo['required']) * unit,
      outstanding: raw == 'below_minimum' ? need * unit : 0,
      status: raw == 'below_minimum' ? 'due' : 'paid',
      rawStatus: raw,
      purpose: 'share_purchase',
      payAmount: raw == 'below_minimum' ? (need * unit).round() : null,
      shares: raw == 'below_minimum' ? need : null,
    );
  }

  Obligation? get _savings {
    if (savings.isEmpty || !jBool(savings['applies'])) return null;
    final met = jBool(savings['metThisMonth']);
    final short = jNum(savings['shortfallThisMonth']);
    return Obligation(
      kind: 'savings',
      label: 'Monthly savings',
      amount: jNum(savings['monthlyMinimum']),
      outstanding: met ? 0 : short,
      status: met ? 'paid' : 'due',
      rawStatus: met ? 'met' : 'short',
      purpose: 'savings_deposit',
      payAmount: met ? null : short.round(),
    );
  }

  List<Obligation> get items => [_joining, _subscription, _shares, _savings].whereType<Obligation>().toList();

  /// Joining fee and subscription only (the money the member owes the Scheme).
  List<Obligation> get fees => items.where((o) => o.kind == 'joining_fee' || o.kind == 'annual_subscription').toList();

  List<Obligation> get outstanding => items.where((o) => !o.settled).toList();
  double get totalOutstanding => outstanding.fold(0, (a, o) => a + o.outstanding);

  DateTime? get subscriptionPaidUntil => jStr(subscription['status']) == 'paid' ? jDate(subscription['periodEnd']) : null;
  DateTime? get nextSubscriptionDue => jDate(subscription['renewalDate']) ?? jDate(subscription['dueDate']);

  double get monthlySavingsMinimum => jNum(savings['monthlyMinimum']);
  double get savedThisMonth => jNum(savings['thisMonth']);
  int get missedMonths => jInt(savings['missedMonths']);

  /// Short notes for the home screen, built from the gateway's statuses.
  List<Reminder> get reminders {
    final out = <Reminder>[];
    final subStatus = jStr(subscription['status']);
    if (subStatus == 'grace') {
      out.add(Reminder(
          type: 'subscription',
          message: 'Your annual subscription is in its grace period until ${_d(subscription['graceEndsOn'])}.',
          dueDate: jDate(subscription['graceEndsOn'])));
    } else if (subStatus == 'overdue') {
      out.add(Reminder(type: 'subscription', message: 'Your annual subscription is overdue.', dueDate: jDate(subscription['dueDate'])));
    } else if (subStatus == 'due' && jNum(subscription['outstanding']) <= 0) {
      out.add(Reminder(
          type: 'subscription',
          message: 'Your annual subscription renews on ${_d(subscription['renewalDate'] ?? subscription['dueDate'])}.',
          dueDate: jDate(subscription['dueDate'])));
    }
    if (jBool(savings['inactive'])) {
      out.add(Reminder(type: 'savings', message: 'No savings deposits for a while. A deposit keeps your account active.'));
    }
    return out;
  }

  static String _d(dynamic v) {
    final d = jDate(v);
    return d == null ? 'soon' : '${d.day}/${d.month}/${d.year}';
  }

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
        type = jStr(m['type'], 'purchase'),
        shares = jInt(m['shares']),
        amount = jNum(m['amount']),
        status = jStr(m['status'], 'approved');
  final DateTime? date;

  /// purchase | redeem | charge
  final String type;
  final int shares;
  final double amount;

  /// approved | pending | rejected
  final String status;

  String get typeLabel => switch (type) { 'redeem' => 'Redeemed', 'charge' => 'Charge', _ => 'Purchase' };
}

class ShareAccount {
  ShareAccount(Map<String, dynamic> m)
      : id = jInt(m['id']),
        accountNo = jStr(m['accountNo']),
        product = jStr(m['product'], 'Share capital'),
        kind = jStr(m['kind'], 'ordinary'),
        status = jStr(m['status']),
        active = jBool(m['active']),
        shares = jInt(m['shares']),
        pendingShares = jInt(m['pendingShares']),
        unitPrice = jNum(m['unitPrice']),
        value = jNum(m['value']),
        limit = jInt(m['limit']),
        purchases = [...jList(m['purchases']), ...jList(m['pending'])].map(ShareTxn.new).toList();
  final int id;
  final String accountNo;
  final String product;
  final String kind;
  final String status;
  final bool active;
  final int shares;
  final int pendingShares;
  final double unitPrice;
  final double value;
  final int limit;
  final List<ShareTxn> purchases;

  /// Share application opened at approval and not paid yet: the first payment must be exactly
  /// [pendingShares] shares.
  bool get firstSubscription => !active && pendingShares > 0;
}

/// GET /v1/shares: {currency, unitPrice, totalShares, totalValue, minRequired, maxAllowed, kind,
/// accounts[{id, accountNo, product, kind, status, active, shares, pendingShares, unitPrice, value,
/// paidUp, limit, priceMismatch, purchases[], pending[]}], purchasesOpen,
/// pendingPayments[{id, purpose, amount, channel, status}]}.
class ShareHolding {
  ShareHolding(Map<String, dynamic> m)
      : currency = jStr(m['currency'], 'UGX'),
        unitPrice = jInt(m['unitPrice'], 50000),
        shares = jInt(m['totalShares']),
        value = jNum(m['totalValue']),
        minShares = jInt(m['minRequired'], 1),
        maxShares = jInt(m['maxAllowed'], 100),
        category = jStr(m['kind'], 'ordinary'),
        accounts = jList(m['accounts']).map(ShareAccount.new).toList(),
        purchasesOpen = m['purchasesOpen'] != false,
        pendingPayments = jList(m['pendingPayments']);

  final String currency;
  final int unitPrice;
  final int shares;
  final double value;
  final int minShares;
  final int maxShares;

  /// ordinary | founder
  final String category;
  final List<ShareAccount> accounts;
  final List<Map<String, dynamic>> pendingPayments;

  /// False while the share price in the core system differs from the scheme price (purchases paused).
  final bool purchasesOpen;

  /// The account the gateway pays into when no target is given (first open one).
  ShareAccount? get primary => accounts.isEmpty ? null : accounts.first;
  int? get accountId => primary?.id;
  String get accountNo => primary?.accountNo ?? '';
  String get product => primary?.product ?? 'Share capital';
  int get pendingShares => accounts.fold(0, (a, x) => a + x.pendingShares);

  /// Share payments not yet posted (they count against the limit at the gateway).
  int get sharesInFlight => pendingPayments.fold(0, (a, p) => a + (jInt(p['amount']) ~/ (unitPrice <= 0 ? 1 : unitPrice)));

  List<ShareTxn> get transactions {
    final all = [for (final a in accounts) ...a.purchases];
    all.sort((a, b) => (b.date ?? DateTime(0)).compareTo(a.date ?? DateTime(0)));
    return all;
  }

  /// Shares the member can still buy under their category limit.
  int get headroom => (maxShares - shares - pendingShares - sharesInFlight).clamp(0, maxShares);
}

class SavingsAccountSummary {
  SavingsAccountSummary(Map<String, dynamic> m)
      : id = jInt(m['id']),
        accountNo = jStr(m['accountNo']),
        product = jStr(m['product'], 'Savings'),
        balance = jNum(m['balance']),
        available = jNum(m['available'] ?? m['balance']),
        category = jStr(m['category'], 'member'),
        lockedUntil = jDate(m['lockedUntil']),
        eligibleOn = jDate(m['eligibleOn']);
  final int id;
  final String accountNo;
  final String product;
  final double balance;
  final double available;

  /// member | children | institution | other
  final String category;
  final DateTime? lockedUntil;
  final DateTime? eligibleOn;

  String get kind => category;
}

/// GET /v1/savings/summary: {currency, totalBalance, cumulativeDeposits,
/// interestEarned{total, ytd, taxWithheld, year}, accounts[{id, accountNo, product, category, balance,
/// available, totalDeposits, totalWithdrawals, interest, activatedOn, lockedUntil, eligibleOn}],
/// thisMonth{month, deposited, minimum, met, applies}, commencedOn, eligibleOn, eligible, pendingPayments}.
class SavingsSummary {
  SavingsSummary(Map<String, dynamic> m)
      : currency = jStr(m['currency'], 'UGX'),
        total = jNum(m['totalBalance']),
        cumulativeDeposits = jNum(m['cumulativeDeposits']),
        interestTotal = jNum(jMap(m['interestEarned'])['total']),
        interestYtd = jNum(jMap(m['interestEarned'])['ytd']),
        monthlyMinimum = jNum(jMap(m['thisMonth'])['minimum']),
        paidThisMonth = jNum(jMap(m['thisMonth'])['deposited']),
        metThisMonth = jBool(jMap(m['thisMonth'])['met']),
        minimumApplies = jBool(jMap(m['thisMonth'])['applies']),
        eligibleOn = jDate(m['eligibleOn']),
        eligible = jBool(m['eligible']),
        accounts = jList(m['accounts']).map(SavingsAccountSummary.new).toList();
  final String currency;
  final double total;
  final double cumulativeDeposits;
  final double interestTotal;
  final double interestYtd;
  final double monthlyMinimum;
  final double paidThisMonth;
  final bool metThisMonth;
  final bool minimumApplies;

  /// When savings count towards loan eligibility.
  final DateTime? eligibleOn;
  final bool eligible;
  final List<SavingsAccountSummary> accounts;

  double get monthProgress => monthlyMinimum <= 0 ? 1 : (paidThisMonth / monthlyMinimum).clamp(0, 1);

  SavingsAccountSummary? get primary {
    for (final a in accounts) {
      if (a.category == 'member') return a;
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
