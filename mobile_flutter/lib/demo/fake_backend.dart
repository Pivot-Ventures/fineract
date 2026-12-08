import 'dart:convert';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// In-memory stand-in for the member gateway and the parallel workstreams' modules
/// (registration, payments, obligations, children, institutions, content). Used by widget tests
/// and by `--dart-define=DEMO=true` builds. It follows the payload shapes the app assumes (see each
/// feature's *_api.dart), so it doubles as an executable description of those assumptions.
///
/// Demo data: member 000000001, activation code 1234 5678, OTP 123456.
/// Payments progress one step per status check: pending → succeeded → posted. A payer number
/// ending in 000 fails; an amount ending in 13 ends in post_failed.
class FakeBackend {
  FakeBackend({this.latency = Duration.zero, List<String>? paymentScript}) : _script = paymentScript;

  final Duration latency;

  /// Status sequence returned by successive GET /v1/payments/{id} (tests). Default per channel.
  final List<String>? _script;

  http.Client client() => MockClient(handle);

  // ---------------------------------------------------------------- data
  static const otp = '123456';
  static const activationCode = '12345678';

  final Map<String, dynamic> scheme = {
    'brand': {'name': 'Zera Covenant Scheme', 'short': 'Zera', 'currency': 'UGX'},
    'fees': {'joiningFee': 50000, 'annualSubscription': 20000},
    'shares': {'unitPrice': 50000, 'minSharesForMembership': 1, 'maxShares': {'ordinary': 10, 'founder': 40}},
    'savings': {'monthlyMinimum': 20000},
    'terms': {'version': '2026-11', 'rulesUrl': 'https://example.org/rules', 'privacyUrl': 'https://example.org/privacy', 'membershipTermsUrl': 'https://example.org/terms'},
    'eligibility': {'nationalities': 'any', 'minAgeYears': 18, 'requirePhanerooMembership': false, 'idTypesUganda': ['NATIONAL_ID'], 'idTypesForeign': ['PASSPORT', 'ALIEN_ID']},
  };

  /// memberNo → member record.
  final Map<String, Map<String, dynamic>> members = {
    '000000001': {'name': 'Grace Nakato', 'firstName': 'Grace', 'pin': null, 'device': null, 'status': 'active', 'category': 'ordinary'},
  };
  final Map<String, Map<String, dynamic>> applications = {};
  final Map<String, Map<String, dynamic>> sessions = {};
  final Map<String, Map<String, dynamic>> intents = {};
  final Map<String, int> _polls = {};
  int _seq = 0;

