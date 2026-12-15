// Beta feedback (Dec 2026): "Export my data" didn't let the user download anything.
// The app showed the server path /me/data-export/<id>/download as text, which
// needs the login token, so it could not be opened.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flow/api/models/auth.dart';
import 'package:flow/api/models/privacy.dart';
import 'package:flow/api/real/export_save_io.dart';
import 'package:flow/api/real/http_transport.dart';
import 'package:flow/api/real/real_auth_account.dart';
import 'package:flow/core/token_store.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  final seen = <String>[];
  final client = MockClient((req) async {
    seen.add('${req.method} ${req.url.path} ${req.headers['Authorization']}');
    if (req.url.path.endsWith('/download')) {
      return http.Response('{"sessions": []}', 200);
    }
    return http.Response(
        jsonEncode({'id': 'e1', 'status': 'ready', 'download_url': '/me/data-export/e1/download'}), 200);
  });
  HttpTransport transport() => HttpTransport(
      baseUrl: () => 'https://api.test/',
      tokens: MemoryTokenStore(const TokenPair(accessToken: 'tok', refreshToken: 'r')),
      client: client);

  test('a ready export is downloaded with the token and saved as a file', () async {
    final saved = <String, Uint8List>{};
    final api = RealPrivacyApi(transport(), save: (bytes, name) async {
      saved[name] = bytes;
      return 'C:\\Users\\t\\Downloads\\$name';
    });
    final job = await api.requestExport();
    expect(job.status, ExportStatus.ready);
    expect(job.downloadUrl, startsWith(r'C:\Users\t\Downloads\flow-data-'));
    expect(utf8.decode(saved.values.single), '{"sessions": []}');
    expect(seen.last, 'GET /api/v1/me/data-export/e1/download Bearer tok');
    await api.exportStatus('e1');                       // polling again doesn't save twice
    expect(saved.length, 1);
  });

  test('if saving fails, the job is shown as before', () async {
    final api = RealPrivacyApi(transport(), save: (_, _) async => null);
    expect((await api.requestExport()).downloadUrl, '/me/data-export/e1/download');
  });

  test('saveExport writes the file and never overwrites an older one', () async {
    final dir = await Directory.systemTemp.createTemp('flow_export');
    final bytes = Uint8List.fromList(utf8.encode('{}'));
    final a = await saveExport(bytes, 'flow-data.json', folders: [dir.path], reveal: false);
    final b = await saveExport(bytes, 'flow-data.json', folders: [dir.path], reveal: false);
    expect(File(a!).readAsStringSync(), '{}');
    expect(b, endsWith('flow-data (1).json'));
    await dir.delete(recursive: true);
  });
}
