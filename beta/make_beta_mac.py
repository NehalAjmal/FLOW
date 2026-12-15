# beta/make_beta_mac.py
# Builds the Mac beta zips (the Windows ones come from make_beta.py). Run ON A MAC
# with Xcode and Flutter, from the FLOW folder:
#   python3 beta/make_beta_mac.py --participant P21
#
# Each zip (FLOW-beta-<code>-mac-<arch>.zip) holds one FLOW.app:
#   FLOW.app/Contents/MacOS/FLOW              launcher (beta/mac/launcher.sh)
#   FLOW.app/Contents/Resources/flow.app      the desktop app (flutter build macos)
#   FLOW.app/Contents/Resources/runtime/python   portable Python 3.11 + packages
#   FLOW.app/Contents/Resources/runtime/backend  backend + agent, compiled (.pyc), .env
# Data goes to ~/Library/Application Support/FLOW, logs to ~/Library/Logs/FLOW.
#
# The zip only runs on the same kind of Mac it was built on: Apple silicon (M1-M4,
# arm64) or Intel (x86_64). The file name says which.

import argparse
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_beta as win    # shared: study settings, .env, backend copy rules, downloads

ROOT = win.ROOT
BETA = win.BETA
BUILD = ROOT / "beta_build" / "mac"
APP = BUILD / "FLOW.app"
RES = APP / "Contents" / "Resources"
RT = RES / "runtime"
CACHE = win.CACHE
ARCH = platform.machine()                       # arm64 or x86_64
PBS = "20241016"
PY_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/"
          f"{PBS}/cpython-3.11.10+{PBS}-{'aarch64' if ARCH == 'arm64' else 'x86_64'}-apple-darwin-install_only.tar.gz")
ENTITLEMENTS = ROOT / "frontend" / "macos" / "Runner" / "Release.entitlements"


def build_python(dest: Path) -> None:
    win.step(f"Portable Python 3.11 for macOS ({ARCH})")
    tgz = win.download(PY_URL, CACHE / Path(PY_URL).name)
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tgz) as t:
        t.extractall(dest.parent)               # makes runtime/python
    py = dest / "bin" / "python3"
    reqs = [line for line in (ROOT / "Backend" / "requirements.txt").read_text().splitlines()
            if line.split("==")[0].split(";")[0].strip().lower() not in win.TEST_ONLY_PACKAGES]
    req_file = BUILD / "requirements-beta.txt"
    req_file.write_text("\n".join(reqs) + "\n")
    win.run([py, "-m", "pip", "install", "--no-warn-script-location", "-q", "-r", req_file])
    shutil.copy2(BETA / "sitecustomize.py", next((dest / "lib").glob("python3.*")) / "site-packages" / "sitecustomize.py")
    win.run([py, "-c", "import fastapi, uvicorn, sqlalchemy, mediapipe, cv2, pynput, Quartz, websockets; "
                       "print('   packages OK')"])


def build_app(dest: Path) -> None:
    win.step("Mac app (flutter build macos)")
    # The App Store sandbox would stop the app reading the agent's pairing code
    # (outside its container). The beta is not an App Store app: build it without.
    original = ENTITLEMENTS.read_bytes()
    plist = plistlib.loads(original)
    plist["com.apple.security.app-sandbox"] = False
    try:
        ENTITLEMENTS.write_bytes(plistlib.dumps(plist))
        win.run(["flutter", "build", "macos", "--release", f"--dart-define=FLOW_API_URL={win.API}"],
                cwd=ROOT / "frontend")
    finally:
        ENTITLEMENTS.write_bytes(original)       # leave the repo as it was
    built = ROOT / "frontend" / "build" / "macos" / "Build" / "Products" / "Release" / "flow.app"
    shutil.rmtree(dest, ignore_errors=True)
    # symlinks=True keeps the app's frameworks intact (copying them as files breaks the signature)
    shutil.copytree(built, dest, symlinks=True)


def build_launcher() -> None:
    win.step("FLOW.app launcher")
    macos = APP / "Contents" / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    shutil.copy2(BETA / "mac" / "Info.plist", APP / "Contents" / "Info.plist")
    launcher = macos / "FLOW"
    shutil.copy2(BETA / "mac" / "launcher.sh", launcher)
    launcher.chmod(0o755)
    icon = RES / "flow.app" / "Contents" / "Resources" / "AppIcon.icns"
    if icon.exists():
        shutil.copy2(icon, RES / "AppIcon.icns")
    shutil.copy2(BETA / "mac" / "README_MAC.txt", BUILD / "README.txt")


def sign() -> None:
    # Ad-hoc signature: no Apple developer account needed. Apple silicon refuses to
    # run code with no signature at all; testers still right-click > Open once.
    win.step("Ad-hoc signing")
    win.run(["codesign", "--force", "--deep", "--sign", "-", APP])


def make_zip(code: str, study: dict) -> Path:
    win.DIST.mkdir(exist_ok=True)
    target = win.DIST / f"FLOW-beta-{code}-mac-{ARCH}.zip"
    print(f"   writing {target.name}")
    env = RT / "backend" / ".env"
    env.write_text(win.env_for(code, study))
    sign()                                       # the .env is inside the bundle, so sign after it
    target.unlink(missing_ok=True)
    stage = BUILD / "zip"
    shutil.rmtree(stage, ignore_errors=True)
    (stage / "FLOW").mkdir(parents=True)
    # ditto keeps symlinks, permissions and the signature (zipfile would not)
    win.run(["ditto", APP, stage / "FLOW" / "FLOW.app"])
    shutil.copy2(BUILD / "README.txt", stage / "FLOW" / "README.txt")
    win.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", stage / "FLOW", target])
    env.unlink()
    return target


def main() -> None:
    if platform.system() != "Darwin":
        sys.exit("Run this on a Mac (it needs Xcode and flutter build macos).")
    p = argparse.ArgumentParser(description="Build the FLOW Mac beta zips")
    p.add_argument("--participant", nargs="+", required=True)
    p.add_argument("--study-url")
    p.add_argument("--study-token")
    p.add_argument("--gemini-key")
    p.add_argument("--rebuild", choices=["app", "python", "all"])
    args = p.parse_args()

    study = win.study_settings(args)
    BUILD.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.rebuild in ("python", "all") or not (RT / "python" / "bin" / "python3").exists():
        build_python(RT / "python")
    if args.rebuild in ("app", "all") or not (RES / "flow.app").exists():
        build_app(RES / "flow.app")
    win.step("Backend and agent (compiled, no source)")
    backend = RT / "backend"
    shutil.rmtree(backend, ignore_errors=True)
    shutil.copytree(ROOT / "Backend", backend, ignore=win.BACKEND_SKIP)
    model = backend / "ml_models" / "face_landmarker.task"
    if not model.exists():
        shutil.copy2(win.download(win.FACE_MODEL_URL, CACHE / model.name), model)
    win.run([RT / "python" / "bin" / "python3", "-m", "compileall", "-b", "-q", "-f", backend])
    removed = 0
    for src in backend.rglob("*.py"):
        if src.with_suffix(".pyc").exists():
            src.unlink(); removed += 1
    for cache in list(backend.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    print(f"   compiled and removed {removed} source files")
    build_launcher()

    win.step("Zips")
    for code in args.participant:
        make_zip(code, study)
    print(f"\nDone. Send each tester their own zip from {win.DIST}.")


if __name__ == "__main__":
    main()
