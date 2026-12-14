import 'dart:convert';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// In-memory stand-in for the member gateway (mobile_gateway/app). Used by widget tests and by
/// `--dart-define=DEMO=true` builds. Routes, headers, request bodies, response shapes and error
/// codes follow the real FastAPI gateway (main.py + routers/*.py), so it doubles as an
/// executable description of the contract the app relies on.
///
/// Demo data: member 000000001 (activation code 1234 5678), OTP 123456, member 000000009 is
/// suspended. A submitted application is "verified" and then "approved" by staff after a few
/// status checks (GET /v1/register/me or /status); it becomes member 000000042.
/// Card payments progress one step per status check: pending → succeeded → posted. A receipt
/// email starting with "decline" fails; an amount ending in 13 ends in post_failed.
class FakeBackend {
  FakeBackend({this.latency = Duration.zero, List<String>? paymentScript, this.onChange}) : _script = paymentScript;

  /// Called after every request that may change data (demo builds save [snapshot] to disk, so a
  /// registration survives closing the app).
  final void Function()? onChange;

  /// Registrations, members and sessions as JSON (for the demo build's on-device save).
  Map<String, dynamic> snapshot() => {
        'v': 1,
        'seq': _seq,
        'applications': applications,
        'members': members,
        'sessions': sessions,
      };

  /// Load a [snapshot] saved earlier. Anything unreadable is ignored (fresh demo data).
  void restore(Map<String, dynamic> j) {
    if (j['v'] != 1) return;
    _seq = (j['seq'] as num?)?.toInt() ?? _seq;
    for (final (key, target) in [('applications', applications), ('members', members), ('sessions', sessions)]) {
      final m = j[key];
      if (m is Map) {
        for (final e in m.entries) {
          if (e.value is Map) target['${e.key}'] = Map<String, dynamic>.from(e.value as Map);
        }
      }
    }
  }

  final Duration latency;

  /// Status sequence returned by successive GET /v1/payments/{id} (tests).
  final List<String>? _script;

  http.Client client() => MockClient(handle);

  // ---------------------------------------------------------------- data
  static const otp = '123456';
  static const activationCode = '12345678';
  static const approvedMemberNo = '000000042';

  final Map<String, dynamic> scheme = {
    'brand': {'name': 'Zera Covenant Scheme', 'short': 'Zera', 'currency': 'UGX'},
    'fees': {'joiningFee': 50000, 'annualSubscription': 20000, 'renewalMonths': 12, 'graceDays': 30},
    'shares': {'unitPrice': 50000, 'minSharesForMembership': 1, 'maxShares': {'ordinary': 10, 'founder': 40}},
    'savings': {'monthlyMinimum': 20000, 'eligibilityMonths': 6},
    'terms': {
      'version': '2026-11',
      'rulesUrl': 'https://example.org/rules',
      'privacyUrl': 'https://example.org/privacy',
      'membershipTermsUrl': 'https://example.org/terms',
    },
    'eligibility': {
      'minAgeYears': 18,
      'nationalities': 'any',
      'requirePhanerooMembership': false,
      'idTypesUganda': ['NATIONAL_ID'],
      'idTypesForeign': ['PASSPORT', 'ALIEN_ID'],
      'requiresApproval': true,
      'summary': 'Adults of any nationality with a valid ID.',
    },
  };

  /// memberNo → member record (the per-member parts of Fineract + the gateway's member table).
  final Map<String, Map<String, dynamic>> members = {
    '000000001': {
      'clientId': 1, 'name': 'Grace Nakato', 'firstName': 'Grace', 'lastName': 'Nakato', 'pin': null, 'device': null,
      'status': 'active', 'category': 'ordinary', 'joiningOutstanding': 0, 'subscriptionOutstanding': 20000,
      'shareAccount': {'id': 7, 'active': true, 'shares': 3, 'pending': 0},
    },
    '000000009': {
      'clientId': 9, 'name': 'Paul Ssemanda', 'firstName': 'Paul', 'lastName': 'Ssemanda', 'pin': '2468', 'device': null,
      'status': 'suspended', 'category': 'ordinary', 'joiningOutstanding': 0, 'subscriptionOutstanding': 0,
      'shareAccount': {'id': 9, 'active': true, 'shares': 1, 'pending': 0},
    },
  };
  final Map<String, Map<String, dynamic>> applications = {};

  /// X-Registration-Token → application id.
  final Map<String, String> regTokens = {};

  /// Bearer token → {'kind': 'member', 'memberNo'} or {'kind': 'applicant', 'app'}.
  final Map<String, Map<String, dynamic>> sessions = {};
  final Map<String, Map<String, dynamic>> intents = {};
  final Map<String, int> _polls = {};
  int _seq = 0;

  double savingsBalance = 340000;
  double paidThisMonth = 10000;
  final List<Map<String, dynamic>> savingsTxns = [
    {'id': 3, 'amount': 10000.0, 'credit': true, 'date': '2026-12-02', 'type': 'Deposit', 'accountNo': '000000101'},
    {'id': 2, 'amount': 20000.0, 'credit': true, 'date': '2026-11-05', 'type': 'Deposit', 'accountNo': '000000101'},
    {'id': 1, 'amount': 310000.0, 'credit': true, 'date': '2026-10-01', 'type': 'Opening balance', 'accountNo': '000000101'},
  ];
  final List<Map<String, dynamic>> sharePurchases = [
    {'id': 1, 'date': '2026-10-01', 'type': 'purchase', 'shares': 3, 'unitPrice': 50000.0, 'amount': 150000.0, 'status': 'approved'},
  ];
  final List<Map<String, dynamic>> children = [
    {
      'clientId': 201, 'firstName': 'Joel', 'lastName': 'Nakato', 'dob': '2016-04-12', 'status': 'active', 'relationship': 'parent',
      'savingsId': 21, 'shareId': 31, 'balance': 85000.0, 'shares': 1, 'pendingShares': 0,
      'transactions': <Map<String, dynamic>>[
        {'id': 1, 'date': '2026-11-20', 'type': 'Deposit', 'credit': true, 'amount': 15000.0, 'runningBalance': 85000.0},
      ],
    },
  ];
  final List<Map<String, dynamic>> institutions = [
    {
      'id': 1, 'kind': 'informal', 'category': 'savings_group', 'name': 'Kampala Fellowship Savings Group', 'status': 'active',
      'approvalsRequired': 2, 'savingsId': 41, 'shareId': 51, 'balance': 2450000.0, 'shares': 6,
      'myRole': {'representative': false, 'signatory': true, 'member': true, 'mandateLimit': null},
      'transactions': <Map<String, dynamic>>[
        {'id': 1, 'date': '2026-12-01', 'type': 'Deposit', 'credit': true, 'amount': 400000.0, 'runningBalance': 2450000.0},
      ],
    },
  ];
  final List<Map<String, dynamic>> approvals = [
    {
      'id': 'apr_0001', 'institution': {'id': 1, 'name': 'Kampala Fellowship Savings Group'}, 'action': 'internal_transfer',
      'payload': {'toAccountNo': '000000101', 'amount': 300000, 'note': 'Christmas outreach supplies'}, 'amount': 300000,
      'required': 2, 'approvals': 1, 'status': 'pending', 'initiatorClientId': 5,
      'votes': <Map<String, dynamic>>[
        {'clientId': 5, 'decision': 'approve', 'at': 1765100000},
      ],
      'myVote': null, 'result': null, 'error': null, 'expiresAt': 1765400000, 'createdAt': 1765100000, 'executedAt': null,
    },
  ];
  final List<Map<String, dynamic>> goals = [
    {
      'id': 1, 'name': 'School fees 2027', 'targetAmount': 1200000, 'targetDate': '2027-01-31', 'savingsAccountId': 1, 'saved': 450000.0,
      'createdAt': '2026-10-01T08:00:00Z', 'archived': false,
    },
  ];
  final List<Map<String, dynamic>> enquiries = [];
  Map<String, Map<String, bool>> prefs = {
    for (final c in const ['transactions', 'payments', 'reminders', 'goals', 'announcements', 'opportunities', 'education', 'support', 'security'])
      c: {'sms': c != 'education', 'whatsapp': false, 'push': true, 'email': c == 'payments'},
  };
  final List<String> pushTokens = [];
  final List<Map<String, dynamic>> profileRequests = [];
  final Set<int> readPosts = {};

