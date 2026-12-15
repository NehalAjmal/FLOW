import 'dart:typed_data';

/// Web: nothing to save to. Returns null, so the app keeps showing the link.
Future<String?> saveExport(Uint8List bytes, String fileName,
        {List<String>? folders, bool reveal = true}) async =>
    null;
