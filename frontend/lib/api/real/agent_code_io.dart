import 'dart:io';

/// The packaged FLOW starts the agent with FLOW_AGENT_CODE_FILE set to
/// %LOCALAPPDATA%\FLOW\agent_code.txt (see the launcher), and the agent writes
/// its current pairing code there. When that file exists, the app pairs by
/// itself instead of asking the person to copy the code from a console they
/// cannot see. Without the file (a developer run), nothing changes.
///
/// On a Mac the launcher (beta/mac/launcher.sh) uses
/// ~/Library/Application Support/FLOW/agent_code.txt instead.
Future<String?> readAgentCode() async {
  final env = Platform.environment;
  final String path;
  if (Platform.isMacOS) {
    final home = env['HOME'];
    if (home == null || home.isEmpty) return null;
    path = '$home/Library/Application Support/FLOW/agent_code.txt';
  } else {
    final base = env['LOCALAPPDATA'];
    if (base == null || base.isEmpty) return null;
    path = '$base${Platform.pathSeparator}FLOW${Platform.pathSeparator}agent_code.txt';
  }
  final file = File(path);
  try {
    if (!await file.exists()) return null;
    final code = (await file.readAsString()).trim();
    return RegExp(r'^\d{6}$').hasMatch(code) ? code : null;
  } on FileSystemException {
    return null;
  }
}
