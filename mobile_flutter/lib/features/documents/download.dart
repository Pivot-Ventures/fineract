import 'dart:typed_data';
import 'package:flutter/material.dart';
import '../../widgets/common.dart';
import '../../widgets/ui.dart';
import 'file_saver.dart';

/// Download [load] and hand it to the platform (share sheet on mobile, browser download on web).
Future<void> downloadAndSave(BuildContext context, Future<Uint8List> Function() load, String filename) async {
  showToast(context, 'Preparing $filename…', warn: true);
  final bytes = await guard(context, load);
  if (bytes == null || !context.mounted) return;
  try {
    final msg = await saveBytes(bytes, filename);
    if (context.mounted) showToast(context, msg);
  } catch (e) {
    if (context.mounted) showToast(context, 'Could not save the file: $e', error: true);
  }
}
