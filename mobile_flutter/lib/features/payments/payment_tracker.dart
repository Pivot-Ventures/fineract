import 'dart:async';
import 'package:flutter/foundation.dart';
import '../../api/gateway_api.dart';
import 'payments_api.dart';

/// Polls a payment intent until it reaches a final state (see [PaymentIntent.isFinal]) or
/// [giveUpAfter] passes. `succeeded` is not final: the provider confirmed, but the money is only
/// in the account once the gateway reports `posted`.
class PaymentTracker extends ChangeNotifier {
  PaymentTracker(
    this._fetch,
    PaymentIntent initial, {
    this.interval = const Duration(seconds: 3),
    this.giveUpAfter = const Duration(minutes: 10),
  }) : intent = initial;

  /// Convenience: track through the gateway.
  factory PaymentTracker.forApi(GatewayApi api, PaymentIntent initial, {Duration? interval}) =>
      PaymentTracker((id) => api.payment(id), initial, interval: interval ?? const Duration(seconds: 3));

  final Future<PaymentIntent> Function(String id) _fetch;
  final Duration interval;
  final Duration giveUpAfter;

  PaymentIntent intent;
  Object? lastError;

  /// Polling stopped without a final state (member can refresh manually or check history).
  bool timedOut = false;
  bool get polling => _timer != null;

  Timer? _timer;
  DateTime? _startedAt;
  bool _inFlight = false;
  bool _disposed = false;

  void start() {
    if (intent.isFinal) return;
    _startedAt = DateTime.now();
    timedOut = false;
    _timer?.cancel();
    _timer = Timer.periodic(interval, (_) => refresh());
    notifyListeners();
  }

  void stop() {
    _timer?.cancel();
    _timer = null;
    if (!_disposed) notifyListeners();
  }

  Future<void> refresh() async {
    if (_inFlight || _disposed) return;
    _inFlight = true;
    try {
      intent = await _fetch(intent.id);
      lastError = null;
    } catch (e) {
      lastError = e;
    } finally {
      _inFlight = false;
    }
    if (_disposed) return;
    if (intent.isFinal) {
      _timer?.cancel();
      _timer = null;
    } else if (_startedAt != null && DateTime.now().difference(_startedAt!) > giveUpAfter) {
      _timer?.cancel();
      _timer = null;
      timedOut = true;
    }
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    super.dispose();
  }
}
