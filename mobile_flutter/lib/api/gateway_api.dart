import 'dart:async';
import 'dart:convert';
import 'dart:math';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:http_parser/http_parser.dart';
import '../models/models.dart';

/// Member gateway base URL, fixed at build time:
///   flutter build apk --dart-define=GATEWAY_URL=https://desk.example.co.ug/mobile/api
/// The web build defaults to the same origin it is served from (`<origin>/mobile/api`), so the
/// member portal at `https://<domain>/member/` talks to `https://<domain>/mobile/api` with no CORS.
/// The app never talks to Fineract directly and holds no staff credentials.
const String kGatewayUrlDefine = String.fromEnvironment('GATEWAY_URL');

String defaultGatewayUrl() {
  if (kGatewayUrlDefine.isNotEmpty) return kGatewayUrlDefine;
  if (kIsWeb) return '${Uri.base.origin}/mobile/api';
  return 'http://192.168.1.123:8700';
}

/// Release builds must use https, except a web build opened on this machine (local smoke test).
bool gatewayUrlAllowed(String url, {bool release = kReleaseMode}) {
  if (!release || url.startsWith('https://')) return true;
  final host = Uri.tryParse(url)?.host ?? '';
  return kIsWeb && (host == 'localhost' || host == '127.0.0.1');
}

class ApiException implements Exception {
  ApiException(this.message, {this.code = '', this.status = 0, this.details});
  final String message;
  final String code;
  final int status;

  /// Extra fields from the error body (e.g. field errors from registration).
  final Map? details;

  /// The session ended (idle timeout, unlinked device): the app should lock.
  bool get sessionEnded => code == 'session_expired';
  bool get locked => status == 423;

  /// HTTP 423 `suspended`: the Scheme suspended this membership. Every member call and sign-in
  /// is refused until staff reactivate it.
  bool get suspended => code == 'suspended';

  /// The gateway does not offer this endpoint (module not deployed yet).
  bool get notAvailable => status == 404 || status == 501 || status == 503;

  @override
  String toString() => message;
}

/// A file to upload (identity document, photo). Bytes are already compressed by the caller.
class UploadFile {
  UploadFile({required this.bytes, required this.filename, required this.contentType});
  final Uint8List bytes;
  final String filename;
  final String contentType;
}

class GatewayApi {
  GatewayApi({String? baseUrl, http.Client? client})
      : baseUrl = baseUrl ?? defaultGatewayUrl(),
        _client = client ?? http.Client() {
    if (!gatewayUrlAllowed(this.baseUrl)) {
      throw StateError('Release builds must use an https:// GATEWAY_URL');
    }
  }

  final String baseUrl;
  final http.Client _client;
  String? token;
  String? deviceKey;

  static const _timeout = Duration(seconds: 45);

  Uri _uri(String path, Map<String, Object?>? query) {
    final u = Uri.parse('$baseUrl$path');
    if (query == null) return u;
    final q = <String, String>{
      for (final e in query.entries)
        if (e.value != null && '${e.value}'.isNotEmpty) e.key: '${e.value}',
    };
    return q.isEmpty ? u : u.replace(queryParameters: q);
  }

  Map<String, String> _headers({String? bearer, bool json = false, String accept = 'application/json'}) {
    final h = <String, String>{'Accept': accept};
    if (json) h['Content-Type'] = 'application/json';
    final t = bearer ?? token;
    if (t != null) h['Authorization'] = 'Bearer $t';
    if (deviceKey != null) h['X-Device-Key'] = deviceKey!;
    return h;
  }

  Future<http.Response> _run(Future<http.StreamedResponse> Function() send) async {
    try {
      final streamed = await send().timeout(_timeout);
      return await http.Response.fromStream(streamed).timeout(_timeout);
    } on TimeoutException {
      throw ApiException('The system is taking too long to respond. Check your connection and try again.',
          code: 'timeout');
    } on http.ClientException {
      // On mobile, socket errors arrive as ClientException too.
      throw ApiException('No connection. Check your internet and try again.', code: 'offline');
    }
  }

  dynamic _decode(http.Response res) {
    dynamic data;
    if (res.body.isNotEmpty) {
      try {
        data = jsonDecode(res.body);
      } catch (_) {}
    }
    if (res.statusCode >= 200 && res.statusCode < 300) return data;
    final map = data is Map ? data : const {};
    // Gateway errors are {"code", "message"}; FastAPI body validation errors are {"detail": [...]}.
    var fallback = res.statusCode == 404
        ? 'This service is not available yet.'
        : 'Something went wrong (HTTP ${res.statusCode}). Try again.';
    final detail = map['detail'];
    if (map['message'] == null && detail is List && detail.isNotEmpty && detail.first is Map) {
      final loc = (detail.first as Map)['loc'];
      final field = loc is List && loc.isNotEmpty ? '${loc.last}' : '';
      fallback = field.isEmpty ? 'Check the details you entered.' : 'Check the details you entered ($field).';
    }
    throw ApiException(
      (map['message'] ?? fallback).toString(),
      code: (map['code'] ?? (detail is List ? 'invalid' : '')).toString(),
      status: res.statusCode,
      details: map,
    );
  }

