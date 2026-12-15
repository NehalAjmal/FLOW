// "Export my data": save the finished export as a file (desktop), see export_save_io.dart.
// On the web there is no file system, so the download link is kept as it was.
export 'export_save_stub.dart' if (dart.library.io) 'export_save_io.dart';
