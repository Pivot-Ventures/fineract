import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:pivosacc/api/gateway_api.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/features/dashboard/dashboard_api.dart';
import 'package:pivosacc/features/documents/document_picker.dart';
import 'package:pivosacc/features/registration/draft_store.dart';
import 'package:pivosacc/features/registration/registration_flow.dart';
import 'package:pivosacc/features/registration/registration_models.dart';
import 'package:pivosacc/state/app_state.dart';
import 'helpers.dart';

String stepLabel(WidgetTester t) => t.widget<Text>(find.byKey(const Key('reg-step-label'))).data!;

Future<void> next(WidgetTester t) async {
  await t.tap(find.byKey(const Key('reg-next')));
  await settle(t);
}

RegistrationDraft completeDraft(String appId, String token) {
  final p = PersonalDetails()
    ..firstName = 'Amina'
    ..lastName = 'Okello'
    ..dateOfBirth = DateTime(1992, 3, 4)
    ..gender = 'female'
    ..nationality = 'UG'
    ..phone = '256772123456'
    ..email = 'amina@example.com'
    ..addressLine1 = 'Plot 1'
    ..city = 'Kampala'
    ..district = 'Kampala'
    ..kinName = 'John Okello'
    ..kinRelationship = 'Spouse'
    ..kinPhone = '256701000222'
    ..referralSource = 'friend_family'
    ..idType = 'NATIONAL_ID'
    ..idNumber = 'CF92012345ABCD';
  return RegistrationDraft(applicationId: appId, token: token, step: RegStep.community.index, phone: '256772123456', details: p);
}

