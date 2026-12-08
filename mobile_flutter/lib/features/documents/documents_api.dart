import 'dart:typed_data';
import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Statement kinds. GET /v1/statements.pdf takes accountType savings | share | loan for the
/// member's own accounts; [institution] uses GET /v1/statements/institution/{id}.pdf instead.
class StatementAccountType {
  static const savings = 'savings';
  static const share = 'share';
  static const loan = 'loan';
  static const institution = 'institution';
}

extension DocumentsApi on GatewayApi {
  Future<Uint8List> statementPdf({
    required String accountType,
    required int accountId,
    required DateTime from,
    required DateTime to,
  }) =>
      accountType == StatementAccountType.institution
          ? getBytes('/v1/statements/institution/$accountId.pdf', query: {'from': isoDate(from), 'to': isoDate(to)})
          : getBytes('/v1/statements.pdf', query: {
        'accountType': accountType,
        'accountId': accountId,
        'from': isoDate(from),
        'to': isoDate(to),
            });

  /// GET /v1/receipts/{intentId}.pdf (posted payments only).
  Future<Uint8List> receiptPdf(String intentId) => getBytes('/v1/receipts/${Uri.encodeComponent(intentId)}.pdf');
}
