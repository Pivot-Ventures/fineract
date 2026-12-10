import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Support enquiries (gateway routers/engagement.py).
/// GET /v1/support/enquiries → {items:[Enquiry], slaHours}; Enquiry = {id (int), ref "ENQ-000123", subject,
/// category payments|membership|shares|savings|statements|app|other, status open|in_progress|pending_member|
/// resolved|closed, createdAt, updatedAt, firstResponseAt, lastMessageAt, lastAuthor member|staff}.
/// GET /v1/support/enquiries/{id} adds messages[{id, author member|staff, body, createdAt, attachments[]}].
class Enquiry {
  Enquiry(Map<String, dynamic> m)
      : id = jInt(m['id']),
        ref = jStr(m['ref']),
        subject = jStr(m['subject']),
        category = jStr(m['category'], 'other'),
        status = jStr(m['status'], 'open'),
        updatedAt = jDate(m['lastMessageAt'] ?? m['updatedAt'] ?? m['createdAt']),
        lastAuthor = jStr(m['lastAuthor']),
        messages = jList(m['messages']).map(EnquiryMessage.new).toList();
  final int id;
  final String ref;
  final String subject;
  final String category;
  final String status;
  final DateTime? updatedAt;

  /// member | staff: who wrote last.
  final String lastAuthor;
  final List<EnquiryMessage> messages;

  String get statusLabel => switch (status) {
        'open' => 'Open',
        'in_progress' => 'Being handled',
        'pending_member' => 'Replied',
        'resolved' => 'Resolved',
        'closed' => 'Closed',
        _ => status,
      };

  bool get done => status == 'resolved' || status == 'closed';
}

class EnquiryMessage {
  EnquiryMessage(Map<String, dynamic> m)
      : fromMember = jStr(m['author'], 'member') == 'member',
        body = jStr(m['body']),
        at = jDate(m['createdAt']);
  final bool fromMember;
  final String body;
  final DateTime? at;
}

/// Categories accepted by POST /v1/support/enquiries.
const enquiryCategories = {
  'payments': 'Payments & receipts',
  'membership': 'Membership & registration',
  'shares': 'Shares',
  'savings': 'Savings',
  'statements': 'Statements',
  'app': 'The app',
  'other': 'Something else',
};

extension SupportApi on GatewayApi {
  Future<List<Enquiry>> enquiries() async => jItems(await request('GET', '/v1/support/enquiries')).map(Enquiry.new).toList();

  Future<Enquiry> enquiry(int id) async => Enquiry(jMap(await request('GET', '/v1/support/enquiries/$id')));

  /// POST /v1/support/enquiries {subject (3-120), category, message} → enquiry with messages.
  Future<Enquiry> createEnquiry({required String subject, required String category, required String message}) async =>
      Enquiry(jMap(await request('POST', '/v1/support/enquiries', body: {'subject': subject, 'category': category, 'message': message})));

  Future<void> replyEnquiry(int id, String message) =>
      request('POST', '/v1/support/enquiries/$id/messages', body: {'message': message});
}
