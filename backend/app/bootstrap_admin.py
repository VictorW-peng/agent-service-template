"""Check or provision the reserved administrator without starting the web service."""
import os
import sys

from .startup import main


if __name__ == "__main__":
    sys.exit(main(["admin-init", os.environ.get("APP_ENV", "local"), *sys.argv[1:]]))
