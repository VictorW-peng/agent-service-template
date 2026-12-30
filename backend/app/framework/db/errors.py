import re
import ssl
from contextlib import contextmanager


class DatabaseStartupError(RuntimeError):
    """Keep private driver details out of public command reports."""

    def __init__(self, message, *, code="history", diagnostic=None):
        super().__init__(message)
        self.code = code
        self.diagnostic = diagnostic


class DatabaseCertificateError(DatabaseStartupError):
    """A failed server certificate check, distinct from other target mismatches."""


@contextmanager
def database_stage(name, *, code="history"):
    # Stage labels use code-owned identifiers and approved revision IDs only.
    label = name if re.fullmatch(r"[A-Za-z0-9_. -]{1,160}", name) else "database"
    try:
        yield
    except DatabaseStartupError as error:
        if error.diagnostic is None:
            error.diagnostic = label
        raise
    except Exception as error:
        # Driver messages can contain usernames, URLs and passwords, including in chained errors.
        original = getattr(error, "orig", error)
        if isinstance(original, ssl.SSLCertVerificationError):
            raise DatabaseCertificateError(f"PostgreSQL {label} failed (SSLCertVerificationError)",
                                           code="target", diagnostic=label) from None
        sqlstate = getattr(original, "sqlstate", None)
        detail = type(error).__name__
        if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
            detail += f", SQLSTATE {sqlstate}"
        if isinstance(error, (ConnectionError, TimeoutError)) or isinstance(sqlstate, str) and sqlstate.startswith("08"):
            code = "target"
        if sqlstate in ("42501", "28000", "28P01") or isinstance(error, PermissionError):
            code = "permission"
        raise DatabaseStartupError(f"PostgreSQL {label} failed ({detail})", code=code, diagnostic=label) from None
