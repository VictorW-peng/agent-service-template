import re
from contextlib import contextmanager


class DatabaseStartupError(RuntimeError):
    """A database startup message safe to report to the operator."""


@contextmanager
def database_stage(name):
    try:
        yield
    except DatabaseStartupError:
        raise
    except Exception as error:
        # Driver messages can contain usernames, URLs and passwords, including in chained errors.
        sqlstate = getattr(getattr(error, "orig", error), "sqlstate", None)
        detail = type(error).__name__
        if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
            detail += f", SQLSTATE {sqlstate}"
        raise DatabaseStartupError(f"PostgreSQL {name} failed ({detail})") from None