  final List<Map<String, dynamic>> posts = [
    _post(1, 'Annual General Meeting on 20 December', 'agm_notice', '2026-12-01T08:00:00Z',
        'All members are invited to the AGM at the main hall, 10am. Agenda: accounts, dividends and the 2027 plan.', pinned: true),
    _post(2, 'New: fixed savings plan at 9% a year', 'opportunity', '2026-12-05T08:00:00Z',
        'Lock savings for 12 months and earn 9% per year. Opens 5 January.'),
    _post(3, 'Office hours over the holidays', 'announcement', '2026-12-06T08:00:00Z',
        'The Scheme office closes on 24 December and opens again on 2 January.', public: true),
    _post(11, 'Why save every month?', 'education', '2026-11-01T08:00:00Z',
        'Saving a fixed amount every month builds a habit and a cushion. The monthly minimum is a floor, not a ceiling.'),
    _post(12, 'How shares work', 'education', '2026-11-02T08:00:00Z',
        'Each share is part-ownership of the Scheme. Shares may earn dividends declared at the AGM.'),
  ];

  static Map<String, dynamic> _post(int id, String title, String category, String at, String text, {bool pinned = false, bool public = false}) => {
        'id': id,
        'title': title,
        'summary': text.length > 80 ? '${text.substring(0, 80)}...' : text,
        'blocks': [
          {
            'type': 'p',
            'spans': [
              {'text': text},
            ],
          },
        ],
        'category': category,
        'publishedAt': at,
        'expiresAt': null,
        'pinned': pinned,
        'hasAttachment': false,
        'attachmentName': null,
        '_public': public,
      };

  // ---------------------------------------------------------------- plumbing

