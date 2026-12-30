"""Run the explicit deployment migration without starting the web service."""
import os
import sys

from .startup import main


if __name__ == "__main__":
    sys.exit(main(["db-migrate", os.environ.get("APP_ENV", "local"), *sys.argv[1:]]))
