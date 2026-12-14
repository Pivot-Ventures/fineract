import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image/image.dart' as img;
import 'package:image_picker/image_picker.dart';
import '../../api/gateway_api.dart';
import '../../widgets/common.dart';

/// Uploads must be at most this size (gateway limit).
const int kMaxUploadBytes = 5 * 1024 * 1024;

/// Shrink an image until it fits [maxBytes]: re-encode as JPEG, lowering quality, then size.
/// Small images that already fit are returned unchanged. Pure Dart, so it runs on web too.
Uint8List compressImage(Uint8List input, {int maxBytes = kMaxUploadBytes, int maxSide = 2400}) {
  if (input.lengthInBytes <= maxBytes) return input;
  final decoded = img.decodeImage(input);
  if (decoded == null) throw const FormatException('This file is not a picture we can read.');
  var image = img.bakeOrientation(decoded);
  if (image.width > maxSide || image.height > maxSide) {
    image = image.width >= image.height ? img.copyResize(image, width: maxSide) : img.copyResize(image, height: maxSide);
  }
  for (var round = 0; round < 8; round++) {
    for (final q in const [85, 70, 55]) {
      final out = img.encodeJpg(image, quality: q);
      if (out.lengthInBytes <= maxBytes) return out;
    }
    image = img.copyResize(image, width: (image.width * 0.75).round());
  }
  throw const FormatException('This picture is too large even after compressing.');
}

Uint8List _compressIsolate(Uint8List b) => compressImage(b);

/// Tests replace the platform picker with this.
@visibleForTesting
Future<UploadFile?> Function(BuildContext context, String name)? debugPickDocumentOverride;

/// Ask camera or gallery (on the web: the browser's file picker) and return an upload ≤ 5 MB.
Future<UploadFile?> pickDocumentImage(BuildContext context, {required String name, ImagePicker? picker}) async {
  final override = debugPickDocumentOverride;
  if (override != null) return override(context, name);
  final p = picker ?? ImagePicker();
  ImageSource? source = ImageSource.gallery;
  if (!kIsWeb) {
    source = await showModalBottomSheet<ImageSource>(
      context: context,
      builder: (ctx) => SafeArea(
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          ListTile(leading: const Icon(Icons.photo_camera_rounded), title: const Text('Take a photo'), onTap: () => Navigator.pop(ctx, ImageSource.camera)),
          ListTile(leading: const Icon(Icons.photo_library_rounded), title: const Text('Choose from gallery'), onTap: () => Navigator.pop(ctx, ImageSource.gallery)),
        ]),
      ),
    );
    if (source == null) return null;
  }
  try {
    final x = await p.pickImage(source: source, maxWidth: 2400, maxHeight: 2400, imageQuality: 85);
    if (x == null) return null;
    final raw = await x.readAsBytes();
    final bytes = raw.lengthInBytes <= kMaxUploadBytes ? raw : await compute(_compressIsolate, raw);
    final isPng = bytes.length > 4 && bytes[0] == 0x89 && bytes[1] == 0x50;
    final jpeg = bytes.length > 2 && bytes[0] == 0xFF && bytes[1] == 0xD8;
    final type = jpeg ? 'image/jpeg' : (isPng ? 'image/png' : (x.mimeType ?? 'image/jpeg'));
    final ext = type == 'image/png' ? 'png' : 'jpg';
    return UploadFile(bytes: bytes, filename: '$name.$ext', contentType: type);
  } on FormatException catch (e) {
    if (context.mounted) showToast(context, e.message, error: true);
  } catch (e) {
    if (context.mounted) showToast(context, 'Could not use that picture: $e', error: true);
  }
  return null;
}