  http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});
  http.Response _err(int status, String code, String message) => _json(status, {'code': code, 'message': message});
  http.Response _invalid(String field, String msg) => _json(422, {
        'detail': [
          {'loc': ['body', field], 'msg': msg, 'type': 'value_error'},
        ],
      });

  Map<String, dynamic> _body(http.Request r) {
    if (r.body.isEmpty || !(r.headers['content-type'] ?? '').contains('json')) return {};
    final d = jsonDecode(r.body);
    return d is Map<String, dynamic> ? d : {};
  }

  String _id(String prefix) => '${prefix}_${(++_seq).toString().padLeft(4, '0')}';
  static int _now() => DateTime.now().millisecondsSinceEpoch ~/ 1000;
  static String _today() => DateTime.now().toIso8601String().substring(0, 10);
  static String _mask(String s) => s.length > 6 ? '${s.substring(0, 4)}•••${s.substring(s.length - 3)}' : s;
  static const _inFlight = ['created', 'pending', 'verifying', 'succeeded', 'post_failed'];

  String? _header(http.Request r, String name) {
    for (final e in r.headers.entries) {
      if (e.key.toLowerCase() == name.toLowerCase()) return e.value;
    }
    return null;
  }

  Map<String, dynamic>? _session(http.Request r) {
    final a = _header(r, 'authorization') ?? '';
    if (!a.startsWith('Bearer ')) return null;
    return sessions[a.substring(7)];
  }

  String _newSession(Map<String, dynamic> s) {
    final t = _id('tok');
    sessions[t] = s;
    return t;
  }

  /// Multipart part names (the document kinds), e.g. `name="id_front"`.
  List<String> _partNames(http.Request r) => RegExp(r'name="([a-z_]+)"')
      .allMatches(latin1.decode(r.bodyBytes, allowInvalid: true))
      .map((m) => m.group(1)!)
      .toList();

  Future<http.Response> handle(http.Request r) async {
    final res = await _handle(r);
    if (r.method != 'GET') onChange?.call();
    return res;
  }

  Future<http.Response> _handle(http.Request r) async {
    if (latency > Duration.zero) await Future<void>.delayed(latency);
    final uri = r.url;
    // Strip any base path (e.g. /mobile/api) before /v1.
    final p = uri.path.substring(uri.path.indexOf('/v1/'));
    try {
      return _route(r.method, p, r) ?? _err(404, 'not_found', 'Not found');
    } catch (e) {
      return _err(500, 'fake_error', 'Fake backend error: $e');
    }
  }

  // ---------------------------------------------------------------- registration helpers

  static const _docLabels = {'id_front': 'ID front', 'id_back': 'ID back', 'passport': 'Passport', 'selfie': 'Selfie', 'other': 'Other'};

  List<String> _requiredDocs(Map<String, dynamic>? details) {
    final type = '${(details?['identification'] as Map?)?['type'] ?? ''}';
    return switch (type) {
      'PASSPORT' => ['passport', 'selfie'],
      'NATIONAL_ID' || 'ALIEN_ID' || 'REFUGEE_ID' || 'DRIVING_PERMIT' => ['id_front', 'id_back', 'selfie'],
      _ => ['id_front', 'selfie'],
    };
  }

  String _accountStatus(Map<String, dynamic> a) {
    final no = a['memberNo'];
    if (no != null && members[no]?['status'] == 'suspended') return 'suspended';
    return switch (a['status']) { 'verified' => 'verified', 'active' => 'active', 'rejected' => 'rejected', _ => 'pending' };
  }

  Map<String, dynamic> _statusView(String id) {
    final a = applications[id]!;
    final details = a['details'] as Map<String, dynamic>?;
    final docs = (a['docs'] as List).cast<String>();
    return {
      'applicationId': id,
      'kind': 'individual',
      'status': a['status'],
      'accountStatus': _accountStatus(a),
      'detailsComplete': details != null,
      'missingDocuments': details == null ? ['selfie'] : _requiredDocs(details).where((k) => !docs.contains(k)).toList(),
      'documents': [
        for (final k in docs)
          {
            'id': docs.indexOf(k) + 1, 'kind': k, 'label': _docLabels[k] ?? k, 'contentType': 'image/jpeg', 'size': 1000,
            'uploadedAt': a['submittedAt'] ?? _now(), 'sentToCore': false,
          },
      ],
      'submittedAt': a['submittedAt'],
      'membershipNumber': a['status'] == 'active' ? a['memberNo'] : null,
      'infoRequest': a['status'] == 'info_requested' ? a['infoRequest'] : null,
      'rejectionReason': a['status'] == 'rejected' ? a['reason'] : null,
    };
  }

  List<Map<String, dynamic>> _checks(Map<String, dynamic> details, List<String> docs) {
    final dob = DateTime.tryParse('${details['dateOfBirth']}');
    final now = DateTime.now();
    var age = dob == null ? 0 : now.year - dob.year;
    if (dob != null && (now.month < dob.month || (now.month == dob.month && now.day < dob.day))) age--;
    final missing = _requiredDocs(details).where((k) => !docs.contains(k)).toList();
    return [
      {'check': 'age', 'ok': age >= 18, 'message': age >= 18 ? 'Age $age.' : 'Applicants must be at least 18 years old (age $age).'},
      {'check': 'documents', 'ok': missing.isEmpty, 'message': missing.isEmpty ? 'Documents uploaded.' : 'Upload: ${missing.join(', ')}.'},
    ];
  }

  /// Registration token (before submit) or the applicant's own session (after).
  (String?, http.Response?) _authoriseApp(String id, http.Request r) {
    if (!applications.containsKey(id)) return (null, _err(404, 'not_found', 'Application not found.'));
    final token = _header(r, 'x-registration-token');
    if (token != null && token.isNotEmpty) {
      if (regTokens[token] == id) return (id, null);
      return (null, _err(401, 'registration_expired', 'Your registration session has ended. Request a new code to continue.'));
    }
    final s = _session(r);
    if (s != null) {
      if (s['app'] == id) return (id, null);
      return (null, _err(404, 'not_found', 'Application not found.'));
    }
    return (null, _err(401, 'registration_expired', 'Verify your phone or email to continue.'));
  }

  /// Demo staff: verify after two checks, approve (member 000000042) after two more.
  void _demoReview(String id) {
    final a = applications[id]!;
    a['checks'] = (a['checks'] as int? ?? 0) + 1;
    final n = a['checks'] as int;
    if (a['status'] == 'submitted' && n >= 2) {
      a['status'] = 'verified';
    } else if (a['status'] == 'verified' && n >= 4) {
      a['status'] = 'active';
      a['memberNo'] = approvedMemberNo;
      final d = (a['details'] as Map?) ?? {};
      members[approvedMemberNo] = {
        'clientId': 42,
        'name': '${d['firstName'] ?? 'New'} ${d['lastName'] ?? 'Member'}',
        'firstName': d['firstName'] ?? 'New',
        'lastName': d['lastName'] ?? 'Member',
        'pin': a['pin'],
        'device': a['device'],
        'status': 'active',
        'category': d['memberCategory'] ?? 'ordinary',
        // Approval raises the joining fee charge and opens a share application for the minimum.
        'joiningOutstanding': 50000,
        'subscriptionOutstanding': 0,
        'shareAccount': {'id': 8, 'active': false, 'shares': 0, 'pending': 1},
      };
    }
  }

  // ---------------------------------------------------------------- routes

  http.Response? _route(String m, String p, http.Request r) {
    RegExpMatch? match(String pattern) => RegExp('^$pattern\$').firstMatch(p);
    RegExpMatch? x;
    final q = r.url.queryParameters;

    // ---------------- public
    if (m == 'GET' && p == '/v1/scheme/public') return _json(200, scheme);
    if (m == 'GET' && p == '/v1/public/announcements') {
      return _json(200, {
        'items': [for (final post in posts.where((e) => e['_public'] == true)) _postView(post, read: false)],
      });
    }
    if (m == 'POST' && p == '/v1/register/start') {
      final b = _body(r);
      final phone = '${b['phone'] ?? ''}'.replaceAll(RegExp(r'\D'), '');
      if (phone.length < 10) return _err(422, 'bad_phone', 'Enter a valid mobile number, e.g. 0772 123456 or +44 7700 900123.');
      final channel = '${b['channel'] ?? 'sms'}';
      final id = 'app_${(++_seq).toRadixString(16).padLeft(20, '0')}';
      applications[id] = {'phone': phone, 'email': b['email'], 'channel': channel, 'status': 'applied', 'docs': <String>[], 'otpSentAt': _now()};
      return _json(200, {
        'applicationId': id, 'status': 'applied', 'channel': channel, 'destination': _mask(phone),
        'expiresIn': 600, 'resendAfter': 60, 'delivery': 'sent',
      });
    }
    if ((x = match(r'/v1/register/([^/]+)/resend')) != null && m == 'POST') {
      final a = applications[x!.group(1)];
      if (a == null) return _err(404, 'not_found', 'Application not found.');
      if (a['status'] != 'applied' && a['status'] != 'otp_verified') {
        return _err(409, 'already_verified', 'This application is already submitted. Sign in with your PIN.');
      }
      final wait = (a['otpSentAt'] as int) + 60 - _now();
      if (wait > 0) return _err(429, 'resend_too_soon', 'Wait $wait seconds before asking for another code.');
      a['otpSentAt'] = _now();
      return _json(200, {
        'applicationId': x.group(1), 'channel': a['channel'], 'destination': _mask('${a['phone']}'),
        'expiresIn': 600, 'resendAfter': 60, 'delivery': 'sent',
      });
    }
    if ((x = match(r'/v1/register/([^/]+)/verify')) != null && m == 'POST') {
      final id = x!.group(1)!;
      final a = applications[id];
      if (a == null) return _err(404, 'not_found', 'Application not found.');
      if (a['status'] != 'applied' && a['status'] != 'otp_verified') {
        return _err(409, 'already_verified', 'This application is already submitted. Sign in with your PIN.');
      }
      if ('${_body(r)['code']}'.replaceAll(RegExp(r'\D'), '') != otp) {
        return _err(401, 'bad_code', 'That code is not correct. 4 attempts left.');
      }
      a['status'] = 'otp_verified';
      regTokens.removeWhere((_, v) => v == id);
      final t = 'rt_${(++_seq).toString().padLeft(8, '0')}';
      regTokens[t] = id;
      return _json(200, {'applicationId': id, 'status': 'otp_verified', 'registrationToken': t, 'expiresAt': _now() + 3600});
    }
    if ((x = match(r'/v1/register/([^/]+)/documents')) != null && m == 'POST') {
      final (id, err) = _authoriseApp(x!.group(1)!, r);
      if (err != null) return err;
      final a = applications[id]!;
      if (a['status'] != 'otp_verified' && a['status'] != 'info_requested') {
        return _err(409, 'not_editable', 'This application can no longer be changed.');
      }
      final kinds = _partNames(r).map((k) => k == 'photo' ? 'selfie' : k).where(_docLabels.containsKey).toList();
      if (kinds.isEmpty) return _err(422, 'no_files', 'Attach at least one document.');
      final docs = a['docs'] as List<String>;
      for (final k in kinds) {
        if (!docs.contains(k)) docs.add(k);
      }
      return _json(200, _statusView(id!));
    }
    if ((x = match(r'/v1/register/([^/]+)/submit')) != null && m == 'POST') {
      final (id, err) = _authoriseApp(x!.group(1)!, r);
      if (err != null) return err;
      final a = applications[id]!;
      if (a['status'] != 'otp_verified' && a['status'] != 'info_requested') {
        return _err(409, 'not_editable', 'This application has already been submitted.');
      }
      final b = _body(r);
      final version = (scheme['terms'] as Map)['version'];
      if (b['acceptTerms'] != version) return _err(422, 'terms_outdated', 'Read and accept the current membership terms (version $version).');
      if (b['acceptPrivacy'] != true || b['acceptRules'] != true) {
        return _err(422, 'terms_required', 'You must accept the Scheme rules and the privacy policy.');
      }
      final details = a['details'] as Map<String, dynamic>?;
      if (details == null) return _err(422, 'details_missing', 'Complete your personal details first.');
      final first = a['status'] == 'otp_verified';
      if (first && (b['pin'] == null || b['deviceKey'] == null)) return _err(422, 'pin_required', 'Choose a 4-digit PIN for this phone.');
      final checks = _checks(details, (a['docs'] as List).cast<String>());
      final failed = checks.where((c) => c['ok'] != true).toList();
      if (failed.isNotEmpty) {
        return _json(422, {'code': 'not_eligible', 'message': failed.map((c) => c['message']).join(' '), 'checks': checks});
      }
      String? token;
      if (first) {
        a
          ..['pin'] = b['pin']
          ..['device'] = b['deviceKey'];
        token = _newSession({'kind': 'applicant', 'app': id});
      }
      a
        ..['status'] = 'submitted'
        ..['submittedAt'] = _now()
        ..['infoRequest'] = null
        ..['checks'] = 0;
      regTokens.removeWhere((_, v) => v == id);
      return _json(200, {..._statusView(id!), 'token': ?token, if (token != null) 'idleSeconds': 300});
    }
    if ((x = match(r'/v1/register/([^/]+)/status')) != null && m == 'GET') {
      final (id, err) = _authoriseApp(x!.group(1)!, r);
      if (err != null) return err;
      _demoReview(id!);
      return _json(200, _statusView(id));
    }
    if (m == 'POST' && p == '/v1/register/login') {
      final b = _body(r);
      var id = b['applicationId'] as String?;
      if (id == null && b['phone'] != null) {
        // Like the gateway's normalize_phone: a local 0… number is Ugandan (+256).
        var phone = '${b['phone']}'.replaceAll(RegExp(r'\D'), '');
        if (phone.startsWith('0')) phone = '256${phone.substring(1)}';
        for (final e in applications.entries) {
          if (e.value['phone'] == phone && e.value['pin'] != null) id = e.key;
        }
      }
      final a = id == null ? null : applications[id];
      if (a == null || a['pin'] == null) return _err(401, 'not_registered', 'We could not find a submitted application for these details.');
      if (_accountStatus(a) == 'suspended') return _err(423, 'suspended', 'Your membership is suspended. Contact the Scheme office.');
      if (a['status'] == 'rejected') return _err(423, 'rejected', 'Your application was not approved. Contact the Scheme office.');
      if (a['device'] != b['deviceKey']) {
        return _err(401, 'device_not_registered', 'This phone is not the one registered for your application. Contact the Scheme office.');
      }
      if (a['pin'] != b['pin']) return _err(401, 'wrong_pin', 'Wrong PIN. Try again.');
      final active = a['status'] == 'active';
      return _json(200, {
        'token': _newSession(active ? {'kind': 'member', 'memberNo': a['memberNo'], 'app': id} : {'kind': 'applicant', 'app': id}),
        'idleSeconds': 300,
        'status': a['status'],
        'accountStatus': _accountStatus(a),
        'membershipNumber': active ? a['memberNo'] : null,
      });
    }
    if ((x = match(r'/v1/register/([^/]+)')) != null && m == 'PUT') {
      final (id, err) = _authoriseApp(x!.group(1)!, r);
      if (err != null) return err;
      final a = applications[id]!;
      if (a['status'] != 'otp_verified' && a['status'] != 'info_requested') {
        return _err(409, 'not_editable', 'This application can no longer be changed.');
      }
      final b = _body(r);
      for (final k in const ['firstName', 'lastName', 'dateOfBirth', 'gender', 'nationality', 'phone', 'residentialAddress', 'nextOfKin', 'memberCategory', 'identification']) {
        if (b[k] == null) return _invalid(k, 'Field required');
      }
      final phone = '${b['phone']}'.replaceAll(RegExp(r'\D'), '');
      if (a['channel'] == 'sms' && phone != a['phone']) {
        return _err(422, 'phone_mismatch', 'Use the phone number you verified, or start again with the new number.');
      }
      a['details'] = {...b, 'phone': phone};
      return _json(200, {..._statusView(id!), 'checks': _checks(a['details'] as Map<String, dynamic>, (a['docs'] as List).cast<String>())});
    }

    // ---------------- auth
    if (m == 'POST' && p == '/v1/auth/activate') {
      final b = _body(r);
      final no = '${b['memberNo']}'.padLeft(9, '0');
      final mem = members[no];
      if (mem == null || '${b['code']}'.replaceAll(RegExp(r'\D'), '') != activationCode) {
        return _err(401, 'bad_activation', 'Member number or activation code is not valid.');
      }
      if (mem['status'] == 'suspended') return _err(423, 'suspended', 'Your membership is suspended. Contact the Scheme office.');
      mem
        ..['pin'] = b['pin']
        ..['device'] = b['deviceKey'];
      return _json(200, {'token': _newSession({'kind': 'member', 'memberNo': no}), 'idleSeconds': 300, 'memberNo': no, 'firstName': mem['firstName']});
    }
    if (m == 'POST' && p == '/v1/auth/login') {
      final b = _body(r);
      final mem = members['${b['memberNo']}'];
      if (mem == null || mem['pin'] == null) return _err(401, 'not_registered', 'This device is not registered. Activate it with a code.');
      if (mem['status'] == 'suspended') return _err(423, 'suspended', 'Your membership is suspended. Contact the Scheme office.');
      if (mem['device'] != b['deviceKey']) return _err(401, 'device_not_registered', 'This device is not the one registered for your account.');
      if (mem['pin'] != b['pin']) return _err(401, 'wrong_pin', 'Wrong PIN. Try again.');
      return _json(200, {'token': _newSession({'kind': 'member', 'memberNo': b['memberNo']}), 'idleSeconds': 300});
    }

    // ---------------- everything below needs a session
    final s = _session(r);
    if (s == null) return _err(401, 'session_expired', 'Your session has ended. Enter your PIN to continue.');
    // An applicant whose application was approved is a member now (same session, as in the gateway).
    if (s['kind'] == 'applicant' && applications[s['app']]?['status'] == 'active') {
      s
        ..['kind'] = 'member'
        ..['memberNo'] = applications[s['app']]!['memberNo'];
    }
    final member = s['kind'] == 'member' ? members[s['memberNo']] : null;
    final app = s['app'] == null ? null : applications[s['app']];

    // applicant_ctx routes (applicants and members)
    if (m == 'GET' && p == '/v1/register/me') {
      if (app == null) return _json(200, {'applicationId': null, 'status': 'active', 'accountStatus': member?['status'] ?? 'active'});
      _demoReview(s['app'] as String);
      return _json(200, _statusView(s['app'] as String));
    }
    if (m == 'GET' && p == '/v1/profile') return _json(200, _profile(s, member, app));
    if (m == 'POST' && p == '/v1/profile/change-requests') return _profileChange(_body(r), member);
    if (m == 'POST' && p == '/v1/profile/documents') {
      final kinds = _partNames(r).where((k) => const ['id_front', 'id_back', 'passport', 'other'].contains(k)).toList();
      if (kinds.isEmpty) return _err(422, 'no_files', 'Attach at least one document.');
      final id = profileRequests.length + 1;
      profileRequests.add({'id': id, 'kind': 'id_document', 'status': 'pending', 'createdAt': _now(), 'reason': null});
      return _json(200, {'applied': [], 'requests': [id], 'pending': _pendingRequests()});
    }
    if (m == 'POST' && p == '/v1/auth/logout') {
      sessions.removeWhere((k, v) => identical(v, s));
      return _json(200, {'ok': true});
    }

    // member_ctx: active members only
    if (member == null) return _err(423, 'locked', 'Mobile banking is not active for this account. Visit your branch.');
    if (member['status'] == 'suspended') return _err(423, 'suspended', 'Your membership is suspended. Contact the Scheme office.');
    return _memberRoute(m, p, r, q, s, member);
  }

  http.Response? _memberRoute(String m, String p, http.Request r, Map<String, String> q, Map<String, dynamic> s, Map<String, dynamic> member) {
    RegExpMatch? match(String pattern) => RegExp('^$pattern\$').firstMatch(p);
    RegExpMatch? x;

    if (m == 'POST' && p == '/v1/auth/pin') {
      final b = _body(r);
      if (member['pin'] != b['currentPin']) return _err(401, 'wrong_pin', 'Your current PIN is not correct.');
      member['pin'] = b['newPin'];
      return _json(200, {'ok': true});
    }
    if (m == 'POST' && p == '/v1/auth/deregister') {
      member['pin'] = null;
      member['device'] = null;
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/me') {
      return _json(200, {
        'member': {
          'clientId': member['clientId'], 'memberNo': s['memberNo'], 'name': member['name'], 'firstName': member['firstName'],
          'office': 'Head Office', 'mobile': '2567•••203', 'device': 'This device',
        },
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
    if (m == 'GET' && p == '/v1/savings/summary') return _json(200, _savingsSummary());
    if (m == 'GET' && p == '/v1/shares') return _json(200, _shares(member));
    if (m == 'GET' && p == '/v1/obligations') return _json(200, _obligations(s['memberNo'] as String, member));

    // ---------------- payments (the app offers card only; the gateway also knows mtn, airtel, bank)
    if (m == 'POST' && p == '/v1/payments') return _createPayment(_body(r), s, member);
    if ((x = match(r'/v1/payments/([^/]+)')) != null && m == 'GET') {
      final i = intents[x!.group(1)];
      if (i == null || i['clientId'] != member['clientId']) return _err(404, 'not_found', 'Payment not found.');
      _advance(i);
      return _json(200, _intentView(i));
    }
    if (m == 'GET' && p == '/v1/payments') {
      final list = intents.values
          .where((i) => i['clientId'] == member['clientId'] && (q['purpose'] == null || i['purpose'] == q['purpose']) && (q['status'] == null || i['status'] == q['status']))
          .map(_intentView)
          .toList()
          .reversed
          .toList();
      return _json(200, {'items': list, 'total': list.length});
    }
    if ((x = match(r'/v1/receipts/([^/]+)\.pdf')) != null && m == 'GET') {
      final i = intents[x!.group(1)];
      if (i == null || i['status'] != 'posted') return _err(404, 'not_found', 'Receipt not found.');
      return _pdf('Receipt ${i['receiptNo']}');
    }
    if (m == 'GET' && p == '/v1/statements.pdf') {
      final type = q['accountType'];
      if (!const ['savings', 'share', 'loan'].contains(type)) return _err(422, 'bad_account_type', 'accountType must be savings, share or loan.');
      if (q['childId'] != null && type == 'loan') return _err(422, 'bad_account_type', "Children's statements cover savings and shares.");
      return _pdf('Statement $type ${q['from']}..${q['to']}');
    }
    if ((x = match(r'/v1/statements/institution/(\d+)\.pdf')) != null && m == 'GET') {
      if (!institutions.any((i) => '${i['id']}' == x!.group(1))) return _err(404, 'not_found', 'Institution not found.');
      return _pdf('Institution statement ${q['from']}..${q['to']}');
    }

    // ---------------- children
    if (m == 'GET' && p == '/v1/children') {
      return _json(200, {
        'children': [
          for (final c in children)
            {
              ..._childCore(c),
              'transition': _transition(c),
              if (c['status'] == 'active') 'balance': c['balance'],
              if (c['status'] == 'active') 'shares': c['shares'],
            },
        ],
      });
    }
    if (m == 'POST' && p == '/v1/children') {
      final b = _body(r);
      final docs = (b['documents'] as List? ?? const []).whereType<Map>().toList();
      final kinds = docs.map((d) => '${d['kind']}').toSet();
      if (!kinds.any((k) => const ['birth_certificate', 'national_id', 'passport'].contains(k))) {
        return _err(422, 'identity_document_required', "Attach the child's birth certificate (or national ID / passport).");
      }
      if (b['relationship'] == 'guardian' && !kinds.contains('guardianship_proof')) {
        return _err(422, 'guardianship_proof_required', 'Attach proof of legal guardianship (court order or letter of administration).');
      }
      final c = <String, dynamic>{
        'clientId': 300 + children.length, 'firstName': b['firstName'], 'lastName': b['lastName'], 'dob': b['dateOfBirth'],
        'status': 'submitted', 'relationship': b['relationship'], 'savingsId': null, 'shareId': null, 'balance': 0.0, 'shares': 0,
        'pendingShares': 0, 'transactions': <Map<String, dynamic>>[],
      };
      children.add(c);
      return _json(200, _childDetail(c));
    }
    if ((x = match(r'/v1/children/(\d+)')) != null && m == 'GET') {
      final c = children.where((c) => '${c['clientId']}' == x!.group(1));
      return c.isEmpty ? _err(404, 'not_found', 'Child not found.') : _json(200, _childDetail(c.first));
    }
    if ((x = match(r'/v1/children/(\d+)/documents')) != null && m == 'POST') {
      if (!children.any((c) => '${c['clientId']}' == x!.group(1))) return _err(404, 'not_found', 'Child not found.');
      return _json(200, {'documents': []});
    }

    // ---------------- institutions and approvals
    if (m == 'GET' && p == '/v1/institutions') {
      return _json(200, {
        'institutions': [
          for (final i in institutions)
            {
              ..._orgCore(i),
              'myRole': {
                'representative': (i['myRole'] as Map)['representative'],
                'signatory': (i['myRole'] as Map)['signatory'],
                'member': (i['myRole'] as Map)['member'],
              },
            },
        ],
      });
    }
    if ((x = match(r'/v1/institutions/(\d+)')) != null && m == 'GET') {
      final f = institutions.where((i) => '${i['id']}' == x!.group(1));
      if (f.isEmpty) return _err(404, 'not_found', 'Institution not found.');
      final i = f.first;
      return _json(200, {
        ..._orgCore(i),
        'registrationNo': null,
        'people': [],
        'documents': [],
        'flags': [],
        'pendingApprovals': approvals.where((a) => (a['institution'] as Map)['id'] == i['id'] && a['status'] == 'pending').length,
        'myRole': i['myRole'],
        'savings': {
          'id': i['savingsId'], 'accountNo': '000000441', 'product': 'Group savings', 'balance': i['balance'], 'available': i['balance'],
          'currency': 'UGX', 'status': 'Active', 'active': true, 'transactions': i['transactions'],
        },
        'shares': {'id': i['shareId'], 'accountNo': '000000551', 'product': 'Shares', 'shares': i['shares'], 'pendingShares': 0, 'status': 'Active', 'purchases': []},
      });
    }
    if (m == 'GET' && p == '/v1/approvals') {
      final all = q['all'] == 'true';
      return _json(200, {'approvals': approvals.where((a) => all || (a['status'] == 'pending' && a['myVote'] == null)).toList()});
    }
    if ((x = match(r'/v1/approvals/([^/]+)/(approve|reject)')) != null && m == 'POST') {
      final f = approvals.where((a) => a['id'] == x!.group(1));
      if (f.isEmpty) return _err(404, 'not_found', 'Request not found.');
      final a = f.first;
      if (a['status'] != 'pending') return _err(409, 'not_pending', 'This request has already been decided.');
      if (a['myVote'] != null) return _err(409, 'already_voted', 'You have already responded to this request.');
      if (_body(r)['pin'] != member['pin']) return _err(401, 'wrong_pin', 'Wrong PIN. Try again.');
      final approve = x!.group(2) == 'approve';
      a['myVote'] = approve ? 'approve' : 'reject';
      (a['votes'] as List).add({'clientId': member['clientId'], 'decision': a['myVote'], 'at': _now()});
      if (approve) {
        a['approvals'] = (a['approvals'] as int) + 1;
        if ((a['approvals'] as int) >= (a['required'] as int)) {
          a['status'] = 'executed';
          a['executedAt'] = _now();
        }
      } else {
        a['status'] = 'rejected';
      }
      return _json(200, a);
    }

    // ---------------- content
    if (m == 'GET' && (p == '/v1/announcements' || p == '/v1/education')) {
      final cats = p == '/v1/education'
          ? const ['education']
          : (q['category'] != null ? [q['category']!] : const ['announcement', 'opportunity', 'agm_notice']);
      final items = posts.where((e) => cats.contains(e['category'])).map((e) => _postView(e, read: readPosts.contains(e['id']))).toList();
      return _json(200, {'items': items, 'total': items.length, 'unread': items.where((e) => e['read'] != true).length});
    }
    if ((x = match(r'/v1/announcements/(\d+)/read')) != null && m == 'POST') {
      readPosts.add(int.parse(x!.group(1)!));
      return _json(200, {'ok': true});
    }
    if ((x = match(r'/v1/announcements/(\d+)')) != null && m == 'GET') {
      final f = posts.where((e) => '${e['id']}' == x!.group(1));
      return f.isEmpty ? _err(404, 'not_found', 'Not found.') : _json(200, _postView(f.first, read: readPosts.contains(f.first['id'])));
    }

    // ---------------- engagement
    if (m == 'GET' && p == '/v1/support/enquiries') {
      return _json(200, {'items': enquiries.map((e) => _enquiryView(e)).toList(), 'slaHours': 24});
    }
    if (m == 'POST' && p == '/v1/support/enquiries') {
      final b = _body(r);
      if ('${b['subject'] ?? ''}'.trim().length < 3) return _invalid('subject', 'String should have at least 3 characters');
      if (!const ['payments', 'membership', 'shares', 'savings', 'statements', 'app', 'other'].contains(b['category'] ?? 'other')) {
        return _err(422, 'bad_category', 'Choose a category.');
      }
      final t = _now();
      final e = <String, dynamic>{
        'id': enquiries.length + 1, 'subject': b['subject'], 'category': b['category'] ?? 'other', 'status': 'open',
        'createdAt': t, 'updatedAt': t, 'lastMessageAt': t, 'lastAuthor': 'member',
        'messages': <Map<String, dynamic>>[
          {'id': 1, 'author': 'member', 'body': b['message'], 'internal': false, 'createdAt': t, 'attachments': []},
        ],
      };
      enquiries.insert(0, e);
      return _json(200, _enquiryView(e, messages: true));
    }
    if ((x = match(r'/v1/support/enquiries/(\d+)')) != null && m == 'GET') {
      final f = enquiries.where((e) => '${e['id']}' == x!.group(1));
      return f.isEmpty ? _err(404, 'not_found', 'Enquiry not found.') : _json(200, _enquiryView(f.first, messages: true));
    }
    if ((x = match(r'/v1/support/enquiries/(\d+)/messages')) != null && m == 'POST') {
      final f = enquiries.where((e) => '${e['id']}' == x!.group(1));
      if (f.isEmpty) return _err(404, 'not_found', 'Enquiry not found.');
      final e = f.first;
      final msgs = e['messages'] as List;
      msgs.add({'id': msgs.length + 1, 'author': 'member', 'body': _body(r)['message'], 'internal': false, 'createdAt': _now(), 'attachments': []});
      e['lastMessageAt'] = _now();
      e['lastAuthor'] = 'member';
      return _json(200, _enquiryView(e, messages: true));
    }
    if (m == 'GET' && p == '/v1/goals') return _json(200, {'items': goals.map(_goalView).toList()});
    if (m == 'POST' && p == '/v1/goals') {
      final b = _body(r);
      if ((b['targetAmount'] as num? ?? 0) < 1000) return _invalid('targetAmount', 'Input should be greater than or equal to 1000');
      final d = DateTime.tryParse('${b['targetDate']}');
      if (d == null || !d.isAfter(DateTime.now())) return _err(422, 'bad_date', 'Choose a target date in the future.');
      final g = <String, dynamic>{
        'id': goals.fold<int>(0, (a, g) => (g['id'] as int) > a ? g['id'] as int : a) + 1,
        'name': b['name'], 'targetAmount': b['targetAmount'], 'targetDate': b['targetDate'], 'savingsAccountId': b['savingsAccountId'],
        'saved': 0.0, 'createdAt': DateTime.now().toUtc().toIso8601String(), 'archived': false,
      };
      goals.add(g);
      return _json(200, _goalView(g));
    }
    if ((x = match(r'/v1/goals/(\d+)')) != null && m == 'DELETE') {
      goals.removeWhere((g) => '${g['id']}' == x!.group(1));
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/member-card') {
      return _json(200, {
        'name': member['name'], 'memberNo': s['memberNo'], 'status': member['status'], 'validUntil': '2027-12-31',
        'memberSince': '2026-10-01', 'photoUrl': null, 'scheme': {'name': 'Zera Covenant Scheme', 'short': 'Zera'},
        'qr': 'ZCS1.${s['memberNo']}.demo-signature', 'issuedAt': DateTime.now().toUtc().toIso8601String(),
      });
    }
    if (p == '/v1/devices/push-token' && (m == 'POST' || m == 'DELETE')) {
      final b = _body(r);
      final token = '${b['token'] ?? ''}';
      if (token.length < 20) return _invalid('token', 'String should have at least 20 characters');
      if (m == 'POST') {
        if (!const ['android', 'ios', 'web'].contains(b['platform'])) return _invalid('platform', "String should match pattern '^(android|ios|web)\$'");
        pushTokens.add(token);
        return _json(200, {'ok': true, 'pushMode': 'log'});
      }
      pushTokens.remove(token);
      return _json(200, {'ok': true});
    }
    if (m == 'GET' && p == '/v1/notifications/preferences') return _json(200, _prefsView());
    if (m == 'PUT' && p == '/v1/notifications/preferences') {
      final body = (_body(r)['preferences'] as Map?) ?? {};
      for (final e in body.entries) {
        if (!prefs.containsKey(e.key)) return _err(422, 'bad_category', 'Unknown notification category ${e.key}.');
        for (final c in (e.value as Map).entries) {
          if (!const ['sms', 'whatsapp', 'push', 'email'].contains(c.key)) return _err(422, 'bad_channel', 'Unknown channel ${c.key}.');
          if (e.key == 'security' && c.key == 'sms' && c.value == false) return _err(422, 'locked', 'Security SMS alerts cannot be turned off.');
        }
      }
      for (final e in body.entries) {
        for (final c in (e.value as Map).entries) {
          prefs[e.key]![c.key as String] = c.value == true;
        }
      }
      return _json(200, _prefsView());
    }
    return null;
  }

  // ---------------------------------------------------------------- views

  Map<String, dynamic> _postView(Map<String, dynamic> post, {required bool read}) {
    final out = Map<String, dynamic>.of(post)..remove('_public');
    out['read'] = read;
    return out;
  }

  List<Map<String, dynamic>> _pendingRequests() => [
        for (final r in profileRequests.where((r) => r['status'] == 'pending'))
          {'id': r['id'], 'kind': r['kind'], 'status': r['status'], 'createdAt': r['createdAt'], 'reason': r['reason']},
      ];

  http.Response _profileChange(Map<String, dynamic> b, Map<String, dynamic>? member) {
    final kind = '${b['kind']}';
    final changes = (b['changes'] as Map?) ?? {};
    final applied = <String>[], requests = <int>[];
    int request(String k) {
      final id = profileRequests.length + 1;
      profileRequests.add({'id': id, 'kind': k, 'status': 'pending', 'createdAt': _now(), 'reason': null, 'changes': changes});
      return id;
    }

    switch (kind) {
      case 'contact':
        if (changes['email'] == null && changes['phone'] == null) return _err(422, 'bad_changes', 'Enter a new email address or phone number.');
        if (changes['email'] != null) {
          member?['email'] = changes['email'];
          applied.add('email');
        }
        if (changes['phone'] != null) requests.add(request('phone'));
      case 'address':
        if ('${changes['street'] ?? ''}'.length < 2 || '${changes['district'] ?? ''}'.length < 2 || '${changes['country'] ?? ''}'.length != 2) {
          return _err(422, 'bad_changes', 'Check the details you entered and try again.');
        }
        member?['address'] = changes;
        applied.add('address');
      case 'next_of_kin' || 'identity' || 'identification':
        requests.add(request(kind));
      default:
        return _invalid('kind', "Input should be 'contact', 'address', 'next_of_kin', 'identity' or 'identification'");
    }
    return _json(200, {'applied': applied, 'requests': requests, 'pending': _pendingRequests()});
  }

  Map<String, dynamic> _profile(Map<String, dynamic> s, Map<String, dynamic>? member, Map<String, dynamic>? app) {
    final d = (app?['details'] as Map?) ?? const {};
    final addr = (member?['address'] as Map?) ?? (d['residentialAddress'] as Map?) ?? {'street': 'Plot 4, Kira Road', 'district': 'Kampala', 'country': 'UG'};
    final kin = (d['nextOfKin'] as Map?) ?? {'name': 'Peter Nakato', 'relationship': 'spouse', 'phone': '256701000111'};
    final ident = (d['identification'] as Map?) ?? {'type': 'NATIONAL_ID', 'number': 'CF90012345ABCD'};
    final number = '${ident['number']}';
    return {
      'clientId': member?['clientId'] ?? 100,
      'membershipNumber': member != null ? s['memberNo'] : null,
      'accountStatus': member?['status'] ?? (app == null ? 'pending' : _accountStatus(app)),
      'firstName': member?['firstName'] ?? d['firstName'],
      'middleName': d['middleName'],
      'lastName': member?['lastName'] ?? d['lastName'],
      'displayName': member?['name'] ?? '${d['firstName'] ?? ''} ${d['lastName'] ?? ''}'.trim(),
      'dateOfBirth': d['dateOfBirth'] ?? '1990-05-17',
      'gender': d['gender'] ?? 'female',
      'phone': _mask('${d['phone'] ?? '256772441203'}'),
      'email': member?['email'] ?? d['email'] ?? 'grace@example.com',
      'nationality': d['nationality'] ?? 'UG',
      'address': {'street': addr['street'], 'district': addr['district'], 'country': addr['country']},
      'memberCategory': member?['category'] ?? d['memberCategory'] ?? 'ordinary',
      'nextOfKin': [
        {'name': kin['name'], 'relationship': kin['relationship'], 'phone': _mask('${kin['phone']}')},
      ],
      'identification': [
        {'type': ident['type'], 'number': number.length > 4 ? '•••${number.substring(number.length - 4)}' : number, 'expiry': ident['expiry'], 'status': 'Active'},
      ],
      'requests': _pendingRequests(),
    };
  }

  Map<String, dynamic> _savingsSummary() => {
        'currency': 'UGX',
        'totalBalance': savingsBalance,
        'cumulativeDeposits': savingsTxns.where((t) => t['credit'] == true).fold<double>(0, (a, t) => a + (t['amount'] as num)),
        'interestEarned': {'total': 0, 'ytd': 0, 'taxWithheld': 0, 'year': DateTime.now().year},
        'accounts': [
          {
            'id': 1, 'accountNo': '000000101', 'product': 'Member savings', 'category': 'member', 'balance': savingsBalance, 'available': savingsBalance,
            'totalDeposits': savingsBalance, 'totalWithdrawals': 0, 'interest': {'total': 0, 'ytd': 0, 'taxWithheld': 0},
            'activatedOn': '2026-10-01', 'lockedUntil': null, 'eligibleOn': '2027-04-01',
          },
        ],
        'thisMonth': {'month': _today().substring(0, 7), 'deposited': paidThisMonth, 'minimum': 20000, 'met': paidThisMonth >= 20000, 'applies': true},
        'commencedOn': '2026-10-01',
        'eligibleOn': '2027-04-01',
        'eligible': false,
        'pendingPayments': [],
      };

  int _maxShares(Map<String, dynamic> member) =>
      ((scheme['shares'] as Map)['maxShares'] as Map)[member['category'] == 'founder' ? 'founder' : 'ordinary'] as int;

  Map<String, dynamic> _shares(Map<String, dynamic> member) {
    final acc = member['shareAccount'] as Map;
    final kind = member['category'] == 'founder' ? 'founder' : 'ordinary';
    final active = acc['active'] == true;
    final held = acc['shares'] as int;
    final pendingIntents = intents.values
        .where((i) => i['clientId'] == member['clientId'] && i['purpose'] == 'share_purchase' && _inFlight.contains(i['status']))
        .map((i) => {'id': i['id'], 'purpose': i['purpose'], 'amount': i['amount'], 'channel': i['channel'], 'status': i['status'], 'created_at': i['createdAt']})
        .toList();
    return {
      'currency': 'UGX',
      'unitPrice': 50000,
      'totalShares': active ? held : 0,
      'totalValue': active ? held * 50000.0 : 0.0,
      'minRequired': 1,
      'maxAllowed': _maxShares(member),
      'kind': kind,
      'purchasesOpen': true,
      'accounts': [
        {
          'id': acc['id'], 'accountNo': '00000070${acc['id']}', 'product': kind == 'founder' ? 'Founder shares' : 'Ordinary shares', 'productId': 1,
          'kind': kind, 'status': active ? 'Active' : 'Submitted and pending approval', 'active': active, 'shares': held, 'pendingShares': acc['pending'],
          'unitPrice': 50000.0, 'value': held * 50000.0, 'paidUp': held * 50000.0, 'limit': _maxShares(member),
          'purchases': member['clientId'] == 1 ? sharePurchases : [],
          'pending': [],
        },
      ],
      'pendingPayments': pendingIntents,
    };
  }

  Map<String, dynamic> _obligations(String memberNo, Map<String, dynamic> member) {
    final joining = (member['joiningOutstanding'] as num).toDouble();
    final sub = (member['subscriptionOutstanding'] as num).toDouble();
    final acc = member['shareAccount'] as Map;
    final held = acc['active'] == true ? acc['shares'] as int : 0;
    final met = paidThisMonth >= 20000;
    final subStatus = sub > 0 ? 'due' : 'paid';
    final actions = [
      if (joining > 0) {'kind': 'joining_fee', 'amount': joining},
      if (sub > 0) {'kind': 'annual_subscription', 'amount': sub, 'dueDate': '2027-01-01', 'status': subStatus},
      if (held < 1) {'kind': 'shares', 'shares': 1 - held, 'amount': (1 - held) * 50000},
      if (!met) {'kind': 'savings', 'amount': 20000 - paidThisMonth, 'month': _today().substring(0, 7)},
    ];
    return {
      'clientId': member['clientId'],
      'memberNo': memberNo,
      'name': member['name'],
      'memberType': member['category'],
      'joinedOn': '2026-10-01',
      'currency': 'UGX',
      'asOf': _today(),
      'status': actions.any((a) => a['kind'] != 'savings') ? 'action_needed' : 'good_standing',
      'joiningFee': {'status': joining > 0 ? 'outstanding' : 'paid', 'amount': 50000, 'paid': 50000 - joining, 'outstanding': joining, 'dueDate': '2026-10-01'},
      'subscription': {
        'status': subStatus, 'amount': 20000, 'renewalMonths': 12, 'graceDays': 30, 'periodStart': sub > 0 ? '2027-01-01' : '2026-01-01',
        'periodEnd': sub > 0 ? '2027-12-31' : '2026-12-31', 'dueDate': '2027-01-01', 'graceEndsOn': '2027-01-31',
        'renewalDate': sub > 0 ? '2027-01-01' : '2028-01-01', 'outstanding': sub, 'arrears': 0,
        'dueCharges': [if (sub > 0) {'chargeId': 902, 'dueDate': '2027-01-01', 'amount': sub}],
      },
      'shares': {'held': held, 'pending': acc['pending'], 'required': 1, 'limit': _maxShares(member), 'kind': member['category'], 'unitPrice': 50000, 'status': held < 1 ? 'below_minimum' : 'ok'},
      'savings': {
        'applies': true, 'monthlyMinimum': 20000, 'month': _today().substring(0, 7), 'thisMonth': paidThisMonth, 'metThisMonth': met,
        'shortfallThisMonth': met ? 0 : 20000 - paidThisMonth, 'months': [], 'missedMonths': 0, 'lastDepositOn': '2026-12-02', 'inactive': false,
        'commencedOn': '2026-10-01', 'eligibilityMonths': 6, 'eligibleOn': '2027-04-01', 'eligible': false,
      },
      'actions': actions,
    };
  }

  Map<String, dynamic> _childCore(Map<String, dynamic> c) {
    final dob = DateTime.parse('${c['dob']}');
    return {
      'clientId': c['clientId'], 'firstName': c['firstName'], 'displayName': '${c['firstName']} ${c['lastName']}', 'dateOfBirth': c['dob'],
      'ageYears': DateTime.now().year - dob.year, 'status': c['status'], 'savingsId': c['savingsId'], 'shareId': c['shareId'],
    };
  }

  Map<String, dynamic> _transition(Map<String, dynamic> c) {
    final dob = DateTime.parse('${c['dob']}');
    final adult = DateTime(dob.year + 18, dob.month, dob.day);
    return {
      'adultOn': adult.toIso8601String().substring(0, 10), 'daysLeft': adult.difference(DateTime.now()).inDays,
      'noticeSentAt': null, 'dueAt': null, 'handoverStartedAt': null, 'transitionedAt': null,
    };
  }

  Map<String, dynamic> _childDetail(Map<String, dynamic> c) {
    final live = c['status'] == 'active';
    final first = '${c['firstName']}', last = '${c['lastName']}';
    return {
      ..._childCore(c),
      'guardians': [
        {'clientId': 1, 'name': 'Grace', 'accountNo': null, 'relationship': c['relationship'], 'status': live ? 'active' : 'pending'},
      ],
      'documents': [],
      'flags': [],
      'transition': _transition(c),
      'restrictions': {'withdrawalsAllowed': false, 'withdrawalNeedsStaffApproval': true, 'contributionsFrom': 'guardians'},
      if (live)
        'savings': {
          'id': c['savingsId'], 'accountNo': '000000221', 'product': 'Junior savings', 'balance': c['balance'], 'available': c['balance'],
          'currency': 'UGX', 'status': 'Active', 'active': true, 'transactions': c['transactions'],
        },
      if (live)
        'shares': {'id': c['shareId'], 'accountNo': '000000331', 'product': 'Shares', 'shares': c['shares'], 'pendingShares': c['pendingShares'], 'status': 'Active', 'purchases': []},
      'profile': {
        'type': 'child', 'clientId': c['clientId'], 'displayName': '$first $last', 'firstName': first,
        'initials': '${first.isEmpty ? '' : first[0]}${last.isEmpty ? '' : last[0]}'.toUpperCase(), 'guardianRelationship': c['relationship'],
        'actions': {'deposit': live, 'buyShares': live && c['shareId'] != null, 'withdraw': false, 'startHandover': false},
        'payment': {'savingsPurpose': 'child_savings_deposit', 'savingsTargetId': c['savingsId'], 'sharePurpose': 'share_purchase', 'shareTargetId': c['shareId']},
      },
    };
  }

  Map<String, dynamic> _orgCore(Map<String, dynamic> i) => {
        'id': i['id'], 'kind': i['kind'], 'category': i['category'], 'name': i['name'], 'status': i['status'],
        'approvalsRequired': i['approvalsRequired'], 'fineractClientId': null, 'fineractGroupId': 61, 'savingsId': i['savingsId'],
        'shareId': i['shareId'], 'createdAt': 1759300000,
      };

  Map<String, dynamic> _enquiryView(Map<String, dynamic> e, {bool messages = false}) {
    final out = Map<String, dynamic>.of(e)..remove('messages');
    out['ref'] = 'ENQ-${'${e['id']}'.padLeft(6, '0')}';
    if (messages) out['messages'] = e['messages'];
    return out;
  }

  Map<String, dynamic> _goalView(Map<String, dynamic> g) {
    final target = (g['targetAmount'] as num).toDouble();
    final saved = (g['saved'] as num).toDouble();
    final td = DateTime.parse('${g['targetDate']}');
    final now = DateTime.now();
    final monthsLeft = ((td.year - now.year) * 12 + td.month - now.month).clamp(0, 1200);
    return {
      ...g,
      'progress': target <= 0 ? 0 : (saved / target).clamp(0, 1),
      'reached': saved >= target,
      'reachedAt': null,
      'monthsLeft': monthsLeft,
      'monthlyNeeded': ((target - saved).clamp(0, double.infinity) / (monthsLeft < 1 ? 1 : monthsLeft)).round(),
    };
  }

  Map<String, dynamic> _prefsView() => {
        'preferences': prefs,
        'categories': prefs.keys.toList(),
        'channels': ['sms', 'whatsapp', 'push', 'email'],
        'locked': ['security.sms'],
      };

  // ---------------------------------------------------------------- payments

  static const _messages = {
    'created': 'Starting your payment.',
    'pending': 'Waiting for your payment to be confirmed.',
    'verifying': 'Your payment is being checked by the SACCO.',
    'succeeded': 'Payment confirmed. Updating your account.',
    'post_failed': 'Payment confirmed. Your account will be updated shortly.',
    'posted_pending_approval': 'Payment confirmed. Waiting for branch approval before your account is updated.',
    'posted': 'Payment received.',
    'failed': 'The payment did not go through. No money was taken from your account.',
    'expired': 'The payment was not completed in time.',
    'reversed': 'The payment was reversed by the provider.',
  };

  http.Response _createPayment(Map<String, dynamic> b, Map<String, dynamic> s, Map<String, dynamic> member) {
    const purposes = ['joining_fee', 'annual_subscription', 'share_purchase', 'savings_deposit', 'child_savings_deposit', 'institution_savings_deposit'];
    final key = '${b['idempotencyKey'] ?? ''}';
    if (key.length < 8 || key.length > 64) return _invalid('idempotencyKey', 'String should have at least 8 characters');
    final prior = intents.values.where((i) => i['idempotencyKey'] == key && i['clientId'] == member['clientId']);
    if (prior.isNotEmpty) return _json(200, _intentView(prior.first));
    final purpose = '${b['purpose']}';
    if (!purposes.contains(purpose)) return _err(422, 'bad_purpose', 'Unknown payment purpose.');
    final channel = '${b['channel']}';
    if (!const ['mtn', 'airtel', 'card', 'bank'].contains(channel)) return _err(422, 'bad_channel', 'Choose MTN, Airtel, card or bank.');
    final amount = b['amount'];
    if (amount is! int || amount <= 0) return _err(422, 'bad_amount', 'Enter the amount in whole shillings.');
    final payer = '${b['payer'] ?? ''}';
    if (channel == 'card' && !RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$').hasMatch(payer)) {
      return _err(422, 'bad_payer', 'Enter a valid email address for the card receipt.');
    }
    var targetId = b['targetId'] as int?;
    String targetType;
    int? shares;
    switch (purpose) {
      case 'joining_fee' || 'annual_subscription':
        targetType = 'charge';
        final field = purpose == 'joining_fee' ? 'joiningOutstanding' : 'subscriptionOutstanding';
        final due = (member[field] as num).toInt();
        final label = purpose == 'joining_fee' ? 'joining fee' : 'annual subscription';
        if (due <= 0) return _err(409, 'nothing_due', 'You have no $label to pay.');
        if (amount != due) return _err(422, 'bad_amount', 'The amount due is UGX ${_fmt(due)}. Pay exactly that amount.');
        if (intents.values.any((i) => i['clientId'] == member['clientId'] && i['purpose'] == purpose && _inFlight.contains(i['status']))) {
          return _err(409, 'payment_in_progress', 'A payment for this is already in progress.');
        }
        targetId = purpose == 'joining_fee' ? 901 : 902;
      case 'share_purchase':
        targetType = 'share';
        if (amount % 50000 != 0) return _err(422, 'bad_amount', 'Shares cost UGX 50,000 each. Enter a multiple of UGX 50,000.');
        shares = amount ~/ 50000;
        final childShare = targetId != null && children.any((c) => c['shareId'] == targetId);
        if (!childShare) {
          final acc = member['shareAccount'] as Map;
          targetId = acc['id'] as int;
          if (acc['active'] != true) {
            final pending = acc['pending'] as int;
            if (shares != pending) return _err(422, 'bad_amount', 'Your share application is for $pending share(s): pay UGX ${_fmt(pending * 50000)}.');
          } else {
            final max = _maxShares(member);
            final inFlight = intents.values
                .where((i) => i['targetType'] == 'share' && i['targetId'] == targetId && _inFlight.contains(i['status']))
                .fold<int>(0, (a, i) => a + (i['shares'] as int));
            final holding = (acc['shares'] as int) + inFlight;
            if (holding + shares > max) {
              return _err(422, 'over_share_limit', 'Members can hold at most $max shares. You can buy ${(max - holding).clamp(0, max)} more.');
            }
          }
        }
      case 'savings_deposit':
        targetType = 'savings';
        targetId ??= 1;
        if (targetId != 1) return _err(404, 'not_found', 'Savings account not found.');
      case 'child_savings_deposit':
        targetType = 'savings';
        if (!children.any((c) => c['savingsId'] != null && c['savingsId'] == targetId)) return _err(404, 'not_found', 'Savings account not found.');
      default:
        targetType = 'savings';
        if (!institutions.any((i) => i['savingsId'] == targetId)) return _err(404, 'not_found', 'Savings account not found.');
    }
    final id = _id('pi');
    final t = _now();
    final i = <String, dynamic>{
      'id': id, 'purpose': purpose, 'targetType': targetType, 'targetId': targetId, 'amount': amount, 'currency': 'UGX', 'channel': channel,
      'payer': payer, 'status': 'pending', 'reference': 'ZCS-${id.substring(3).padLeft(6, '0')}', 'receiptNo': null, 'shares': shares,
      'checkoutUrl': channel == 'card' ? 'demo://checkout/$id' : null, 'failureReason': null,
      'createdAt': t, 'updatedAt': t, 'postedAt': null, 'expiresAt': t + 1800,
      'idempotencyKey': key, 'clientId': member['clientId'], 'memberNo': s['memberNo'],
    };
    intents[id] = i;
    return _json(200, _intentView(i));
  }

  static String _fmt(int n) => n.toString().replaceAllMapped(RegExp(r'\B(?=(\d{3})+(?!\d))'), (_) => ',');

  Map<String, dynamic> _intentView(Map<String, dynamic> i) {
    final status = i['status'] as String;
    final open = status == 'created' || status == 'pending';
    return {
      'id': i['id'], 'purpose': i['purpose'], 'targetType': i['targetType'], 'targetId': i['targetId'], 'amount': i['amount'],
      'currency': 'UGX', 'channel': i['channel'], 'payer': _mask('${i['payer']}'), 'status': status, 'message': _messages[status] ?? '',
      'reference': i['reference'], 'receiptNo': i['receiptNo'], 'shares': i['shares'],
      'checkoutUrl': open ? i['checkoutUrl'] : null, 'bankInstructions': null, 'instructions': null,
      'failureReason': const ['failed', 'expired', 'reversed'].contains(status) ? i['failureReason'] : null,
      'createdAt': i['createdAt'], 'updatedAt': i['updatedAt'], 'postedAt': i['postedAt'], 'expiresAt': i['expiresAt'],
    };
  }

  void _advance(Map<String, dynamic> i) {
    final n = (_polls[i['id']] ?? 0) + 1;
    _polls[i['id']] = n;
    if (const ['posted', 'failed', 'expired', 'reversed', 'post_failed', 'posted_pending_approval'].contains(i['status'])) return;
    String next;
    if (_script != null) {
      next = _script[(n - 1).clamp(0, _script.length - 1)];
    } else if ('${i['payer']}'.startsWith('decline')) {
      next = n >= 2 ? 'failed' : 'pending';
    } else {
      next = switch (n) { 1 => 'pending', 2 => 'succeeded', _ => '${i['amount']}'.endsWith('13') ? 'post_failed' : 'posted' };
    }
    i['status'] = next;
    i['updatedAt'] = _now();
    if (next == 'failed') i['failureReason'] = 'The card payment was declined.';
    if (next == 'posted') _credit(i);
  }

  void _credit(Map<String, dynamic> i) {
    i['receiptNo'] = 'RCP-2026-${(++_seq).toString().padLeft(5, '0')}';
    i['postedAt'] = _now();
    final amount = (i['amount'] as num).toDouble();
    final member = members[i['memberNo']];
    switch (i['purpose']) {
      case 'joining_fee':
        member?['joiningOutstanding'] = 0;
      case 'annual_subscription':
        member?['subscriptionOutstanding'] = 0;
      case 'share_purchase':
        final n = i['shares'] as int;
        final child = children.where((c) => c['shareId'] == i['targetId']);
        if (child.isNotEmpty) {
          child.first['shares'] = (child.first['shares'] as int) + n;
        } else if (member != null) {
          final acc = member['shareAccount'] as Map;
          if (acc['active'] != true) {
            acc['active'] = true;
            acc['pending'] = 0;
          }
          acc['shares'] = (acc['shares'] as int) + n;
          if (member['clientId'] == 1) {
            sharePurchases.insert(0, {'id': sharePurchases.length + 1, 'date': _today(), 'type': 'purchase', 'shares': n, 'unitPrice': 50000.0, 'amount': amount, 'status': 'approved'});
          }
        }
      case 'savings_deposit':
        savingsBalance += amount;
        paidThisMonth += amount;
        savingsTxns.insert(0, {'id': _seq, 'amount': amount, 'credit': true, 'date': _today(), 'type': 'Card deposit', 'accountNo': '000000101'});
      case 'child_savings_deposit':
        final c = children.firstWhere((c) => c['savingsId'] == i['targetId']);
        c['balance'] = (c['balance'] as num) + amount;
        (c['transactions'] as List).insert(0, {'id': _seq, 'date': _today(), 'type': 'Deposit', 'credit': true, 'amount': amount, 'runningBalance': c['balance']});
      case 'institution_savings_deposit':
        final o = institutions.firstWhere((o) => o['savingsId'] == i['targetId']);
        o['balance'] = (o['balance'] as num) + amount;
        (o['transactions'] as List).insert(0, {'id': _seq, 'date': _today(), 'type': 'Deposit', 'credit': true, 'amount': amount, 'runningBalance': o['balance']});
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
