import 'dart:typed_data';
import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// One span of rendered post text: {text, bold?, italic?, href?}.
class ContentSpan {
  ContentSpan(Map<String, dynamic> m)
      : text = jStr(m['text']),
        bold = jBool(m['bold']),
        italic = jBool(m['italic']),
        href = jStrOrNull(m['href']);
  final String text;
  final bool bold;
  final bool italic;
  final String? href;
}

/// One rendered block: {type: p | h | li | quote, level?, spans:[ContentSpan]}.
class ContentBlock {
  ContentBlock(Map<String, dynamic> m)
      : type = jStr(m['type'], 'p'),
        level = jInt(m['level'], 2),
        spans = jList(m['spans']).map(ContentSpan.new).toList();
  final String type;
  final int level;
  final List<ContentSpan> spans;
  String get text => spans.map((s) => s.text).join();
}

/// A post from the content module (gateway app/routers/content.py `member_view`):
/// {id, title, summary, blocks, category, publishedAt, expiresAt, pinned, hasAttachment,
///  attachmentName, read}. category: announcement | opportunity | agm_notice | education.
class Announcement {
  Announcement(Map<String, dynamic> m)
      : id = jInt(m['id']),
        title = jStr(m['title']),
        summary = jStr(m['summary']),
        blocks = jList(m['blocks']).map(ContentBlock.new).toList(),
        category = jStr(m['category'], 'announcement'),
        publishedAt = jDate(m['publishedAt']),
        pinned = jBool(m['pinned']),
        hasAttachment = jBool(m['hasAttachment']),
        attachmentName = jStrOrNull(m['attachmentName']),
        read = jBool(m['read']);
  final int id;
  final String title;
  final String summary;
  final List<ContentBlock> blocks;
  final String category;
  final DateTime? publishedAt;
  final bool pinned;
  final bool hasAttachment;
  final String? attachmentName;
  final bool read;

  bool get isOpportunity => category == 'opportunity';
  bool get isAgmNotice => category == 'agm_notice';

  /// Plain text of the whole post (lists as bullets), or the summary when there are no blocks.
  String get body => blocks.isEmpty
      ? summary
      : blocks.map((b) => b.type == 'li' ? '• ${b.text}' : b.text).join('\n\n');

  /// Links in the post, in order.
  List<ContentSpan> get links => [for (final b in blocks) ...b.spans.where((s) => s.href != null)];
}

/// GET /v1/education: the same post shape, category `education`.
class Lesson extends Announcement {
  Lesson(super.m);

  /// Reading time at ~200 words a minute.
  int get minutes => (body.split(RegExp(r'\s+')).length / 200).ceil();
}

extension ContentApi on GatewayApi {
  /// GET /v1/announcements?category&limit&offset → {items, total, unread} (members only).
  Future<List<Announcement>> announcements({String? category}) async =>
      jItems(await request('GET', '/v1/announcements', query: {'category': category, 'limit': 50})).map(Announcement.new).toList();

  /// GET /v1/public/announcements → {items} (no sign-in; for applicants and the welcome screen).
  Future<List<Announcement>> publicAnnouncements() async =>
      jItems(await request('GET', '/v1/public/announcements', query: {'limit': 10})).map(Announcement.new).toList();

  /// GET /v1/education → {items, total, unread}.
  Future<List<Lesson>> education() async =>
      jItems(await request('GET', '/v1/education', query: {'limit': 50})).map(Lesson.new).toList();

  /// POST /v1/announcements/{id}/read.
  Future<void> markRead(int id) => request('POST', '/v1/announcements/$id/read');

  /// GET /v1/content/{id}/attachment.pdf.
  Future<Uint8List> contentAttachment(int id) => getBytes('/v1/content/$id/attachment.pdf');
}
