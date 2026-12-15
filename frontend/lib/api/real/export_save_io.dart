import 'dart:io';
import 'dart:typed_data';

/// Beta feedback (Dec 2026): "Export my data" only showed the server path
/// `/me/data-export/<id>/download` as text. Nobody could open it, because it needs
/// the login token. Now the app downloads it itself and saves it to the person's
/// Downloads folder (or Documents, or the temp folder), then shows the file in
/// Explorer. Returns the saved file's path, or null if it could not be saved.
/// [folders] and [reveal] are for tests.
Future<String?> saveExport(Uint8List bytes, String fileName,
    {List<String>? folders, bool reveal = true}) async {
  final env = Platform.environment;
  final home = env['USERPROFILE'] ?? env['HOME'];
  final sep = Platform.pathSeparator;
  folders ??= [
    if (home != null && home.isNotEmpty) '$home${sep}Downloads',
    if (home != null && home.isNotEmpty) '$home${sep}Documents',
    Directory.systemTemp.path,
  ];
  for (final folder in folders) {
    try {
      final dir = Directory(folder);
      if (!await dir.exists()) continue;
      var file = File('$folder$sep$fileName');
      var n = 1;
      while (await file.exists()) {
        final dot = fileName.lastIndexOf('.');
        final name = dot < 0 ? '$fileName ($n)' : '${fileName.substring(0, dot)} ($n)${fileName.substring(dot)}';
        file = File('$folder$sep$name');
        n++;
      }
      await file.writeAsBytes(bytes, flush: true);
      if (reveal && Platform.isWindows) {
        // Open Explorer with the new file selected. Not awaited: never block the app on it.
        Process.run('explorer.exe', ['/select,', file.path]).ignore();
      }
      return file.path;
    } on FileSystemException {
      continue;
    }
  }
  return null;
}
