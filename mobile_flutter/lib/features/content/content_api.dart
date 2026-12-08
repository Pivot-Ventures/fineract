import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// GET /v1/announcements (WS-G).
/// ASSUMPTION: {items:[{id,title,body,category,publishedAt,pinned,url?}]};
/// category "opportunity" = new savings / investment opportunities (scope 5.4).
class Announcement {
  Announcement(Map<String, dynamic> m)
      : id = jStr(m['id']),
        title = jStr(m['title']),
        body = jStr(m['body'] ?? m['summary']),
        category = jStr(m['category'], 'general'),
        publishedAt = jDate(m['publishedAt'] ?? m['createdAt']),
        pinned = jBool(m['pinned']),
        url = jStrOrNull(m['url']);
  final String id;
  final String title;
  final String body;
  final String category;
  final DateTime? publishedAt;
  final bool pinned;
  final String? url;
  bool get isOpportunity => category == 'opportunity' || category == 'investment';
}

/// GET /v1/education (WS-G). ASSUMPTION: {items:[{id,title,summary,body,category,minutes,url?}]}
class Lesson {
  Lesson(Map<String, dynamic> m)
      : id = jStr(m['id']),
        title = jStr(m['title']),
        summary = jStr(m['summary']),
        body = jStr(m['body']),
        category = jStr(m['category'], 'Basics'),
        minutes = jInt(m['minutes'] ?? m['readMinutes']),
        url = jStrOrNull(m['url']);
  final String id;
  final String title;
  final String summary;
  final String body;
  final String category;
  final int minutes;
  final String? url;
}

extension ContentApi on GatewayApi {
  Future<List<Announcement>> announcements({String? category}) async =>
      jItems(await request('GET', '/v1/announcements', query: {'category': category}), ['items', 'announcements'])
          .map(Announcement.new)
          .toList();

  Future<List<Lesson>> education() async =>
      jItems(await request('GET', '/v1/education'), ['items', 'lessons']).map(Lesson.new).toList();
}
