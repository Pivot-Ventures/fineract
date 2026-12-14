import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/api/gateway_api.dart';
import 'package:pivosacc/brand/brand.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/features/dashboard/dashboard_api.dart';
import 'package:pivosacc/main.dart';
import 'package:pivosacc/state/app_state.dart';
import 'helpers.dart';

/// Registration through the real gateway contract: X-Registration-Token on PUT / documents /
/// submit, multipart parts named by kind, acceptTerms = the terms version string.
Future<String> submitApplication(GatewayApi api, {required String phone, required String pin}) async {
  final id = (await api.request('POST', '/v1/register/start', body: {'kind': 'individual', 'phone': phone, 'channel': 'sms'}) as Map)['applicationId'] as String;
  final tok = (await api.request('POST', '/v1/register/$id/verify', body: {'code': FakeBackend.otp}) as Map)['registrationToken'] as String;
  final reg = {'X-Registration-Token': tok};
  await api.request('PUT', '/v1/register/$id', headers: reg, body: {
    'firstName': 'Amina', 'lastName': 'Okello', 'dateOfBirth': '1992-03-04', 'gender': 'female', 'nationality': 'UG',
    'phone': '+$phone', 'residentialAddress': {'street': 'Plot 1, Kampala', 'district': 'Kampala', 'country': 'UG'},
    'nextOfKin': {'name': 'John Okello', 'relationship': 'spouse', 'phone': '+256701000222'},
    'phaneroo': {}, 'memberCategory': 'ordinary',
    'identification': {'type': 'NATIONAL_ID', 'number': 'CF92012345ABCD', 'country': 'UG'},
  });
  final file = UploadFile(bytes: Uint8List.fromList(List.filled(100, 1)), filename: 'x.jpg', contentType: 'image/jpeg');
  await api.upload('/v1/register/$id/documents', headers: reg, files: {'id_front': file, 'id_back': file, 'selfie': file});
  return id;
}

