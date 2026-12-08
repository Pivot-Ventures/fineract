import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Support enquiries (WS-G).
/// ASSUMPTION: POST /v1/support/enquiries {subject,category,message} → {id};
/// GET /v1/support/enquiries → {items:[{id,subject,category,status,updatedAt,lastMessage}]};
/// GET /v1/support/enquiries/{id} → {id,subject,status,messages:[{from:"member"|"staff",body,at}]};
/// POST /v1/support/enquiries/{id}/messages {message}.
class Enquiry {
  Enquiry(Map<String, dynamic> m)
      : id = jStr(m['id']),
        subject = jStr(m['subject']),
        category = jStr(m['category']),
        status = jStr(m['status'], 'open'),
        updatedAt = jDate(m['updatedAt'] ?? m['createdAt']),
        lastMessage = jStr(m['lastMessage']),
        messages = jList(m['messages']).map(EnquiryMessage.new).toList();
  final String id;
  final String subject;
  final String category;
  final String status;
  final DateTime? updatedAt;
  final String lastMessage;
  final List<EnquiryMessage> messages;
}

class EnquiryMessage {
  EnquiryMessage(Map<String, dynamic> m)
      : fromMember = jStr(m['from'], 'member') == 'member',
        body = jStr(m['body'] ?? m['message']),
        at = jDate(m['at'] ?? m['createdAt']);
  final bool fromMember;
  final String body;
  final DateTime? at;
}

extension SupportApi on GatewayApi {
  Future<List<Enquiry>> enquiries() async =>
      jItems(await request('GET', '/v1/support/enquiries'), ['items', 'enquiries']).map(Enquiry.new).toList();

  Future<Enquiry> enquiry(String id) async =>
      Enquiry(jMap(await request('GET', '/v1/support/enquiries/${Uri.encodeComponent(id)}')));

  Future<String> createEnquiry({required String subject, required String category, required String message}) async =>
      jStr(jMap(await request('POST', '/v1/support/enquiries', body: {'subject': subject, 'category': category, 'message': message}))['id']);

  Future<void> replyEnquiry(String id, String message) =>
      request('POST', '/v1/support/enquiries/${Uri.encodeComponent(id)}/messages', body: {'message': message});
}
