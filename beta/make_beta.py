# beta/make_beta.py
# Builds the FLOW beta zips. Testers get one folder with FLOW.exe and README.txt;
# everything else is in a hidden "runtime" folder, and the backend ships as
# compiled Python only (no .py source).
#
# Run on Windows, from the FLOW folder (any Python 3.9+ works, your venv is fine):
#   python beta\make_beta.py --participant P01 P02 P03
#
# The first run asks for the study sheet's web app URL and token (from the Google
# Apps Script setup, see Backend\study\sheet_script.gs) and keeps them in
# beta_build\study.env for next time.
#
# Layout of each zip (FLOW-beta-<code>.zip):
#   FLOW\FLOW.exe               the launcher (beta\launcher\launcher.c)
#   FLOW\README.txt
#   FLOW\runtime\python\        portable Python 3.11 with every backend package
#   FLOW\runtime\app\           the desktop app (flutter build windows)
#   FLOW\runtime\backend\       backend + sensor agent, compiled (.pyc), own .env, SQLite
#
# Slow parts (portable Python ~10 min, app build ~3 min) are done once and reused;
# after code changes add --rebuild app (frontend) or --rebuild python (requirements).

import argparse
import os
import secrets
import stat
import time
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # the FLOW folder
BETA = ROOT / "beta"
BUILD = ROOT / "beta_build"
OUT = BUILD / "FLOW"
RT = OUT / "runtime"
DIST = ROOT / "dist"
CACHE = BUILD / "cache"
STUDY_ENV = BUILD / "study.env"

PY_VERSION = "3.11.9"
PY_EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
FACE_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/"
                  "face_landmarker/float16/latest/face_landmarker.task")
API = "http://127.0.0.1:8002"
TEST_ONLY_PACKAGES = {"pytest", "httpx", "httpx2"}

# Left out of the tester copy of Backend
BACKEND_SKIP = shutil.ignore_patterns(
    "tests", "venv", ".venv", "__pycache__", ".pytest_cache", ".env", ".env.*", "*.db", "*.log",
    "study_outbox.jsonl", "study_sent.json", ".agent_token", "*.spec", "check_*.py", "bench.py", "build", "dist",
)


def step(text: str) -> None:
    print(f"\n== {text}")


def run(cmd, **kw) -> None:
    print("   >", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def download(url: str, dest: Path) -> Path:
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"   downloading {url}")
        urllib.request.urlretrieve(url, dest)
    return dest


def embedded_python() -> Path:
    return RT / "python" / "python.exe"


def clear(path: Path) -> None:
    r"""Delete a folder from an earlier build. On Windows, OneDrive, antivirus or a
    still-running copy can hold a folder for a moment ("Access is denied"), so retry,
    and if it stays locked move it aside to beta_build\old (never zipped)."""
    if not path.exists():
        return

    def unlock(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)            # read-only files (OneDrive sometimes sets this)
        func(p)

    for _ in range(10):
        try:
            shutil.rmtree(path, onerror=unlock)
            return
        except OSError:
            time.sleep(1)
    aside = BUILD / "old" / f"{path.name}-{int(time.time())}"
    aside.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(path, aside)
        print(f"   {path.name} was locked; moved it to {aside} (delete that later)")
    except OSError:
        sys.exit(f"Can't remove {path}: it is in use. Pause OneDrive, close FLOW and VS Code, then run again.")
    shutil.rmtree(aside, ignore_errors=True)


# ── the pieces ────────────────────────────────────────────

def reuse_old_python() -> None:
    r"""An earlier make_beta.py kept Python in beta_build\FLOW\python. Move it into
    runtime\ instead of downloading and installing everything again. The old app
    build and backend copy are dropped: they are rebuilt with the current settings."""
    old, new = OUT / "python", RT / "python"
    if old.exists() and not new.exists():
        step("Reusing the portable Python from the earlier build")
        shutil.move(str(old), str(new))
        pth = next(new.glob("python3*._pth"))
        pth.write_text("\n".join([pth.stem + ".zip", ".", r"..\backend", "import site", ""]))
    for leftover in ("app", "backend", "logs", "launcher.pyw", "Start FLOW.cmd", "README.txt"):
        path = OUT / leftover
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()


