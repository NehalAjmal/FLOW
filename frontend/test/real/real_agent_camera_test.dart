// Beta feedback (Dec 2026): "the camera is not working". When the camera could
// not start (or was still starting), setCamera threw, the sensor bridge dropped
// the whole agent connection, reconnected and tried again, forever.
import 'dart:convert';
import 'dart:io';

import 'package:flow/api/real/real_agent.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late HttpServer server;
  late List<Map<String, dynamic>> received;
  late bool cameraWorks;

  setUp(() async {
    received = [];
    cameraWorks = false;
    server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((req) async {
      final ws = await WebSocketTransformer.upgrade(req);
      Map<String, dynamic> status({bool camera = false}) => {
            'type': 'status', 'paired': true, 'behavior_on': true,
            'camera_on': camera, 'session_id': 's1', 'version': '1.1',
          };
      ws.add(jsonEncode(status()));
      ws.listen((raw) {
        final msg = jsonDecode(raw as String) as Map<String, dynamic>;
        received.add(msg);
        final on = msg['type'] == 'set_camera' && msg['on'] == true && cameraWorks;
        ws.add(jsonEncode(status(camera: on)));
      });
    });
  });

  tearDown(() => server.close(force: true));

  RealLocalAgentApi agent() =>
      RealLocalAgentApi('ws://127.0.0.1:${server.port}');

  test('a camera that fails to start does not throw, and is tried once per session', () async {
    final a = agent();
    await a.status();
    await a.setCamera(true);                    // no camera: must not throw
    await a.setCamera(true);                    // not sent again this session
    expect(received.where((m) => m['type'] == 'set_camera').length, 1);
    await a.disconnect();
  });

  test('a working camera is accepted', () async {
    cameraWorks = true;
    final a = agent();
    await a.status();
    await a.setCamera(true);
    expect(received.last, {'type': 'set_camera', 'on': true});
    await a.disconnect();
  });
}
