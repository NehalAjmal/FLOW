// The pairing code the packaged app's agent writes for the app (beta build).
// On the web there is no file system, so there is never a code to read.
export 'agent_code_stub.dart' if (dart.library.io) 'agent_code_io.dart';
