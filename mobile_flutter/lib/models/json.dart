/// Tolerant JSON readers: gateway modules are built in parallel, so a missing or differently
/// typed field must degrade to a sensible default instead of crashing a screen.
library;

Map<String, dynamic> jMap(Object? v) =>
    v is Map ? v.map((k, val) => MapEntry('$k', val)) : <String, dynamic>{};

List<Map<String, dynamic>> jList(Object? v) =>
    v is List ? v.whereType<Map>().map(jMap).toList() : <Map<String, dynamic>>[];

/// A list either at the top level or under one of [keys] (`items`, `data`, ...).
List<Map<String, dynamic>> jItems(Object? v, [List<String> keys = const ['items']]) {
  if (v is List) return jList(v);
  final m = jMap(v);
  for (final k in keys) {
    if (m[k] is List) return jList(m[k]);
  }
  return const [];
}

double jNum(Object? v, [double fallback = 0]) {
  if (v is num) return v.toDouble();
  if (v is String) return double.tryParse(v) ?? fallback;
  return fallback;
}

int jInt(Object? v, [int fallback = 0]) => jNum(v, fallback.toDouble()).round();

int? jIntOrNull(Object? v) => v == null ? null : (v is num ? v.toInt() : int.tryParse('$v'));

String jStr(Object? v, [String fallback = '']) => v == null ? fallback : '$v';

String? jStrOrNull(Object? v) => v == null || '$v'.isEmpty ? null : '$v';

bool jBool(Object? v) => v == true || v == 'true' || v == 1;

/// ISO date or datetime → DateTime (local), null when absent/unparseable. Accepts epoch seconds.
DateTime? jDate(Object? v) {
  if (v == null) return null;
  if (v is num) return DateTime.fromMillisecondsSinceEpoch((v * 1000).round());
  if (v is List && v.length >= 3) return DateTime(jInt(v[0]), jInt(v[1]), jInt(v[2]));
  return DateTime.tryParse('$v')?.toLocal();
}

const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

String fmtDate(DateTime? d) => d == null ? '—' : '${d.day} ${_months[d.month - 1]} ${d.year}';

String fmtDateTime(DateTime? d) => d == null
    ? '—'
    : '${fmtDate(d)}, ${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';

/// yyyy-mm-dd for API payloads.
String isoDate(DateTime d) =>
    '${d.year.toString().padLeft(4, '0')}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';
