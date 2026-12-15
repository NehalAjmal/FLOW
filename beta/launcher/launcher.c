/* FLOW.exe: the one file beta testers double-click.
 *
 * Layout next to this exe:
 *   runtime\python\pythonw.exe   portable Python with every package
 *   runtime\backend\             the backend and the sensor agent (compiled, no source)
 *   runtime\app\flow.exe         the desktop app
 *   runtime\logs\                backend.log, agent.log (for support)
 *
 * What it does:
 *   1. If the backend already answers on 127.0.0.1:8002, FLOW is running:
 *      just open the app (it brings the open window to the front) and exit.
 *   2. Otherwise: update the database, start the backend and the agent with no
 *      console windows, wait until the backend answers, then open the app.
 *   3. All of them run inside a Windows job object, so when the tester quits
 *      FLOW (tray > Quit) or this launcher ends for any reason, the backend and
 *      the agent stop too.
 *
 * The agent writes its pairing code to %LOCALAPPDATA%\FLOW\agent_code.txt
 * (FLOW_AGENT_CODE_FILE), where the app reads it, so testers never pair by hand.
 *
 * Build: apply_and_run.ps1 builds it with Visual Studio (cl.exe). With MinGW instead:
 *   x86_64-w64-mingw32-windres icon.rc -O coff -o icon.o
 *   x86_64-w64-mingw32-gcc -O2 -municode -mwindows launcher.c icon.o -o FLOW.exe -lws2_32
 */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <shlobj.h>
#include <wchar.h>
#include <string.h>

#define PORT 8002
#define MAX_WAIT_SEC 180

static wchar_t root[MAX_PATH], rt[MAX_PATH], pyw[MAX_PATH], backend[MAX_PATH], app[MAX_PATH], appdir[MAX_PATH], logs[MAX_PATH];
static HANDLE job;

static void fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, L"FLOW", MB_OK | MB_ICONERROR);
}

static int backend_up(void) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return 0;
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons(PORT);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int ok = connect(s, (struct sockaddr *)&a, sizeof a) == 0;
    if (ok) {   /* a real HTTP answer, not just an open port */
        const char req[] = "GET /api/ping HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n";
        char buf[64] = {0};
        DWORD t = 2000;
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&t, sizeof t);
        ok = send(s, req, sizeof req - 1, 0) > 0 && recv(s, buf, sizeof buf - 1, 0) > 12 &&
             strncmp(buf + 9, "200", 3) == 0;
    }
    closesocket(s);
    return ok;
}

static HANDLE open_log(const wchar_t *name) {
    wchar_t path[MAX_PATH];
    swprintf(path, MAX_PATH, L"%ls\\%ls", logs, name);
    SECURITY_ATTRIBUTES sa = {sizeof sa, NULL, TRUE};   /* inheritable */
    HANDLE h = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    return h;
}

/* Start pythonw with args in the backend folder, output to a log file, inside the job. */
static HANDLE run_python(const wchar_t *args, const wchar_t *log) {
    wchar_t cmd[2048];
    swprintf(cmd, 2048, L"\"%ls\" %ls", pyw, args);
    HANDLE out = open_log(log);
    STARTUPINFOW si = {sizeof si};
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = NULL;
    si.hStdOutput = out;
    si.hStdError = out;
    PROCESS_INFORMATION pi;
    BOOL ok = CreateProcessW(NULL, cmd, NULL, NULL, TRUE, CREATE_NO_WINDOW | CREATE_SUSPENDED,
                             NULL, backend, &si, &pi);
    if (out != INVALID_HANDLE_VALUE) CloseHandle(out);
    if (!ok) return NULL;
    AssignProcessToJobObject(job, pi.hProcess);
    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);
    return pi.hProcess;
}

