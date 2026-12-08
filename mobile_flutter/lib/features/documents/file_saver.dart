/// Save or share a downloaded file: share sheet on Android/iOS, browser download on the web.
library;

export 'file_saver_io.dart' if (dart.library.js_interop) 'file_saver_web.dart';