  double savingsBalance = 340000;
  int shares = 3;
  bool joiningFeePaid = true;
  bool subscriptionPaid = false;
  double paidThisMonth = 10000;
  final List<Map<String, dynamic>> savingsTxns = [
    {'id': 3, 'amount': 10000.0, 'credit': true, 'date': '2026-12-02', 'type': 'Deposit', 'accountNo': '000000101'},
    {'id': 2, 'amount': 20000.0, 'credit': true, 'date': '2026-11-05', 'type': 'Deposit', 'accountNo': '000000101'},
    {'id': 1, 'amount': 310000.0, 'credit': true, 'date': '2026-10-01', 'type': 'Opening balance', 'accountNo': '000000101'},
  ];
  final List<Map<String, dynamic>> shareTxns = [
    {'date': '2026-10-01', 'type': 'Purchase', 'shares': 3, 'amount': 150000, 'status': 'approved'},
  ];
  final List<Map<String, dynamic>> children = [
    {'id': 'ch_1', 'firstName': 'Joel', 'lastName': 'Nakato', 'dateOfBirth': '2016-04-12', 'ageYears': 10, 'relationship': 'parent', 'status': 'active',
     'savings': {'id': 21, 'accountNo': '000000221', 'balance': 85000}, 'shares': {'accountId': 31, 'shares': 1, 'value': 50000}, 'adultOn': '2034-04-12',
     'transactions': [{'date': '2026-11-20', 'type': 'Deposit', 'amount': 15000, 'credit': true}]},
  ];
  final List<Map<String, dynamic>> institutions = [
    {'id': 'in_1', 'name': 'Kampala Fellowship Savings Group', 'kind': 'informal_group', 'role': 'signatory', 'status': 'active',
     'savings': {'id': 41, 'accountNo': '000000441', 'balance': 2450000}, 'shares': {'accountId': 51, 'shares': 6, 'value': 300000},
     'approvalsRequired': 2, 'pendingApprovals': 1, 'transactions': [{'date': '2026-12-01', 'type': 'Deposit', 'amount': 400000, 'credit': true}]},
  ];
  final List<Map<String, dynamic>> approvals = [
    {'id': 'ap_1', 'institutionId': 'in_1', 'institutionName': 'Kampala Fellowship Savings Group', 'kind': 'withdrawal', 'amount': 300000,
     'description': 'Christmas outreach supplies', 'requestedBy': 'Samuel O.', 'requestedAt': '2026-12-07T10:20:00Z', 'approvals': 1, 'required': 2, 'status': 'pending'},
  ];
  final List<Map<String, dynamic>> goals = [
    {'id': 'g_1', 'name': 'School fees 2027', 'targetAmount': 1200000, 'savedAmount': 450000, 'targetDate': '2027-01-31'},
  ];
  final List<Map<String, dynamic>> enquiries = [];
  Map<String, bool> prefs = {'push': true, 'sms': true, 'email': false, 'savingsReminders': true, 'subscriptionReminders': true, 'announcements': true, 'opportunities': true};
  final List<String> pushTokens = [];
  final List<Map<String, dynamic>> changeRequests = [];

  // ---------------------------------------------------------------- plumbing

