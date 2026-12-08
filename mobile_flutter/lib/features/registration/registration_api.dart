import '../../api/gateway_api.dart';
import '../../models/json.dart';
import 'registration_models.dart';

/// Self-registration (WS-A). Public endpoints; after OTP the application's own short-lived
/// `registrationToken` is the Bearer for PUT/documents/submit/status.
extension RegistrationApi on GatewayApi {
  /// POST /v1/register/start → {applicationId}. ASSUMPTION: starting again with the same phone
  /// for an unfinished application returns the same applicationId (server-side resume) and sends
  /// a fresh code.
  Future<String> registerStart({required String phone, String? email, required String channel}) async {
    final d = jMap(await request('POST', '/v1/register/start', body: {
      'kind': 'individual',
      'phone': phone,
      if (email != null && email.isNotEmpty) 'email': email,
      'channel': channel,
    }));
    return jStr(d['applicationId']);
  }

  /// → registrationToken
  Future<String> registerVerify(String applicationId, String code) async =>
      jStr(jMap(await request('POST', '/v1/register/${Uri.encodeComponent(applicationId)}/verify', body: {'code': code}))['registrationToken']);

  Future<void> registerSaveDetails(String applicationId, String token, PersonalDetails p) =>
      request('PUT', '/v1/register/${Uri.encodeComponent(applicationId)}', body: p.toJson(), bearer: token);

  Future<void> registerUploadDocument(String applicationId, String token, String kind, UploadFile file) =>
      upload('/v1/register/${Uri.encodeComponent(applicationId)}/documents', fields: {'kind': kind}, file: file, bearer: token);

  /// → {status, memberNo?, token?}. `acceptRules` carries the accepted terms version string.
  Future<Map<String, dynamic>> registerSubmit(
    String applicationId,
    String token, {
    required String termsVersion,
    required String pin,
    required String deviceKey,
  }) async =>
      jMap(await request('POST', '/v1/register/${Uri.encodeComponent(applicationId)}/submit',
          body: {
            'acceptTerms': true,
            'acceptPrivacy': true,
            'acceptRules': termsVersion,
            'pin': pin,
            'deviceKey': deviceKey,
          },
          bearer: token));

  /// Works with the registration token or (after submit) the applicant's session token.
  Future<ApplicationStatus> registerStatus(String applicationId, {String? token}) async =>
      ApplicationStatus(jMap(await request('GET', '/v1/register/${Uri.encodeComponent(applicationId)}/status', bearer: token)));
}
