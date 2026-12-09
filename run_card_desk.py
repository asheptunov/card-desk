"""Launch this checkout, check its preview runtime, or build a local test copy."""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check startup, JPEG thumbnails and timeline interactions")
    mode.add_argument("--build", action="store_true", help="build and smoke-test a standalone app in dist/")
    parser.add_argument("--webgl",action="store_true",help="launch, check or bundle the switchable WebGL trial")
    args = parser.parse_args()
    if importlib.util.find_spec("PIL") is None:
        parser.exit(1, f'Install Pillow for this Python first: "{sys.executable}" -m pip install Pillow\n')
    if args.webgl and importlib.util.find_spec("webview") is None:
        parser.exit(1,f'Install the trial dependency first: "{sys.executable}" -m pip install pywebview==6.2.1\n')
    env = os.environ.copy()
    if sys.platform == "win32":
        # Some embedded Python distributions have the Tk DLLs but omit the Tcl scripts.
        data = Path.home() / "AppData/Local/Programs/Card Desk/_internal"
        probe = subprocess.run([sys.executable, "-c", "import tkinter as tk; tk.Tk().destroy()"],
                               env=env, capture_output=True)
        if probe.returncode:
            for name, folder in (("TCL_LIBRARY", "_tcl_data"), ("TK_LIBRARY", "_tk_data")):
                if (data / folder).is_dir():
                    env.setdefault(name, str(data / folder))

    def run(*command):
        subprocess.run(command, cwd=ROOT, env=env, check=True)

    app = ROOT / "card_desk.py"
    run(sys.executable, app, "--smoke-test")
    if args.check:
        run(sys.executable, "-m", "prototypes.timeline_app", "--smoke-test")
        if args.webgl:
            run(sys.executable,"-m","prototypes.web_desktop","--smoke-test")
        print("Startup, thumbnail and timeline checks passed.")
    elif args.build:
        if importlib.util.find_spec("PyInstaller") is None:
            parser.exit(1, f'Install the build tools first: "{sys.executable}" -m pip install PyInstaller==6.22.3 certifi\n')
        dist = ROOT / "dist"
        dist.mkdir(exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="prototype-", dir=dist))
        with tempfile.TemporaryDirectory() as work:
            marker = Path(work) / "prototype-build"
            marker.touch()
            options = ["--manifest", ROOT / "packaging/windows.manifest"] if sys.platform == "win32" else []
            if args.webgl:
                app = ROOT / "prototypes/web_desktop.py"
                options.extend(["--paths",str(ROOT)])
                for page in ("gpu_preview.html","web_desktop.html"):
                    options.extend(["--add-data",f"{ROOT/'prototypes'/page}:prototypes"])
            run(sys.executable, "-m", "PyInstaller", "--windowed", "--name", "Card Desk", "--collect-data", "certifi",
                "--distpath", output, "--workpath", work, "--specpath", work,
                "--add-data", f"{marker}:.", *options, app)
        binary = output / "Card Desk" / ("Card Desk.exe" if sys.platform == "win32" else "Card Desk")
        if sys.platform == "darwin":
            binary = output / "Card Desk.app/Contents/MacOS/Card Desk"
        run(binary, "--smoke-test")
        print(f"Test build passed: {binary}")
    else:
        run(sys.executable, app, *(["--webgl"] if args.webgl else []))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