  http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});
  http.Response _err(int status, String code, String message) => _json(status, {'code': code, 'message': message});

  Map<String, dynamic> _body(http.Request r) {
    if (r.body.isEmpty || !(r.headers['content-type'] ?? '').contains('json')) return {};
    final d = jsonDecode(r.body);
    return d is Map<String, dynamic> ? d : {};
  }

  String _id(String prefix) => '${prefix}_${(++_seq).toString().padLeft(4, '0')}';

  Map<String, dynamic>? _session(http.Request r) {
    final a = r.headers['authorization'] ?? r.headers['Authorization'] ?? '';
    if (!a.startsWith('Bearer ')) return null;
    return sessions[a.substring(7)];
  }

  String _newSession(Map<String, dynamic> s) {
    final t = _id('tok');
    sessions[t] = s;
    return t;
  }

  Future<http.Response> handle(http.Request r) async {
    if (latency > Duration.zero) await Future<void>.delayed(latency);
    final uri = r.url;
    // Strip any base path (e.g. /mobile/api) before /v1.
    final p = uri.path.substring(uri.path.indexOf('/v1/'));
    final m = r.method;
    try {
      return _route(m, p, r) ?? _err(404, 'not_found', 'Not found');
    } catch (e) {
      return _err(500, 'fake_error', 'Fake backend error: $e');
    }
  }

  http.Response? _route(String m, String p, http.Request r) {
    RegExpMatch? match(String pattern) => RegExp('^$pattern\$').firstMatch(p);
    RegExpMatch? x;

    // ---------------- public
    if (m == 'GET' && p == '/v1/scheme/public') return _json(200, scheme);
    if (m == 'POST' && p == '/v1/register/start') {
      final b = _body(r);
      final existing = applications.entries.where((e) => e.value['phone'] == b['phone'] && e.value['status'] != 'submitted');
      final id = existing.isNotEmpty ? existing.first.key : _id('app');
      applications.putIfAbsent(id, () => {'phone': b['phone'], 'email': b['email'], 'status': 'applied', 'docs': <String>[]});
      return _json(200, {'applicationId': id});
    }
    if ((x = match(r'/v1/register/([^/]+)/verify')) != null && m == 'POST') {
      final a = applications[x!.group(1)];
      if (a == null) return _err(404, 'not_found', 'Application not found.');
      if (_body(r)['code'] != otp) return _err(400, 'bad_code', 'That code is not correct.');
      a['status'] = 'otp_verified';
      final t = _newSession({'kind': 'registration', 'app': x.group(1)});
      return _json(200, {'registrationToken': t});
    }
    if ((x = match(r'/v1/register/([^/]+)')) != null && m == 'PUT') {
      final s = _session(r);
      if (s == null || s['app'] != x!.group(1)) return _err(401, 'token_expired', 'Please verify your phone again.');
      applications[x.group(1)]!['details'] = _body(r);
      return _json(200, {'ok': true});
    }
    if ((x = match(r'/v1/register/([^/]+)/documents')) != null && m == 'POST') {
      final s = _session(r);
      if (s == null || s['app'] != x!.group(1)) return _err(401, 'token_expired', 'Please verify your phone again.');
      final kind = RegExp(r'name="kind"\r\n\r\n([a-z_]+)').firstMatch(latin1.decode(r.bodyBytes, allowInvalid: true))?.group(1) ?? 'other';
      (applications[x.group(1)]!['docs'] as List).add(kind);
      return _json(200, {'id': _id('doc'), 'kind': kind});
    }
    if ((x = match(r'/v1/register/([^/]+)/submit')) != null && m == 'POST') {
      final s = _session(r);
      final a = applications[x!.group(1)];
      if (s == null || a == null || s['app'] != x.group(1)) return _err(401, 'token_expired', 'Please verify your phone again.');
      final b = _body(r);
      if (b['acceptTerms'] != true || b['acceptPrivacy'] != true || b['acceptRules'] == null) return _err(422, 'terms', 'Accept the terms.');
      a
        ..['status'] = 'submitted'
        ..['pin'] = b['pin']
        ..['device'] = b['deviceKey']
        ..['submittedAt'] = DateTime.now().toUtc().toIso8601String()
        ..['checks'] = 0;
      return _json(200, {'status': 'submitted', 'token': _newSession({'kind': 'applicant', 'app': x.group(1)})});
    }
    if ((x = match(r'/v1/register/([^/]+)/status')) != null && m == 'GET') {
      final a = applications[x!.group(1)];
      if (a == null || _session(r) == null) return _err(401, 'session_expired', 'Sign in again.');
      a['checks'] = (a['checks'] as int? ?? 0) + 1;
      // Demo approval: once the joining fee is posted, staff "verify" and then "approve".
      if (a['feePaid'] == true && a['status'] == 'submitted') {
        a['status'] = 'verified';
      } else if (a['status'] == 'verified' && (a['checks'] as int) > 3) {
        a['status'] = 'active';
        a['memberNo'] = '000000042';
        final d = (a['details'] as Map?) ?? {};
        members['000000042'] = {
          'name': '${d['firstName'] ?? 'New'} ${d['lastName'] ?? 'Member'}',
          'firstName': d['firstName'] ?? 'New',
          'pin': a['pin'],
          'device': a['device'],
          'status': 'active',
          'category': d['category'] ?? 'ordinary',
        };
        final s = _session(r)!;
        s['kind'] = 'member';
        s['memberNo'] = '000000042';
      }
      return _json(200, {
        'status': a['status'],
        'memberNo': a['memberNo'],
        'submittedAt': a['submittedAt'],
        'joiningFeePaid': a['feePaid'] == true,
        if (a['status'] == 'submitted') 'nextSteps': ['Pay the joining fee so we can review your application.'],
      });
    }

    // ---------------- auth
    if (m == 'POST' && p == '/v1/auth/activate') {
      final b = _body(r);
      final mem = members['${b['memberNo']}'.padLeft(9, '0')];
      if (mem == null || '${b['code']}' != activationCode) return _err(401, 'bad_activation', 'Member number or activation code is not valid.');
      mem
        ..['pin'] = b['pin']
        ..['device'] = b['deviceKey'];
      final no = '${b['memberNo']}'.padLeft(9, '0');
      return _json(200, {'token': _newSession({'kind': 'member', 'memberNo': no}), 'idleSeconds': 300, 'memberNo': no, 'firstName': mem['firstName']});
    }
    if (m == 'POST' && p == '/v1/auth/login') {
      final b = _body(r);
      if (b['applicationId'] != null) {
        final a = applications['${b['applicationId']}'];
        if (a == null || a['device'] != b['deviceKey']) return _err(401, 'device_not_registered', 'This device is not registered.');
        if (a['pin'] != b['pin']) return _err(401, 'wrong_pin', 'Wrong PIN.');
        if (a['status'] == 'active') {
          return _json(200, {'token': _newSession({'kind': 'member', 'memberNo': a['memberNo']}), 'memberNo': a['memberNo'], 'memberStatus': 'active'});
        }
        return _json(200, {'token': _newSession({'kind': 'applicant', 'app': b['applicationId']}), 'memberStatus': a['status']});
      }
      final mem = members['${b['memberNo']}'];
      if (mem == null || mem['pin'] == null) return _err(401, 'not_registered', 'This device is not registered. Activate it with a code.');
      if (mem['device'] != b['deviceKey']) return _err(401, 'device_not_registered', 'This device is not the one registered for your account.');
      if (mem['pin'] != b['pin']) return _err(401, 'wrong_pin', 'Wrong PIN. Try again.');
      return _json(200, {'token': _newSession({'kind': 'member', 'memberNo': b['memberNo']}), 'idleSeconds': 300, 'memberStatus': mem['status']});
    }

    // ---------------- everything below needs a session
    final s = _session(r);
    if (s == null) return _err(401, 'session_expired', 'Your session ended. Sign in again.');
    final member = s['kind'] == 'member' ? members[s['memberNo']] : null;

    if (m == 'POST' && p == '/v1/auth/logout') {
      sessions.removeWhere((k, v) => identical(v, s));
      return _json(200, {'ok': true});
    }
    if (m == 'POST' && p == '/v1/auth/pin') {
      final b = _body(r);
      if (member == null || member['pin'] != b['currentPin']) return _err(401, 'wrong_pin', 'Your current PIN is not correct.');
      member['pin'] = b['newPin'];
      return _json(200, {'ok': true});
    }
    if (m == 'POST' && p == '/v1/auth/deregister') {
      member?['pin'] = null;
      member?['device'] = null;
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/me') {
      if (member == null) return _err(423, 'inactive', 'Your membership is not active yet.');
      return _json(200, {
        'member': {'clientId': 1, 'memberNo': s['memberNo'], 'name': member['name'], 'firstName': member['firstName'], 'office': 'Head Office', 'mobile': '2567•••203', 'device': 'This device'},
        'currency': 'UGX',
        'savings': [
          {'id': 1, 'accountNo': '000000101', 'product': 'Member savings', 'balance': savingsBalance, 'available': savingsBalance, 'currency': 'UGX', 'status': 'Active', 'active': true},
        ],
        'loans': [],
        'recent': savingsTxns,
        'channels': {'momoDeposits': false, 'momoSandbox': false},
        'limits': {'perTransaction': 2000000, 'perDay': 5000000, 'usedToday': 0},
      });
    }
    if ((x = match(r'/v1/savings/(\d+)/transactions')) != null && m == 'GET') {
      return _json(200, {'account': {'id': int.parse(x!.group(1)!)}, 'transactions': x.group(1) == '1' ? savingsTxns : []});
    }
    if (m == 'GET' && p == '/v1/savings/summary') {
      return _json(200, {
        'currency': 'UGX',
        'total': savingsBalance,
        'monthlyMinimum': 20000,
        'thisMonth': {'paid': paidThisMonth, 'due': 20000},
        'streakMonths': 3,
        'accounts': [
          {'id': 1, 'accountNo': '000000101', 'product': 'Member savings', 'balance': savingsBalance, 'kind': 'member'},
        ],
      });
    }
    if (m == 'GET' && p == '/v1/shares') {
      final cat = member?['category'] ?? 'ordinary';
      final max = (scheme['shares']['maxShares'] as Map)[cat] as int;
      return _json(200, {
        'accountId': 7, 'accountNo': '000000707', 'product': 'Ordinary shares', 'category': cat, 'unitPrice': 50000,
        'shares': shares, 'pendingShares': 0, 'value': shares * 50000, 'minShares': 1, 'maxShares': max, 'transactions': shareTxns,
      });
    }
    if (m == 'GET' && p == '/v1/obligations') {
      final applicant = s['kind'] == 'applicant';
      final feePaid = applicant ? (applications[s['app']]?['feePaid'] == true) : joiningFeePaid;
      return _json(200, {
        'currency': 'UGX',
        'items': [
          {'kind': 'joining_fee', 'label': 'Joining fee', 'amount': 50000, 'outstanding': feePaid ? 0 : 50000, 'status': feePaid ? 'paid' : 'due', 'purpose': 'joining_fee', 'targetId': 901},
          if (!applicant)
            {'kind': 'annual_subscription', 'label': 'Annual subscription 2027', 'amount': 20000, 'outstanding': subscriptionPaid ? 0 : 20000,
             'status': subscriptionPaid ? 'paid' : 'due', 'dueDate': '2027-01-01', 'purpose': 'annual_subscription', 'targetId': 902},
        ],
        'subscription': {'paidUntil': subscriptionPaid ? '2027-12-31' : '2026-12-31', 'nextDueDate': subscriptionPaid ? '2028-01-01' : '2027-01-01'},
        'reminders': [
          if (!applicant && paidThisMonth < 20000) {'type': 'savings_reminder', 'message': 'Save ${20000 - paidThisMonth.round()} more this month to meet the monthly minimum.'},
          if (!applicant && !subscriptionPaid) {'type': 'subscription_due', 'message': 'Your annual subscription is due on 1 Jan 2027.', 'dueDate': '2027-01-01'},
        ],
      });
    }

    // ---------------- payments
    if (m == 'POST' && p == '/v1/payments') {
      final b = _body(r);
      final key = '${b['idempotencyKey']}';
      final prior = intents.values.where((i) => i['idempotencyKey'] == key);
      if (prior.isNotEmpty) return _json(200, prior.first);
      final id = _id('pi');
      final ch = '${b['channel']}';
      final i = <String, dynamic>{
        'id': id, 'purpose': b['purpose'], 'targetId': b['targetId'], 'amount': b['amount'], 'currency': 'UGX', 'channel': ch,
        'status': 'pending', 'reference': 'ZCS-${id.substring(3).padLeft(6, '0')}', 'createdAt': DateTime.now().toUtc().toIso8601String(),
        'idempotencyKey': key, 'payer': b['payer'], 'app': s['app'],
        if (ch == 'card') 'checkoutUrl': 'demo://checkout/$id',
        if (ch == 'bank') 'bankInstructions': {'bankName': 'Stanbic Bank Uganda', 'accountName': 'Zera Covenant Scheme', 'accountNumber': '9030000000000', 'branch': 'Kampala Road'},
      };
      intents[id] = i;
      return _json(201, _publicIntent(i));
    }
    if ((x = match(r'/v1/payments/([^/]+)')) != null && m == 'GET') {
      final i = intents[x!.group(1)];
      if (i == null) return _err(404, 'not_found', 'Payment not found.');
      _advance(i);
      return _json(200, _publicIntent(i));
    }
    if (m == 'GET' && p == '/v1/payments') {
      final purpose = r.url.queryParameters['purpose'];
      final list = intents.values
          .where((i) => (purpose == null || i['purpose'] == purpose) && (s['kind'] != 'applicant' || i['app'] == s['app']))
          .map(_publicIntent)
          .toList()
          .reversed
          .toList();
      return _json(200, {'items': list});
    }
    if ((x = match(r'/v1/receipts/([^/]+)\.pdf')) != null && m == 'GET') {
      final i = intents[x!.group(1)];
      if (i == null || i['status'] != 'posted') return _err(404, 'not_found', 'No receipt yet.');
      return _pdf('Receipt ${i['receiptNo']}');
    }
    if (m == 'GET' && p == '/v1/statements.pdf') return _pdf('Statement ${r.url.queryParameters['accountType']} ${r.url.queryParameters['from']}..${r.url.queryParameters['to']}');

    // ---------------- profile
    if (m == 'GET' && p == '/v1/profile') {
      return _json(200, {
        'memberNo': s['memberNo'], 'status': 'active', 'category': member?['category'] ?? 'ordinary', 'memberSince': '2026-10-01',
        'details': {
          'firstName': member?['firstName'] ?? 'Grace', 'lastName': 'Nakato', 'dateOfBirth': '1990-05-17', 'gender': 'female', 'nationality': 'UG',
          'phone': '256772441203', 'email': 'grace@example.com',
          'address': {'line1': 'Plot 4, Kira Road', 'city': 'Kampala', 'district': 'Kampala', 'country': 'UG'},
          'nextOfKin': {'name': 'Peter Nakato', 'relationship': 'Spouse', 'phone': '256701000111'},
          'phaneroo': {'memberNo': 'PH-20211', 'branch': 'Kampala'},
          'identification': {'type': 'NATIONAL_ID', 'number': 'CF90012345ABCD', 'country': 'UG'},
        },
        'documents': [{'kind': 'id_front', 'status': 'verified'}, {'kind': 'id_back', 'status': 'verified'}, {'kind': 'photo', 'status': 'verified'}],
        'changeRequests': changeRequests,
      });
    }
    if (m == 'POST' && p == '/v1/profile/change-requests') {
      final id = _id('cr');
      changeRequests.add({'id': id, 'status': 'pending', 'createdAt': DateTime.now().toUtc().toIso8601String(), 'fields': _body(r)['fields']});
      return _json(201, {'id': id, 'status': 'pending'});
    }
    if (match(r'/v1/profile/change-requests/[^/]+/documents') != null && m == 'POST') return _json(201, {'ok': true});

    // ---------------- children / institutions
    if (m == 'GET' && p == '/v1/children') return _json(200, {'items': children});
    if ((x = match(r'/v1/children/([^/]+)')) != null && m == 'GET') {
      final c = children.where((c) => c['id'] == x!.group(1));
      return c.isEmpty ? _err(404, 'not_found', 'Not found') : _json(200, c.first);
    }
    if (m == 'POST' && p == '/v1/children') {
      final b = _body(r);
      final id = _id('ch');
      children.add({...b, 'id': id, 'status': 'pending_verification', 'savings': {'id': 22, 'accountNo': '000000222', 'balance': 0}, 'shares': {'accountId': 32, 'shares': 0, 'value': 0}, 'transactions': []});
      return _json(201, {'id': id, 'status': 'pending_verification'});
    }
    if (match(r'/v1/children/[^/]+/documents') != null && m == 'POST') return _json(201, {'ok': true});
    if (m == 'GET' && p == '/v1/institutions') return _json(200, {'items': institutions});
    if ((x = match(r'/v1/institutions/([^/]+)')) != null && m == 'GET') {
      final c = institutions.where((c) => c['id'] == x!.group(1));
      return c.isEmpty ? _err(404, 'not_found', 'Not found') : _json(200, c.first);
    }
    if (m == 'GET' && p == '/v1/approvals') return _json(200, {'items': approvals});
    if ((x = match(r'/v1/approvals/([^/]+)/(approve|reject)')) != null && m == 'POST') {
      final a = approvals.firstWhere((a) => a['id'] == x!.group(1));
      if (member == null || _body(r)['pin'] != member['pin']) return _err(401, 'wrong_pin', 'Wrong PIN.');
      a['myDecision'] = x!.group(2) == 'approve' ? 'approved' : 'rejected';
      if (x.group(2) == 'approve') {
        a['approvals'] = (a['approvals'] as int) + 1;
        if (a['approvals'] >= a['required']) a['status'] = 'approved';
      } else {
        a['status'] = 'rejected';
      }
      institutions.first['pendingApprovals'] = 0;
      return _json(200, a);
    }

    // ---------------- content / engagement
    if (m == 'GET' && p == '/v1/announcements') {
      return _json(200, {'items': [
        {'id': 'an_1', 'title': 'Annual General Meeting — 20 December', 'body': 'All members are invited to the AGM at the main hall, 10am. Agenda: accounts, dividends and the 2027 plan.', 'category': 'event', 'publishedAt': '2026-12-01T08:00:00Z', 'pinned': true},
        {'id': 'an_2', 'title': 'New: fixed savings plan at 9% p.a.', 'body': 'Lock savings for 12 months and earn 9% per year. Opens 5 January.', 'category': 'opportunity', 'publishedAt': '2026-12-05T08:00:00Z'},
      ]});
    }
    if (m == 'GET' && p == '/v1/education') {
      return _json(200, {'items': [
        {'id': 'ed_1', 'title': 'Why save every month?', 'summary': 'Small, regular amounts add up.', 'body': 'Saving a fixed amount every month builds a habit and a cushion. The Scheme\'s monthly minimum is a floor, not a ceiling.', 'category': 'Saving', 'minutes': 3},
        {'id': 'ed_2', 'title': 'How shares work', 'summary': 'Owning part of the Scheme.', 'body': 'Each share is part-ownership of the Scheme. Shares may earn dividends declared at the AGM.', 'category': 'Shares', 'minutes': 4},
      ]});
    }
    if (m == 'GET' && p == '/v1/support/enquiries') return _json(200, {'items': enquiries});
    if (m == 'POST' && p == '/v1/support/enquiries') {
      final b = _body(r);
      final id = _id('enq');
      enquiries.insert(0, {'id': id, 'subject': b['subject'], 'category': b['category'], 'status': 'open', 'updatedAt': DateTime.now().toUtc().toIso8601String(), 'lastMessage': b['message'],
        'messages': [{'from': 'member', 'body': b['message'], 'at': DateTime.now().toUtc().toIso8601String()}, {'from': 'staff', 'body': 'Thank you — we have received your enquiry and will reply within one working day.', 'at': DateTime.now().toUtc().toIso8601String()}]});
      return _json(201, {'id': id});
    }
    if ((x = match(r'/v1/support/enquiries/([^/]+)')) != null && m == 'GET') return _json(200, enquiries.firstWhere((e) => e['id'] == x!.group(1)));
    if ((x = match(r'/v1/support/enquiries/([^/]+)/messages')) != null && m == 'POST') {
      final e = enquiries.firstWhere((e) => e['id'] == x!.group(1));
      (e['messages'] as List).add({'from': 'member', 'body': _body(r)['message'], 'at': DateTime.now().toUtc().toIso8601String()});
      return _json(201, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/goals') return _json(200, {'items': goals});
    if (m == 'POST' && p == '/v1/goals') {
      final g = {..._body(r), 'id': _id('g'), 'savedAmount': 0};
      goals.add(g);
      return _json(201, g);
    }
    if ((x = match(r'/v1/goals/([^/]+)')) != null && m == 'DELETE') {
      goals.removeWhere((g) => g['id'] == x!.group(1));
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/member-card') {
      return _json(200, {'name': member?['name'] ?? 'Applicant', 'memberNo': s['memberNo'], 'category': member?['category'] ?? 'ordinary', 'status': 'active',
        'memberSince': '2026-10-01', 'validUntil': '2027-12-31', 'qrPayload': 'ZCS1.${s['memberNo']}.demo-signature'});
    }
    if (m == 'POST' && p == '/v1/devices/push-token') {
      pushTokens.add('${_body(r)['token']}');
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/notifications/preferences') return _json(200, prefs);
    if (m == 'PUT' && p == '/v1/notifications/preferences') {
      prefs = {for (final e in _body(r).entries) if (e.value is bool) e.key: e.value as bool};
      return _json(200, prefs);
    }
    return null;
  }

  Map<String, dynamic> _publicIntent(Map<String, dynamic> i) {
    final out = Map<String, dynamic>.of(i)..remove('idempotencyKey')..remove('app');
    final payer = '${i['payer'] ?? ''}';
    out['payer'] = payer.length > 6 ? '${payer.substring(0, 4)}•••${payer.substring(payer.length - 3)}' : payer;
    return out;
  }

  void _advance(Map<String, dynamic> i) {
    final n = (_polls[i['id']] ?? 0) + 1;
    _polls[i['id']] = n;
    if (i['status'] == 'posted' || i['status'] == 'failed' || i['status'] == 'post_failed') return;
    String next;
    if (_script != null) {
      next = _script[(n - 1).clamp(0, _script.length - 1)];
    } else if ('${i['payer']}'.endsWith('000')) {
      next = n >= 2 ? 'failed' : 'pending';
      if (next == 'failed') i['message'] = 'The payment was declined or not approved in time. No money was taken.';
    } else {
      next = switch (n) { 1 => 'pending', 2 => 'succeeded', _ => '${i['amount']}'.endsWith('13') ? 'post_failed' : 'posted' };
    }
    i['status'] = next;
    if (next == 'posted') _credit(i);
  }

  void _credit(Map<String, dynamic> i) {
    i['receiptNo'] = 'RCP-2026-${(++_seq).toString().padLeft(5, '0')}';
    final amount = (i['amount'] as num).toDouble();
    switch (i['purpose']) {
      case 'joining_fee':
        if (i['app'] != null) {
          applications[i['app']]?['feePaid'] = true;
        } else {
          joiningFeePaid = true;
        }
      case 'annual_subscription':
        subscriptionPaid = true;
      case 'share_purchase':
        final n = (amount / 50000).round();
        shares += n;
        shareTxns.insert(0, {'date': DateTime.now().toIso8601String().substring(0, 10), 'type': 'Purchase', 'shares': n, 'amount': amount, 'status': 'approved'});
      case 'savings_deposit':
        savingsBalance += amount;
        paidThisMonth += amount;
        savingsTxns.insert(0, {'id': _seq, 'amount': amount, 'credit': true, 'date': DateTime.now().toIso8601String().substring(0, 10), 'type': 'Mobile deposit', 'accountNo': '000000101'});
      case 'child_savings_deposit':
        final c = children.first['savings'] as Map;
        c['balance'] = (c['balance'] as num) + amount;
      case 'institution_savings_deposit':
        final c = institutions.first['savings'] as Map;
        c['balance'] = (c['balance'] as num) + amount;
    }
  }

  http.Response _pdf(String title) {
    final text = title.replaceAll(RegExp(r'[()\\]'), '');
    final content = 'BT /F1 18 Tf 50 750 Td ($text) Tj ET';
    final objs = [
      '<< /Type /Catalog /Pages 2 0 R >>',
      '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
      '<< /Length ${content.length} >>\nstream\n$content\nendstream',
      '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ];
    final b = StringBuffer('%PDF-1.4\n');
    final offsets = <int>[];
    for (var k = 0; k < objs.length; k++) {
      offsets.add(b.length);
      b.write('${k + 1} 0 obj\n${objs[k]}\nendobj\n');
    }
    final xref = b.length;
    b.write('xref\n0 ${objs.length + 1}\n0000000000 65535 f \n');
    for (final o in offsets) {
      b.write('${o.toString().padLeft(10, '0')} 00000 n \n');
    }
    b.write('trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n$xref\n%%EOF\n');
    return http.Response.bytes(latin1.encode(b.toString()), 200, headers: {'content-type': 'application/pdf'});
  }
}
