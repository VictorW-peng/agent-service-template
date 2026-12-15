ERROR_CODE_LIMIT = 64


class Missing(LookupError):
    pass


class ContextChanged(Exception):
    pass


class DatabaseUnavailable(Exception):
    pass


class AdmissionUnconfirmed(DatabaseUnavailable):
    def __init__(self, ids):
        self.ids = ids
        super().__init__("Admission commit not confirmed")


class Busy(Exception):
    def __init__(self, active_run_id):
        self.active_run_id = active_run_id
        super().__init__(active_run_id)


class BusinessFailure(Exception):
    """Override these constants on a subclass. Exception details stay private."""

    code = "business_error"
    public_message = "业务处理失败。"


class AgentStopped(Exception):
    pass


class IncompleteModelReply(RuntimeError):
    pass


def valid_public_text(value):
    return (isinstance(value, str) and bool(value.strip()) and "\x00" not in value
            and all(not 0xD800 <= ord(char) <= 0xDFFF for char in value))
