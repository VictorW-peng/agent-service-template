"""Keep pytest offline before settings and unittest skip conditions are imported."""
import os

from app.framework.config.environment import CONFIG_KEYS

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
# CONFIG_KEYS includes the optional application groups. Keep unrelated business settings.
for key in (*CONFIG_KEYS, "APP_ENV", "APP_ENV_FILE", "STORE_TEST_POSTGRESQL_URL"):
    os.environ.pop(key, None)

os.environ["DATABASE_TYPE"] = "sqlite"
