import '../../api/gateway_api.dart';
import '../../models/json.dart';
import 'registration_models.dart';

/// Self-registration (gateway app/routers/registration.py).
///
/// start → verify (OTP) returns a short-lived `registrationToken`, sent as the
/// `X-Registration-Token` header on PUT details, POST documents, POST submit and GET status.
/// After submit the applicant signs in with POST /v1/register/login and uses their session.
extension RegistrationApi on GatewayApi {
  /// Registration token header; none after submit (the applicant's session is used instead).
  static Map<String, String>? _reg(String? token) => token == null ? null : {'X-Registration-Token': token};
  static String _id(String applicationId) => Uri.encodeComponent(applicationId);

  /// POST /v1/register/start {kind, phone, email?, channel} → {applicationId, status, channel,
  /// destination, expiresIn, resendAfter, delivery}. Each call starts a new application.
  Future<String> registerStart({required String phone, String? email, required String channel}) async {
    final d = jMap(await request('POST', '/v1/register/start', body: {
      'kind': 'individual',
      'phone': phone,
      if (email != null && email.isNotEmpty) 'email': email,
      'channel': channel,
    }));
    return jStr(d['applicationId']);
  }

  /// POST /v1/register/{id}/resend {channel?}: a new code for the same application (only before
  /// submit; 429 `resend_too_soon` within the resend window).
  Future<void> registerResend(String applicationId, {String? channel}) =>
      request('POST', '/v1/register/${_id(applicationId)}/resend', body: {'channel': ?channel});

  /// POST /v1/register/{id}/verify {code} → {applicationId, status, registrationToken, expiresAt}.
  Future<String> registerVerify(String applicationId, String code) async =>
      jStr(jMap(await request('POST', '/v1/register/${_id(applicationId)}/verify', body: {'code': code}))['registrationToken']);

  /// PUT /v1/register/{id} (full details every time) → status view + eligibility `checks`.
  Future<ApplicationStatus> registerSaveDetails(String applicationId, String token, PersonalDetails p) async =>
      ApplicationStatus(jMap(await request('PUT', '/v1/register/${_id(applicationId)}', body: p.toJson(), headers: _reg(token))));

  /// POST /v1/register/{id}/documents, multipart with one part per kind (id_front, id_back,
  /// passport, selfie, other). Replaces an earlier upload of the same kind.
  Future<ApplicationStatus> registerUploadDocument(String applicationId, String? token, String kind, UploadFile file) async =>
      ApplicationStatus(jMap(await upload('/v1/register/${_id(applicationId)}/documents', files: {kind: file}, headers: _reg(token))));

  /// POST /v1/register/{id}/submit → status view plus `token` and `idleSeconds` (the applicant is
  /// signed in on this device). 422 `not_eligible` (with `checks`), 409 `duplicate`,
  /// 422 `terms_outdated` when [termsVersion] is not the current scheme terms version.
  Future<Map<String, dynamic>> registerSubmit(
    String applicationId,
    String token, {
    required String termsVersion,
    required String pin,
    required String deviceKey,
    String deviceName = '',
  }) async =>
      jMap(await request('POST', '/v1/register/${_id(applicationId)}/submit',
          body: {
            'acceptTerms': termsVersion,
            'acceptPrivacy': true,
            'acceptRules': true,
            'pin': pin,
            'deviceKey': deviceKey,
            'deviceName': deviceName,
          },
          headers: _reg(token)));

  /// Resubmit after staff asked for more information (status `info_requested`), signed in as the
  /// applicant: the PIN is already set, so only the current terms are accepted again.
  Future<ApplicationStatus> registerResubmit(String applicationId, {required String termsVersion}) async =>
      ApplicationStatus(jMap(await request('POST', '/v1/register/${_id(applicationId)}/submit',
          body: {'acceptTerms': termsVersion, 'acceptPrivacy': true, 'acceptRules': true})));

  /// GET /v1/register/{id}/status with the registration token (before submit) or, without one,
  /// the applicant's own session.
  Future<ApplicationStatus> registerStatus(String applicationId, {String? token}) async => ApplicationStatus(
      jMap(await request('GET', '/v1/register/${_id(applicationId)}/status', headers: _reg(token))));

  /// GET /v1/register/me: the signed-in applicant's (or member's) application status.
  Future<ApplicationStatus> registerMe() async => ApplicationStatus(jMap(await request('GET', '/v1/register/me')));

  /// POST /v1/register/login {applicationId|phone, pin, deviceKey} → {token, idleSeconds, status,
  /// accountStatus, membershipNumber}. Works for applicants and (after approval) members.
  /// 423 `suspended` / `rejected`; 401 `not_registered`, `device_not_registered`, `wrong_pin`.
  Future<Map<String, dynamic>> registerLogin({String? applicationId, String? phone, required String pin, required String deviceKey}) async =>
      jMap(await request('POST', '/v1/register/login', body: {
        'applicationId': ?applicationId,
        if (applicationId == null) 'phone': ?phone,
        'pin': pin,
        'deviceKey': deviceKey,
      }));
}