void main() {
  tearDown(() => Brand.current = Brand.pivot);

  testWidgets('applicant sees status and moves to the member app when approved; joining fee is due then', (t) async {
    tallView(t);
    Brand.current = Brand.zera;
    final (state, fake) = await makeState();
    final api = state.api;
    final id = await submitApplication(api, phone: '256772123456', pin: '1357');
    final tok = fake.regTokens.entries.firstWhere((e) => e.value == id).key;
    final res = await api.request('POST', '/v1/register/$id/submit', headers: {'X-Registration-Token': tok}, body: {
      'acceptTerms': '2026-11', 'acceptPrivacy': true, 'acceptRules': true, 'pin': '1357', 'deviceKey': api.deviceKey, 'deviceName': 'Test phone',
    }) as Map;
    expect(res['status'], 'submitted');
    await state.registrationSubmitted(applicationId: id, status: '${res['status']}', token: '${res['token']}', firstName: 'Amina');
    expect(state.phase, AuthPhase.applicant);

    // Member routes answer 423 locked for an applicant.
    await expectLater(api.obligations(), throwsA(isA<ApiException>().having((e) => e.code, 'code', 'locked')));

    await t.pumpWidget(MemberApp(state: state));
    await settle(t, const Duration(milliseconds: 500));
    expect(find.text('Pending review'), findsOneWidget);
    expect(find.byKey(const Key('pay-joining-fee')), findsNothing, reason: 'the joining fee is charged at approval');

    // Staff verify, then approve (the fake approves after a few status checks).
    for (var i = 0; i < 6 && state.phase == AuthPhase.applicant; i++) {
      await t.tap(find.text('Check for updates'));
      await settle(t, const Duration(milliseconds: 500));
    }
    expect(state.phase, AuthPhase.unlocked);
    expect(state.memberNo, FakeBackend.approvedMemberNo);
    await settle(t, const Duration(milliseconds: 500));
    expect(find.text('Member no. ${FakeBackend.approvedMemberNo}'), findsOneWidget);

    final o = await api.obligations();
    expect(o.byKind('joining_fee')!.payable, isTrue);
    expect(o.byKind('joining_fee')!.payAmount, 50000);
    final h = await api.shares();
    expect(h.primary!.firstSubscription, isTrue, reason: 'share application opened at approval');
    state.lock();
    await settle(t);
  });

  testWidgets('applicant can sign in again with PIN on the same device', (t) async {
    final (state, fake) = await makeState();
    final api = state.api;
    final id = await submitApplication(api, phone: '256772000001', pin: '2580');
    final tok = fake.regTokens.entries.firstWhere((e) => e.value == id).key;
    await api.request('POST', '/v1/register/$id/submit', headers: {'X-Registration-Token': tok}, body: {
      'acceptTerms': '2026-11', 'acceptPrivacy': true, 'acceptRules': true, 'pin': '2580', 'deviceKey': api.deviceKey, 'deviceName': 'Test phone',
    });
    await state.registrationSubmitted(applicationId: id, status: 'submitted');
    expect(state.phase, AuthPhase.locked);
    await state.unlock('2580');
    expect(state.phase, AuthPhase.applicant);
    expect(fake.sessions.values.last['kind'], 'applicant');
    state.lock();
  });

  test('submit refuses an outdated terms version and missing documents', () async {
    final (state, fake) = await makeState();
    final api = state.api;
    final id = (await api.request('POST', '/v1/register/start', body: {'phone': '256772000002', 'channel': 'sms'}) as Map)['applicationId'] as String;
    final tok = (await api.request('POST', '/v1/register/$id/verify', body: {'code': FakeBackend.otp}) as Map)['registrationToken'] as String;
    final body = {'acceptTerms': '2025-01', 'acceptPrivacy': true, 'acceptRules': true, 'pin': '2580', 'deviceKey': api.deviceKey, 'deviceName': 'x'};
    await expectLater(api.request('POST', '/v1/register/$id/submit', headers: {'X-Registration-Token': tok}, body: body),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'terms_outdated')));
    await expectLater(api.request('POST', '/v1/register/$id/submit', bearer: tok, body: {...body, 'acceptTerms': '2026-11'}),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'registration_expired')),
        reason: 'the registration token goes in X-Registration-Token, not Authorization');
    expect(fake.applications[id]!['status'], 'otp_verified');
  });

  testWidgets('suspended member sees the suspension notice instead of a PIN error', (t) async {
    tallView(t);
    Brand.current = Brand.zera;
    final (state, fake) = await makeState();
    await state.activate(memberNo: '000000001', code: FakeBackend.activationCode, pin: '1357');
    state.lock();
    fake.members['000000001']!['status'] = 'suspended';
    await expectLater(state.unlock('1357'), throwsA(isA<ApiException>().having((e) => e.suspended, 'suspended', isTrue)));
    expect(state.suspended, isTrue);
    expect(state.phase, AuthPhase.locked);
    await t.pumpWidget(MemberApp(state: state));
    await settle(t, const Duration(milliseconds: 500));
    expect(find.byKey(const Key('suspended-notice')), findsOneWidget);
    expect(find.text('Membership suspended'), findsOneWidget);
    expect(find.textContaining('contact the Scheme office'), findsOneWidget);
  });

  testWidgets('an applicant with no saved application signs back in with phone and PIN', (t) async {
    Brand.current = Brand.zera;
    final (state, fake) = await makeState();
    final api = state.api;
    final id = await submitApplication(api, phone: '256772123456', pin: '1357');
    final tok = fake.regTokens.entries.firstWhere((e) => e.value == id).key;
    await api.request('POST', '/v1/register/$id/submit', headers: {'X-Registration-Token': tok}, body: {
      'acceptTerms': '2026-11', 'acceptPrivacy': true, 'acceptRules': true, 'pin': '1357', 'deviceKey': api.deviceKey, 'deviceName': 'Test phone',
    });
    // Nothing saved on the phone (reinstalled): the welcome flow, not the PIN screen.
    expect(state.applicationId, isNull);

    await expectLater(state.signInApplicant(phone: '0772123456', pin: '9999'),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'wrong_pin')));
    await state.signInApplicant(phone: '0772 123456', pin: '1357');
    expect(state.phase, AuthPhase.applicant);
    expect(state.applicationId, id);
    state.lock(); // stops the idle-lock timer the sign-in started
    await t.pump(const Duration(minutes: 10));
  });

  test('demo backend snapshot survives a restart', () {
    final a = FakeBackend();
    a.applications['app_1'] = {'phone': '256772123456', 'status': 'submitted', 'pin': '1357'};
    final b = FakeBackend()..restore(a.snapshot());
    expect(b.applications['app_1']?['status'], 'submitted');
  });
}