def build_python(dest: Path) -> None:
    """Portable Python: the official 'embeddable' zip, with pip and our packages added."""
    step(f"Portable Python {PY_VERSION} (the slow part, done once)")
    clear(dest)
    with zipfile.ZipFile(download(PY_EMBED_URL, CACHE / Path(PY_EMBED_URL).name)) as z:
        z.extractall(dest)
    # The ._pth file is this Python's whole search path: add the backend folder and
    # turn on 'import site' so pip-installed packages are found.
    pth = next(dest.glob("python3*._pth"))
    pth.write_text("\n".join([pth.stem + ".zip", ".", r"..\backend", "import site", ""]))
    py = dest / "python.exe"
    run([py, download(GET_PIP_URL, CACHE / "get-pip.py"), "--no-warn-script-location"])
    reqs = CACHE / "requirements-beta.txt"
    lines = (ROOT / "Backend" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    reqs.write_text("\n".join(l for l in lines if l.split("==")[0].split("#")[0].strip() not in TEST_ONLY_PACKAGES))
    run([py, "-m", "pip", "install", "--no-warn-script-location", "-r", reqs])
    run([py, "-c", "import fastapi, uvicorn, sqlalchemy, mediapipe, cv2, pynput, win32gui, websockets; "
                   "print('   packages OK')"])


def build_app(dest: Path) -> None:
    """The Windows desktop app, pointed at the local backend (the agent stays on 8765)."""
    step("Windows app (flutter build windows)")
    flutter = shutil.which("flutter") or shutil.which("flutter.bat")
    if not flutter:
        sys.exit("Flutter is not on PATH.")
    run([flutter, "build", "windows", "--release", f"--dart-define=FLOW_API_URL={API}"], cwd=ROOT / "frontend")
    release = ROOT / "frontend" / "build" / "windows" / "x64" / "runner" / "Release"
    if not (release / "flow.exe").exists():
        sys.exit(f"Build finished but {release / 'flow.exe'} is missing.")
    clear(dest)
    shutil.copytree(release, dest)


def copy_backend(dest: Path, python: Path) -> None:
    """Fresh copy of Backend, then compiled to .pyc and the .py source removed."""
    step("Backend and agent (compiled, no source)")
    clear(dest)
    shutil.copytree(ROOT / "Backend", dest, ignore=BACKEND_SKIP)
    model = dest / "ml_models" / "face_landmarker.task"
    if not model.exists():
        download(FACE_MODEL_URL, CACHE / model.name)
        shutil.copy2(CACHE / model.name, model)
    # -b writes x.pyc next to x.py, so imports work once the .py files are gone.
    run([python, "-m", "compileall", "-b", "-q", "-f", dest])
    removed = 0
    for src in dest.rglob("*.py"):
        if src.with_suffix(".pyc").exists():
            src.unlink()
            removed += 1
    for cache in dest.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    print(f"   compiled and removed {removed} source files")


def copy_launcher() -> None:
    if (RT / "python").exists():
        shutil.copy2(BETA / "sitecustomize.py", RT / "python" / "sitecustomize.py")
    shutil.copy2(BETA / "launcher" / "FLOW.exe", OUT / "FLOW.exe")
    shutil.copy2(BETA / "README_TESTER.txt", OUT / "README.txt")


# ── per participant ──────────────────────────────────────

def study_settings(args) -> dict:
    saved = {}
    if STUDY_ENV.exists():
        for line in STUDY_ENV.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                saved[k.strip()] = v.strip()
    url = args.study_url or saved.get("STUDY_URL") or input("Study sheet web app URL: ").strip()
    token = args.study_token or saved.get("STUDY_TOKEN") or input("Study token: ").strip()
    gemini = args.gemini_key if args.gemini_key is not None else saved.get("GEMINI_API_KEY", "none")
    BUILD.mkdir(exist_ok=True)
    STUDY_ENV.write_text(f"STUDY_URL={url}\nSTUDY_TOKEN={token}\nGEMINI_API_KEY={gemini}\n", encoding="utf-8")
    return {"STUDY_URL": url, "STUDY_TOKEN": token, "GEMINI_API_KEY": gemini}


def env_for(code: str, study: dict) -> str:
    return "\n".join([
        "# FLOW beta: settings for this tester's copy (made by make_beta.py)",
        "DATABASE_URL=sqlite:///./flow.db",               # a file next to the backend, no MySQL
        f"JWT_SECRET_KEY={secrets.token_hex(32)}",         # different for every copy
        f"GEMINI_API_KEY={study['GEMINI_API_KEY']}",
        "GOOGLE_CLIENT_ID=none",
        f"APP_URL={API}",
        f"PARTICIPANT_CODE={code}",
        f"STUDY_URL={study['STUDY_URL']}",
        f"STUDY_TOKEN={study['STUDY_TOKEN']}",
        "",
    ])


def make_zip(code: str, study: dict) -> Path:
    DIST.mkdir(exist_ok=True)
    target = DIST / f"FLOW-beta-{code}.zip"
    print(f"   writing {target.name}")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(OUT.rglob("*")):
            rel = f.relative_to(OUT)
            if not f.is_file() or f.name == ".env" or rel.parts[:2] == ("runtime", "logs"):
                continue
            z.write(f, Path("FLOW") / rel)
        z.writestr("FLOW/runtime/backend/.env", env_for(code, study))
    return target


def main() -> None:
    p = argparse.ArgumentParser(description="Build FLOW beta zips for testers.")
    p.add_argument("--participant", nargs="+", required=True, help="participant codes, e.g. P01 P02")
    p.add_argument("--study-url")
    p.add_argument("--study-token")
    p.add_argument("--gemini-key", help="Gemini API key for the AI features (default: off)")
    p.add_argument("--rebuild", choices=["app", "python", "all"], help="redo a slow part after changes")
    p.add_argument("--no-app", action="store_true", help=argparse.SUPPRESS)      # for testing on Linux
    p.add_argument("--no-python", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()

    study = study_settings(args)
    RT.mkdir(parents=True, exist_ok=True)
    reuse_old_python()
    if not args.no_python and (args.rebuild in ("python", "all") or not embedded_python().exists()):
        build_python(RT / "python")
    if not args.no_app and (args.rebuild in ("app", "all") or not (RT / "app" / "flow.exe").exists()):
        build_app(RT / "app")
    # always fresh: quick, and picks up code changes
    copy_backend(RT / "backend", Path(sys.executable) if args.no_python else embedded_python())
    copy_launcher()

    step("Zips")
    for code in args.participant:
        make_zip(code, study)
    print(f"\nDone. Send each tester their own zip from {DIST}.")


if __name__ == "__main__":
    main()
