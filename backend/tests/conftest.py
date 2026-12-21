"""Keep pytest offline before settings and unittest skip conditions are imported."""
import os

from app.framework.config.environment import CONFIG_KEYS

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
# Clear only template settings. Business tests may need their own environment.
for key in (*CONFIG_KEYS, "APP_ENV", "STORE_TEST_POSTGRESQL_URL"):
    os.environ.pop(key, None)
