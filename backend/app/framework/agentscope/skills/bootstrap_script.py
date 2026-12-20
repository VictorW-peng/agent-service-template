"""Fixed isolated interpreter entry point. Never import this module in the backend."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    _, root, script = sys.argv
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    # The parent releases stdin only after assigning this interpreter to the process tree.
    if not sys.stdin.buffer.peek(1):
        sys.exit(1)
    # Insert literal paths only. Do not process .pth files in the package.
    index = next((i for i, path in enumerate(sys.path) if Path(path).name == "site-packages"), len(sys.path))
    sys.path[index:index] = list(dict.fromkeys([str(Path(script).parent), str(Path(root, "scripts")),
                                              str(Path(root, "vendor"))]))
    sys.argv = [script]
    runpy.run_path(script, run_name="__main__")