  /// JSON request. Feature modules (lib/features/*/x_api.dart) build on this.
  /// [bearer] overrides the session token (registration uses its own short-lived token).
  Future<dynamic> request(String method, String path,
      {Object? body, Map<String, Object?>? query, String? bearer, Map<String, String>? headers}) async {
    final req = http.Request(method, _uri(path, query));
    req.headers.addAll(_headers(bearer: bearer, json: body != null));
    if (headers != null) req.headers.addAll(headers);
    if (body != null) req.body = jsonEncode(body);
    return _decode(await _run(() => _client.send(req)));
  }

  /// Binary download (statements, receipts). Errors still arrive as JSON.
  Future<Uint8List> getBytes(String path, {Map<String, Object?>? query, String accept = 'application/pdf'}) async {
    final req = http.Request('GET', _uri(path, query));
    req.headers.addAll(_headers(accept: accept));
    final res = await _run(() => _client.send(req));
    if (res.statusCode >= 200 && res.statusCode < 300) return res.bodyBytes;
    _decode(res);
    throw ApiException('Download failed (HTTP ${res.statusCode}).', status: res.statusCode);
  }

  /// Multipart upload of documents. The gateway names each file part by its document kind
  /// (`id_front`, `id_back`, `passport`, `selfie`, `other`), so [files] maps kind → file.
  Future<dynamic> upload(String path, {required Map<String, UploadFile> files, Map<String, String>? headers}) async {
    final req = http.MultipartRequest('POST', _uri(path, null));
    req.headers.addAll(_headers());
    if (headers != null) req.headers.addAll(headers);
    for (final e in files.entries) {
      req.files.add(http.MultipartFile.fromBytes(e.key, e.value.bytes,
          filename: e.value.filename, contentType: MediaType.parse(e.value.contentType)));
    }
    return _decode(await _run(() => _client.send(req)));
  }

  Future<dynamic> _send(String method, String path, [Object? body]) => request(method, path, body: body);

  /// One key per confirmed money movement, so a retry after a dropped connection cannot double-post.
  static String newIdempotencyKey() {
    final r = Random.secure();
    return List.generate(16, (_) => r.nextInt(256).toRadixString(16).padLeft(2, '0')).join();
  }

  static String newDeviceKey() {
    final r = Random.secure();
    return base64Url.encode(List.generate(32, (_) => r.nextInt(256))).replaceAll('=', '');
  }

  // ---------------------------------------------------------------- auth

  Future<Map> activate({
    required String memberNo,
    required String code,
    required String pin,
    required String deviceKey,
    required String deviceName,
  }) async =>
      await _send('POST', '/v1/auth/activate', {
        'memberNo': memberNo,
        'code': code,
        'pin': pin,
        'deviceKey': deviceKey,
        'deviceName': deviceName,
      }) as Map;

  /// Member PIN sign-in on the registered device: POST /v1/auth/login → {token, idleSeconds}.
  /// Applicants (not yet approved) use POST /v1/register/login instead (registration_api.dart).
  /// 423 `suspended` / `inactive` / `locked` when the membership or mobile banking is not usable.
  Future<Map> login({required String memberNo, required String pin, required String deviceKey}) async =>
      await _send('POST', '/v1/auth/login', {'memberNo': memberNo, 'pin': pin, 'deviceKey': deviceKey}) as Map;

  Future<void> logout() => _send('POST', '/v1/auth/logout');

  Future<void> changePin(String currentPin, String newPin) =>
      _send('POST', '/v1/auth/pin', {'currentPin': currentPin, 'newPin': newPin});

  Future<void> deregister() => _send('POST', '/v1/auth/deregister');

  // ---------------------------------------------------------------- reads

  Future<(Session, MemberBundle)> me() async {
    final d = await _send('GET', '/v1/me') as Map;
    final m = d['member'] as Map;
    final session = Session(
      clientName: '${m['name'] ?? ''}',
      memberNo: '${m['memberNo'] ?? ''}',
      firstName: '${m['firstName'] ?? ''}',
      office: '${m['office'] ?? ''}',
      mobile: '${m['mobile'] ?? ''}',
      device: '${m['device'] ?? ''}',
    );
    final currency = '${d['currency'] ?? 'UGX'}';
    final txns = ((d['recent'] as List?) ?? []).map((t) => _txn(t as Map)).toList();
    final savings = ((d['savings'] as List?) ?? []).map((s) {
      final acc = _savings(s as Map);
      return SavingsAccount(
        id: acc.id,
        accountNo: acc.accountNo,
        productName: acc.productName,
        balance: acc.balance,
        available: acc.available,
        currency: acc.currency,
        status: acc.status,
        active: acc.active,
        transactions: txns.where((t) => t.accountNo == acc.accountNo).toList(),
      );
    }).toList();
    final loans = ((d['loans'] as List?) ?? []).map((l) => _loan(l as Map)).toList();
    final lim = d['limits'] as Map?;
    final bundle = MemberBundle(
      clientName: session.clientName,
      clientAccountNo: session.memberNo,
      officeName: session.office,
      currency: currency,
      totalBalance: savings.fold(0.0, (a, s) => a + s.balance),
      totalAvailable: savings.fold(0.0, (a, s) => a + s.available),
      savings: savings,
      loans: loans,
      allTransactions: txns,
      limits: lim == null
          ? null
          : Limits(
              perTransaction: (lim['perTransaction'] as num).toDouble(),
              perDay: (lim['perDay'] as num).toDouble(),
              usedToday: (lim['usedToday'] as num).toDouble(),
            ),
    );
    final ch = d['channels'] as Map?;
    bundle.momoDeposits = ch?['momoDeposits'] == true;
    bundle.momoSandbox = ch?['momoSandbox'] == true;
    return (session, bundle);
  }

