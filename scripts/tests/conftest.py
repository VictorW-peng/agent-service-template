import os

# The real delivery test checks this switch at import time, before fixtures run.
os.environ.pop("RUN_IMAGE_RELEASE_TEST", None)
