import 'dart:io';

/// The packaged FLOW starts the agent with FLOW_AGENT_CODE_FILE set to
/// %LOCALAPPDATA%\FLOW\agent_code.txt (see the launcher), and the agent writes
/// its current pairing code there. When that file exists, the app pairs by
/// itself instead of asking the person to copy the code from a console they
/// cannot see. Without the file (a developer run), nothing changes.
Future<String?> readAgentCode() async {
  final base = Platform.environment['LOCALAPPDATA'];
  if (base == null || base.isEmpty) return null;
  final file = File('$base${Platform.pathSeparator}FLOW${Platform.pathSeparator}agent_code.txt');
  try {
    if (!await file.exists()) return null;
    final code = (await file.readAsString()).trim();
    return RegExp(r'^\d{6}$').hasMatch(code) ? code : null;
  } on FileSystemException {
    return null;
  }
}
