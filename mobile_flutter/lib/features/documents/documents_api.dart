import 'dart:typed_data';
import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Account types accepted by GET /v1/statements.pdf (WS-G).
/// ASSUMPTION: savings | shares | child_savings | institution_savings.
class StatementAccountType {
  static const savings = 'savings';
  static const shares = 'shares';
  static const childSavings = 'child_savings';
  static const institutionSavings = 'institution_savings';
}

extension DocumentsApi on GatewayApi {
  Future<Uint8List> statementPdf({
    required String accountType,
    required int accountId,
    required DateTime from,
    required DateTime to,
  }) =>
      getBytes('/v1/statements.pdf', query: {
        'accountType': accountType,
        'accountId': accountId,
        'from': isoDate(from),
        'to': isoDate(to),
      });

  Future<Uint8List> receiptPdf(String intentId) => getBytes('/v1/receipts/${Uri.encodeComponent(intentId)}.pdf');
}
