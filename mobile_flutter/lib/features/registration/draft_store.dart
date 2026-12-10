import 'dart:convert';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import '../../models/json.dart';
import 'registration_models.dart';

/// An unfinished application, kept in secure storage so the applicant can resume after closing
/// the app or the browser tab. It holds personal data, so it never goes to plain prefs, and it is
/// deleted on submit or when the applicant starts over.
class RegistrationDraft {
  RegistrationDraft({
    this.applicationId,
    this.token,
    this.step = 0,
    this.phone = '',
    this.email = '',
    this.channel = 'sms',
    PersonalDetails? details,
    Set<String>? uploaded,
  })  : details = details ?? PersonalDetails(),
        uploaded = uploaded ?? <String>{};

  String? applicationId;
  String? token;
  int step;
  String phone;
  String email;
  String channel;
  PersonalDetails details;

  /// Document kinds already uploaded.
  Set<String> uploaded;

  Map<String, dynamic> toJson() => {
        'applicationId': applicationId,
        'token': token,
        'step': step,
        'phone': phone,
        'email': email,
        'channel': channel,
        'details': details.toJson(),
        'uploaded': uploaded.toList(),
      };

  static RegistrationDraft fromJson(Map<String, dynamic> m) => RegistrationDraft(
        applicationId: jStrOrNull(m['applicationId']),
        token: jStrOrNull(m['token']),
        step: jInt(m['step']),
        phone: jStr(m['phone']),
        email: jStr(m['email']),
        channel: jStr(m['channel'], 'sms'),
        details: PersonalDetails.fromJson(jMap(m['details'])),
        uploaded: (m['uploaded'] is List) ? (m['uploaded'] as List).map((e) => canonicalDocKind('$e')).toSet() : <String>{},
      );
}

class DraftStore {
  DraftStore([FlutterSecureStorage? storage])
      : _s = storage ?? const FlutterSecureStorage(aOptions: AndroidOptions(encryptedSharedPreferences: true));
  final FlutterSecureStorage _s;
  static const _key = 'zcs_registration_draft';

  Future<RegistrationDraft?> load() async {
    try {
      final raw = await _s.read(key: _key);
      if (raw == null) return null;
      return RegistrationDraft.fromJson(jMap(jsonDecode(raw)));
    } catch (_) {
      return null;
    }
  }

  Future<void> save(RegistrationDraft d) => _s.write(key: _key, value: jsonEncode(d.toJson()));
  Future<void> clear() => _s.delete(key: _key);
}