  Future<List<Txn>> savingsTransactions(int savingsId) async {
    final d = await _send('GET', '/v1/savings/$savingsId/transactions') as Map;
    return ((d['transactions'] as List?) ?? []).map((t) => _txn(t as Map)).toList();
  }

  // ---------------------------------------------------------------- money movement (PIN required)

  Future<Recipient> recipient(String accountNo) async {
    final d = await _send('POST', '/v1/transfers/recipient', {'accountNo': accountNo}) as Map;
    return Recipient(accountNo: '${d['accountNo']}', name: '${d['name']}', own: d['own'] == true);
  }

  Future<Map> transfer({
    required int fromAccountId,
    required String toAccountNo,
    required double amount,
    required String note,
    required String pin,
    required String idempotencyKey,
  }) async =>
      await _send('POST', '/v1/transfers', {
        'fromAccountId': fromAccountId,
        'toAccountNo': toAccountNo,
        'amount': amount,
        'note': note,
        'pin': pin,
        'idempotencyKey': idempotencyKey,
      }) as Map;

  Future<Map> repayLoan({
    required int loanId,
    required int fromAccountId,
    required double amount,
    required String pin,
    required String idempotencyKey,
  }) async =>
      await _send('POST', '/v1/loans/$loanId/repayments', {
        'fromAccountId': fromAccountId,
        'amount': amount,
        'pin': pin,
        'idempotencyKey': idempotencyKey,
      }) as Map;

  // ---------------------------------------------------------------- mobile-money deposits

  Future<MomoDeposit> requestMomoDeposit({
    required int savingsId,
    required String network,
    required String phone,
    required double amount,
    required String idempotencyKey,
  }) async =>
      MomoDeposit.fromJson(await _send('POST', '/v1/deposits/momo', {
        'savingsId': savingsId,
        'network': network,
        'phone': phone,
        'amount': amount,
        'idempotencyKey': idempotencyKey,
      }) as Map);

  Future<MomoDeposit> depositStatus(String id) async =>
      MomoDeposit.fromJson(await _send('GET', '/v1/deposits/$id') as Map);

  // ---------------------------------------------------------------- mapping

  Txn _txn(Map t) => Txn(
        id: (t['id'] as num?)?.toInt() ?? 0,
        amount: (t['amount'] as num?)?.toDouble() ?? 0,
        isDeposit: t['credit'] == true,
        dateLabel: fmtDateArr(t['date']),
        typeLabel: '${t['type'] ?? 'Transaction'}',
        accountNo: '${t['accountNo'] ?? ''}',
        runningBalance: (t['runningBalance'] as num?)?.toDouble(),
      );

  SavingsAccount _savings(Map s) => SavingsAccount(
        id: (s['id'] as num).toInt(),
        accountNo: '${s['accountNo'] ?? ''}',
        productName: '${s['product'] ?? 'Savings'}',
        balance: (s['balance'] as num?)?.toDouble() ?? 0,
        available: (s['available'] as num?)?.toDouble() ?? 0,
        currency: '${s['currency'] ?? 'UGX'}',
        status: '${s['status'] ?? ''}',
        active: s['active'] == true,
      );

  LoanAccount _loan(Map l) => LoanAccount(
        id: (l['id'] as num).toInt(),
        accountNo: '${l['accountNo'] ?? ''}',
        productName: '${l['product'] ?? 'Loan'}',
        status: '${l['status'] ?? ''}',
        principal: (l['principal'] as num?)?.toDouble() ?? 0,
        outstanding: (l['outstanding'] as num?)?.toDouble() ?? 0,
        active: l['active'] == true,
        scheduleRows: ((l['schedule'] as List?) ?? []).map((r) {
          final m = r as Map;
          final paid = m['paid'] == true;
          final amt = paid ? (m['due'] as num? ?? 0) : (m['outstanding'] as num? ?? 0);
          return <String, String>{
            'due': fmtDateArr(m['dueDate']),
            'total': fmtMoney(amt),
            'amount': '$amt',
            'paid': paid ? 'Paid' : 'Due',
          };
        }).toList(),
      );
}
