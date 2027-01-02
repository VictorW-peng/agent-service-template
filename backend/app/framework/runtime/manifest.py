"""Non-secret scope references for a single successful SDK snapshot."""
import logging
from dataclasses import asdict

from .contracts import Source, canonical_json
from .errors import valid_public_text

log = logging.getLogger(__name__)


def encode(sources: tuple[Source, ...]) -> dict:
    return {"version": 1, "sources": sorted((asdict(item) for item in set(sources)), key=canonical_json)}


def _valid(source, ancestors):
    if (not valid_public_text(source.origin_run_id) or source.origin_run_id not in ancestors
            or type(source.public) is not bool
            or (source.scope_ref is not None if source.public else not valid_public_text(source.scope_ref))
            or not all(map(valid_public_text, source.source))):
        return False
    match source.kind, source.initiator, source.source:
        case "object", None, (_,):
            return True
        case "data", "business", (_,):
            return True
        case "tool", ("business" | "model"), ("local" | "direct", _, _):
            return True
        case "tool", "model", ("skill", _, _):
            return True
        case "tool", ("business" | "model"), ("static", _, "-", _):
            return True
        case "tool", ("business" | "model"), ("nacos", _, version, _):
            return version != "-"
    return False


def decode(manifest, branch) -> tuple[Source, ...] | None:
    """A malformed entry disqualifies the entire mixed state, including summaries."""
    try:
        if (not isinstance(manifest, dict) or manifest.keys() != {"version", "sources"}
                or type(manifest["version"]) is not int or manifest["version"] != 1
                or not isinstance(manifest["sources"], list)):
            raise ValueError
        ancestors = branch if isinstance(branch, set) else set(branch)
        sources = []
        for item in manifest["sources"]:
            if not isinstance(item, dict) or not isinstance(item["source"], list):
                raise ValueError
            source = Source(**{**item, "source": tuple(item["source"])})
            if not _valid(source, ancestors):
                raise ValueError
            sources.append(source)
        return tuple(sources)
    except (ValueError, TypeError, KeyError):
        log.warning("history result=invalid_manifest")
        return None
