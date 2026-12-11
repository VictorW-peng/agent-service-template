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
        raise DatabaseStartupError(f"PostgreSQL {name} failed ({type(error).__name__})") from None