static HANDLE run_app(void) {
    wchar_t cmd[MAX_PATH + 4];
    swprintf(cmd, MAX_PATH + 4, L"\"%ls\"", app);
    STARTUPINFOW si = {sizeof si};
    PROCESS_INFORMATION pi;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, 0, NULL, appdir, &si, &pi)) return NULL;
    CloseHandle(pi.hThread);
    return pi.hProcess;
}

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR args, int show) {
    (void)h; (void)p; (void)args; (void)show;
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);

    GetModuleFileNameW(NULL, root, MAX_PATH);
    *wcsrchr(root, L'\\') = 0;
    swprintf(rt, MAX_PATH, L"%ls\\runtime", root);
    swprintf(pyw, MAX_PATH, L"%ls\\python\\pythonw.exe", rt);
    swprintf(backend, MAX_PATH, L"%ls\\backend", rt);
    swprintf(appdir, MAX_PATH, L"%ls\\app", rt);
    swprintf(app, MAX_PATH, L"%ls\\flow.exe", appdir);
    swprintf(logs, MAX_PATH, L"%ls\\logs", rt);

    if (GetFileAttributesW(pyw) == INVALID_FILE_ATTRIBUTES || GetFileAttributesW(app) == INVALID_FILE_ATTRIBUTES) {
        fail(L"FLOW is missing some of its files.\n\nUnzip the whole FLOW folder first (do not run FLOW.exe from inside the zip).");
        return 1;
    }
    /* Keep the folder tidy for testers: only FLOW.exe and README.txt show. */
    SetFileAttributesW(rt, FILE_ATTRIBUTE_HIDDEN);
    CreateDirectoryW(logs, NULL);

    if (backend_up()) {               /* already running: just show the window */
        HANDLE a = run_app();
        if (a) CloseHandle(a);
        return 0;
    }

    job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION lim = {0};
    lim.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    SetInformationJobObject(job, JobObjectExtendedLimitInformation, &lim, sizeof lim);

    /* Python settings for the children */
    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONDONTWRITEBYTECODE", L"1");
    wchar_t local[MAX_PATH], codefile[MAX_PATH];
    if (SUCCEEDED(SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, 0, local))) {
        swprintf(codefile, MAX_PATH, L"%ls\\FLOW\\agent_code.txt", local);
        SetEnvironmentVariableW(L"FLOW_AGENT_CODE_FILE", codefile);
    }

    HANDLE mig = run_python(L"-m migrations.run_all", L"backend.log");
    if (!mig) { fail(L"FLOW could not start Python. Please send the runtime\\logs folder to the study team."); return 1; }
    WaitForSingleObject(mig, 120000);
    DWORD code = 1;
    GetExitCodeProcess(mig, &code);
    CloseHandle(mig);
    if (code != 0) {
        fail(L"FLOW could not set up its database.\n\nPlease send the file runtime\\logs\\backend.log to the study team.");
        return 1;
    }

    HANDLE server = run_python(L"-m uvicorn main:app --host 127.0.0.1 --port 8002", L"backend.log");
    HANDLE agent = run_python(L"-m agent.main", L"agent.log");
    (void)agent;
    int up = 0;
    for (int i = 0; i < MAX_WAIT_SEC * 2 && !up; i++) {
        if (server && WaitForSingleObject(server, 0) == WAIT_OBJECT_0) break;   /* it crashed */
        up = backend_up();
        if (!up) Sleep(500);
    }
    if (!up) {
        fail(L"FLOW could not start.\n\nIf another copy of FLOW is open, quit it from the tray and try again. "
             L"Otherwise please send the file runtime\\logs\\backend.log to the study team.");
        return 1;   /* closing the job stops the backend and the agent */
    }

    HANDLE a = run_app();
    if (!a) { fail(L"FLOW could not open its window."); return 1; }
    WaitForSingleObject(a, INFINITE);    /* until the tester quits FLOW */
    CloseHandle(a);
    CloseHandle(job);                    /* stops the backend and the agent */
    return 0;
}
