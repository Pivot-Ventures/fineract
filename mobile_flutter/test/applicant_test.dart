import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/brand/brand.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/main.dart';
import 'package:pivosacc/state/app_state.dart';
import 'helpers.dart';

void main() {
  tearDown(() => Brand.current = Brand.pivot);

  testWidgets('applicant sees status, pays the joining fee, and moves to the member app when approved', (t) async {
    tallView(t);
    Brand.current = Brand.zera;
    final (state, fake) = await makeState();
    final api = state.api;
    final id = (await api.request('POST', '/v1/register/start', body: {'phone': '256772123456', 'channel': 'sms'}) as Map)['applicationId'] as String;
    final tok = (await api.request('POST', '/v1/register/$id/verify', body: {'code': FakeBackend.otp}) as Map)['registrationToken'] as String;
    await api.request('PUT', '/v1/register/$id', bearer: tok, body: {'firstName': 'Amina', 'lastName': 'Okello'});
    final res = await api.request('POST', '/v1/register/$id/submit',
        bearer: tok, body: {'acceptTerms': true, 'acceptPrivacy': true, 'acceptRules': '2026-11', 'pin': '1357', 'deviceKey': api.deviceKey}) as Map;
    await state.registrationSubmitted(applicationId: id, status: '${res['status']}', token: '${res['token']}', firstName: 'Amina');
    expect(state.phase, AuthPhase.applicant);

    await t.pumpWidget(MemberApp(state: state));
    await settle(t, const Duration(milliseconds: 500));
    expect(find.text('Pending review'), findsOneWidget);

    await t.tap(find.byKey(const Key('pay-joining-fee')));
    await settle(t, const Duration(milliseconds: 500));
    expect(find.text('Pay UGX 50,000'), findsOneWidget);
    await t.enterText(find.byKey(const Key('payer')), '0772123456');
    await t.tap(find.byKey(const Key('pay-submit')));
    await settle(t);
    await t.tap(find.text('Pay').last);
    await settle(t);
    for (var i = 0; i < 4; i++) {
      await t.pump(const Duration(seconds: 3));
      await settle(t);
    }
    expect(find.text('Payment complete'), findsOneWidget);
    expect(fake.applications[id]!['feePaid'], isTrue);
    await t.tap(find.text('Done'));
    await settle(t, const Duration(milliseconds: 500));

    // Staff verify, then approve (the fake approves after a few status checks).
    for (var i = 0; i < 5 && state.phase == AuthPhase.applicant; i++) {
      await t.tap(find.text('Check for updates'));
      await settle(t, const Duration(milliseconds: 500));
    }
    expect(state.phase, AuthPhase.unlocked);
    expect(state.memberNo, '000000042');
    await settle(t, const Duration(milliseconds: 500));
    expect(find.text('Member no. 000000042'), findsOneWidget);
    state.lock();
    await settle(t);
  });

  testWidgets('applicant can sign in again with PIN on the same device', (t) async {
    final (state, fake) = await makeState();
    final api = state.api;
    final id = (await api.request('POST', '/v1/register/start', body: {'phone': '256772000001', 'channel': 'sms'}) as Map)['applicationId'] as String;
    final tok = (await api.request('POST', '/v1/register/$id/verify', body: {'code': FakeBackend.otp}) as Map)['registrationToken'] as String;
    await api.request('POST', '/v1/register/$id/submit',
        bearer: tok, body: {'acceptTerms': true, 'acceptPrivacy': true, 'acceptRules': '2026-11', 'pin': '2580', 'deviceKey': api.deviceKey});
    await state.registrationSubmitted(applicationId: id, status: 'submitted');
    expect(state.phase, AuthPhase.locked);
    await state.unlock('2580');
    expect(state.phase, AuthPhase.applicant);
    expect(fake.sessions.values.last['kind'], 'applicant');
    state.lock();
  });
}
