import 'dart:io';
import 'dart:typed_data';
import 'package:path_provider/path_provider.dart';
import 'package:share_plus/share_plus.dart';

/// Writes the file to the app's temporary folder and opens the share sheet
/// (Save to Files / Drive / WhatsApp / email). Returns a short message for a toast.
Future<String> saveBytes(Uint8List bytes, String filename, {String mime = 'application/pdf'}) async {
  final dir = await getTemporaryDirectory();
  final file = File('${dir.path}/$filename');
  await file.writeAsBytes(bytes, flush: true);
  await SharePlus.instance.share(ShareParams(files: [XFile(file.path, mimeType: mime)], subject: filename));
  return 'Ready to save or share $filename';
}
