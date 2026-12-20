"""Run only in the packaging container's isolated base interpreter, never in the service."""
import runpy
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit


def origin(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("invalid package origin")
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else default_port


def restrict_sources(index):
    # pip's CLI has no origin allowlist. Keep these hooks local to this short-lived
    # process and fail without installing if its pip lacks either entry point.
    from pip._internal.network.session import PipSession
    from pip._internal.operations.prepare import RequirementPreparer

    approved = origin(index) if index else None
    prepare = RequirementPreparer.prepare_linked_requirement
    send = PipSession.send

    def prepare_wheel(self, req, *args, **kwargs):
        # Direct references bypass index selection, including local files and VCS.
        if req.is_direct or not req.link.is_wheel:
            raise ValueError("expected an indexed wheel")
        if approved:
            if origin(req.link.url) != approved:
                raise ValueError("unapproved wheel origin")
        else:
            url = urlsplit(req.link.url)
            if url.scheme != "file" or url.netloc or Path(unquote(url.path)).resolve().parent != Path("/wheels"):
                raise ValueError("expected a local wheel")
        return prepare(self, req, *args, **kwargs)

    def send_request(self, request, **kwargs):
        # Check each prepared request, including metadata and redirect hops.
        if not approved or origin(request.url) != approved:
            raise ValueError("unapproved package request")
        return send(self, request, **kwargs)

    RequirementPreparer.prepare_linked_requirement = prepare_wheel
    PipSession.send = send_request


if __name__ == "__main__":
    index = sys.argv.pop(1)
    restrict_sources(index)
    sys.argv.extend(["--index-url", index] if index else ["--no-index", "--find-links", "/wheels"])
    runpy.run_module("pip", run_name="__main__", alter_sys=True)