void main() {
  final scheme = SchemePublic(FakeBackend().scheme);

  group('helpers', () {
    test('phone normalisation accepts Ugandan and international numbers', () {
      expect(normalisePhone('0772 123 456'), '256772123456');
      expect(normalisePhone('+256772123456'), '256772123456');
      expect(normalisePhone('+44 7700 900123'), '447700900123');
      expect(normalisePhone('12345'), isNull);
    });

    test('ID types differ for Ugandans and foreigners', () {
      expect(scheme.idTypes(ugandan: true), ['NATIONAL_ID']);
      expect(scheme.idTypes(ugandan: false), ['PASSPORT', 'ALIEN_ID']);
      expect(IdTypes.validateNumber('NATIONAL_ID', 'CM90012345ABCD'), isNull);
      expect(IdTypes.validateNumber('NATIONAL_ID', '12345'), isNotNull);
      expect(IdTypes.requiredDocs('PASSPORT'), ['passport', 'selfie']);
      expect(IdTypes.requiredDocs('NATIONAL_ID'), ['id_front', 'id_back', 'selfie']);
    });

    test('weak PINs are refused', () {
      expect(isWeakPin('1111'), isTrue);
      expect(isWeakPin('1234'), isTrue);
      expect(isWeakPin('4321'), isTrue);
      expect(isWeakPin('1357'), isFalse);
    });

    test('pictures over 5 MB are compressed under the limit; small ones are untouched', () {
      final noisy = img.Image(width: 2600, height: 2600);
      var seed = 7;
      for (final p in noisy) {
        seed = (seed * 1103515245 + 12345) & 0x7fffffff;
        p.setRgb(seed & 255, (seed >> 8) & 255, (seed >> 16) & 255);
      }
      final big = Uint8List.fromList(img.encodePng(noisy));
      expect(big.lengthInBytes, greaterThan(kMaxUploadBytes));
      final out = compressImage(big);
      expect(out.lengthInBytes, lessThanOrEqualTo(kMaxUploadBytes));
      expect(img.decodeImage(out), isNotNull);

      final small = Uint8List.fromList(img.encodeJpg(img.Image(width: 10, height: 10)));
      expect(identical(compressImage(small), small), isTrue);
    });
  });

  testWidgets('contact → OTP → personal details, with progress and draft saved', (t) async {
    tallView(t);
    final (state, fake) = await makeState();
    final store = DraftStore();
    await t.pumpWidget(wrap(state, RegistrationFlow(store: store, scheme: scheme)));
    await settle(t);
    expect(stepLabel(t), startsWith('Step 1 of 9'));

    await next(t); // empty phone → validation error
    expect(find.text('Enter a valid mobile number'), findsOneWidget);

    await t.enterText(find.byKey(const Key('reg-phone')), '0772 123456');
    await next(t);
    expect(stepLabel(t), startsWith('Step 2 of 9'));
    expect(fake.applications, hasLength(1));

    await t.enterText(find.byKey(const Key('reg-otp')), '000000');
    await settle(t);
    expect(find.textContaining('That code is not correct.'), findsOneWidget);
    expect(stepLabel(t), startsWith('Step 2 of 9'));

    await t.enterText(find.byKey(const Key('reg-otp')), FakeBackend.otp);
    await settle(t);
    expect(stepLabel(t), startsWith('Step 3 of 9'));

    // Draft survives for resume.
    final saved = await store.load();
    expect(saved!.applicationId, fake.applications.keys.single);
    expect(saved.token, isNotNull);
    expect(saved.step, RegStep.personal.index);

    // Personal details: required fields block progress.
    await next(t);
    expect(stepLabel(t), startsWith('Step 3 of 9'));
    expect(find.text('Required'), findsWidgets);
    expect(find.text('Choose your date of birth'), findsOneWidget);
  });

  testWidgets('foreign nationality switches ID type options to passport', (t) async {
    tallView(t);
    final (state, _) = await makeState();
    final d = RegistrationDraft(applicationId: 'app_x', token: 't', step: RegStep.personal.index);
    await t.pumpWidget(wrap(state, RegistrationFlow(store: DraftStore(), initialDraft: d, scheme: scheme)));
    await settle(t);
    expect(find.text('National ID (NIN)'), findsOneWidget);

    await t.tap(find.text('Uganda').first); // nationality field
    await settle(t);
    await t.enterText(find.widgetWithText(TextField, 'Search country'), 'Kenya');
    await settle(t);
    await t.tap(find.widgetWithText(ListTile, 'Kenya'));
    await settle(t);
    expect(find.text('Passport'), findsOneWidget);
    expect(find.text('National ID (NIN)'), findsNothing);
    expect(find.text('Expiry date'), findsOneWidget);
    expect(d.details.idType, 'PASSPORT');
  });

  testWidgets('resume → documents → review → terms → PIN → submitted applicant', (t) async {
    tallView(t);
    final (state, fake) = await makeState();
    // An application already verified by OTP (resume case).
    final appId = (await state.api.request('POST', '/v1/register/start', body: {'phone': '256772123456', 'channel': 'sms'}) as Map)['applicationId'] as String;
    final token = (await state.api.request('POST', '/v1/register/$appId/verify', body: {'code': FakeBackend.otp}) as Map)['registrationToken'] as String;

    debugPickDocumentOverride = (ctx, name) async =>
        UploadFile(bytes: Uint8List.fromList(List.filled(1000, 1)), filename: '$name.jpg', contentType: 'image/jpeg');
    addTearDown(() => debugPickDocumentOverride = null);

    final store = DraftStore();
    await t.pumpWidget(wrap(state, RegistrationFlow(store: store, initialDraft: completeDraft(appId, token), scheme: scheme)));
    await settle(t);
    expect(stepLabel(t), startsWith('Step 5 of 9'));

    await next(t); // saves details (PUT) then documents
    expect(fake.applications[appId]!['details']['firstName'], 'Amina');
    expect(fake.applications[appId]!['details']['referralSource'], 'friend_family');
    // The real Details shape (gateway routers/registration.py).
    final sent = fake.applications[appId]!['details'] as Map;
    expect(sent['residentialAddress'], {'street': 'Plot 1, Kampala', 'district': 'Kampala', 'country': 'UG'});
    expect(sent['nextOfKin'], containsPair('phone', '+256701000222'));
    expect(sent['memberCategory'], 'ordinary');
    expect(sent['identification'], containsPair('type', 'NATIONAL_ID'));
    expect(stepLabel(t), startsWith('Step 6 of 9'));

    // Continue is disabled until every required document is uploaded.
    expect(t.widget<FilledButton>(find.byKey(const Key('reg-next'))).onPressed, isNull);
    for (final k in ['id_front', 'id_back', 'selfie']) {
      await t.tap(find.byKey(Key('doc-$k')));
      await settle(t);
    }
    expect(fake.applications[appId]!['docs'], ['id_front', 'id_back', 'selfie']);
    await next(t);
    expect(stepLabel(t), startsWith('Step 7 of 9'));
    expect(find.text('Amina Okello'), findsOneWidget);

    await next(t);
    expect(stepLabel(t), startsWith('Step 8 of 9'));
    expect(t.widget<FilledButton>(find.byKey(const Key('reg-next'))).onPressed, isNull);
    for (final k in ['accept-rules', 'accept-privacy', 'accept-terms']) {
      await t.tap(find.byKey(Key(k)));
      await t.pump();
    }
    await next(t);
    expect(stepLabel(t), startsWith('Step 9 of 9'));

    Future<void> pin(String p) async {
      for (final c in p.split('')) {
        await t.tap(find.text(c).last);
        await t.pump();
      }
      await settle(t);
    }

    await pin('1234'); // weak
    expect(find.textContaining('too easy to guess'), findsOneWidget);
    await pin('1357');
    expect(find.text('Confirm your PIN'), findsOneWidget);
    await pin('1357');
    await settle(t, const Duration(milliseconds: 500));

    expect(fake.applications[appId]!['status'], 'submitted');
    expect(fake.applications[appId]!['pin'], '1357');
    expect(fake.regTokens.containsValue(appId), isFalse, reason: 'registration token retired at submit');
    expect(state.phase, AuthPhase.applicant);
    expect(state.applicationId, appId);
    expect(await store.load(), isNull, reason: 'draft deleted after submit');
    state.lock(); // stop the idle-lock timer
    await settle(t);
  });

  testWidgets('expired registration token sends the applicant back to OTP, then onwards', (t) async {
    tallView(t);
    final (state, fake) = await makeState();
    final appId = (await state.api.request('POST', '/v1/register/start', body: {'phone': '256772123456', 'channel': 'sms'}) as Map)['applicationId'] as String;
    await t.pumpWidget(wrap(state, RegistrationFlow(store: DraftStore(), initialDraft: completeDraft(appId, 'expired-token'), scheme: scheme)));
    await settle(t);
    await next(t);
    expect(stepLabel(t), startsWith('Step 2 of 9'));
    expect(find.textContaining('confirm your phone again'), findsOneWidget);
    await t.enterText(find.byKey(const Key('reg-otp')), FakeBackend.otp);
    await settle(t);
    expect(stepLabel(t), startsWith('Step 5 of 9'), reason: 'returns to where they were');
    await next(t);
    expect(stepLabel(t), startsWith('Step 6 of 9'));
    expect(fake.applications[appId]!['details'], isNotNull);
  });
}
