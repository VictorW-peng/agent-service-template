"""A page nonce selects a live connection. It never replaces access checks."""
import re
from hashlib import sha256
from urllib.parse import urlsplit


def preview_page(request):
    if not getattr(request.app.state, "local_preview", False):
        return None
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        return None
    headers = request.headers
    if any(k in headers for k in ("forwarded", "x-forwarded-for", "x-forwarded-host")):
        return None
    if headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return None
    keys = headers.getlist("x-local-preview")
    if len(keys) != 1 or not re.fullmatch("[a-f0-9]{64}", keys[0]):
        return None
    host = headers.get("host", "")
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host):
        return None
    source = headers.get("origin")
    if not source and request.method == "GET":
        try:
            ref = urlsplit(headers.get("referer", ""))
        except ValueError:
            return None
        source = f"{ref.scheme}://{ref.netloc}"
    if source != f"{request.url.scheme}://{host}":
        return None
    return sha256(keys[0].encode()).digest()
