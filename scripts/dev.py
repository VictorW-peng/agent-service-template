"""Install locked dependencies and optionally start the selected development server."""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=["backend", "frontend"])
    parser.add_argument("--start", action="store_true", help="Start the server after installing dependencies")
    parser.add_argument("--show-model-requests", action="store_true", help="Print sensitive model requests locally")
    args = parser.parse_args()
    if args.show_model_requests and (args.component != "backend" or not args.start):
        parser.error("--show-model-requests requires backend --start")
    directory = ROOT / args.component
    if args.component == "backend":
        subprocess.run(["uv", "sync", "--locked"], cwd=directory, check=True)
        if args.start:
            target = ["--factory", "app.bootstrap:create_debug_app"] if args.show_model_requests else ["app.main:app"]
            subprocess.run(["uv", "run", "--no-sync", "uvicorn", *target, "--port", "8000"],
                           cwd=directory, check=True)
    else:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if npm is None:
            raise ValueError("npm is required to install frontend dependencies")
        subprocess.run([npm, "ci"], cwd=directory, check=True)
        if args.start:
            subprocess.run([npm, "run", "dev"], cwd=directory, check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
