"""Prompt bundle manifest validation, immutable snapshots, and budget estimation."""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

import yaml

from .template import read_prompt_file, validate_prompt_path

PROMPT_BUNDLE_SCHEMA_VERSION = 1

CONTRIBUTOR_PRIORITIES: Mapping[str, int] = MappingProxyType({
    "ProtectedExecutionContractContributor": 5,
    "AgentPromptContributor": 10,
    "BusinessPromptContributor": 30,
    "TaskContextContributor": 90,
})

PRIORITY_SOURCE_KEYS: Mapping[int, str] = MappingProxyType({
    5: "contract",
    10: "agent",
    30: "business",
    90: "task_context",
})

AGENT_PROMPT_STEMS = ("PROFILE", "SOUL", "AGENTS")
BUSINESS_PROMPT_STEMS = ("BUSINESS", "WORKFLOW", "OUTPUT")
TRUSTED_TASK_CONTEXT_VARIABLES = frozenset({"current_date", "timezone"})

DIGEST_PREFIX = "sha256:"


class PromptBundleError(ValueError):
    """A manifest or one of its resources cannot become a valid prompt snapshot."""


class PromptBudgetExceeded(PromptBundleError):
    """A rendered candidate exceeds the manifest token limit."""


@dataclass(frozen=True, kw_only=True)
class PromptResource:
    """One manifest entry plus the content read and verified for its snapshot."""

    resource_key: str
    priority: int
    contributor: str
    file: str
    version: str
    digest: str
    required: bool
    enabled: bool
    text: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True, kw_only=True)
class PromptBundleSnapshot:
    """An immutable, fully verified prompt bundle for one application environment."""

    bundle_key: str
    bundle_version: str
    app_id: str
    environment: str
    release_seq: int
    resources: tuple[PromptResource, ...]
    budget_warn_tokens: int | None = None
    budget_limit_tokens: int | None = None

    def resources_for(self, contributor: str) -> tuple[PromptResource, ...]:
        return tuple(r for r in self.resources if r.contributor == contributor)

    def fingerprint(self) -> str:
        """Stable identity of the exact resource set and content digests."""
        payload = "\n".join(
            f"{r.resource_key}:{r.version}:{r.digest}" for r in self.resources
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def layer_version(self, priority: int) -> str:
        """Version label for one layer when included in prompt observations."""
        versions = tuple(dict.fromkeys(r.version for r in self.resources if r.priority == priority))
        return "+".join(versions)


@dataclass(frozen=True, kw_only=True)
class PromptBuildContext:
    """Per-run values allowed to affect the rendered base prompt."""

    run_id: str
    variables: Mapping[str, str] = field(default_factory=dict)
    task_context_enabled: bool = True

    def __post_init__(self):
        if not isinstance(self.variables, Mapping):
            raise TypeError("PromptBuildContext.variables must be a mapping")
        values = dict(self.variables)
        for key, value in values.items():
            if type(key) is not str or type(value) is not str:
                raise TypeError("PromptBuildContext.variables must map strings to strings")
        object.__setattr__(self, "variables", MappingProxyType(values))


@dataclass(frozen=True, kw_only=True)
class PromptSegment:
    """One rendered layer (05/10/30/90) of the base system prompt."""

    priority: int
    contributor: str
    text: str
    resource_keys: tuple[str, ...]
    token_count: int = 0


@dataclass(frozen=True, kw_only=True)
class PromptBuildResult:
    """The assembled base prompt and its per-segment provenance."""

    text: str
    segments: tuple[PromptSegment, ...]
    token_count: int
    warn_exceeded: bool = False


@lru_cache(maxsize=1)
def _token_encoding():
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base")
    except Exception:  # pragma: no cover - the locked environment provides tiktoken
        return None


def estimate_tokens(text: str) -> int:
    """Estimate prompt tokens with the shared o200k_base encoding."""
    if not text:
        return 0
    encoding = _token_encoding()
    if encoding is None:
        return max(1, math.ceil(len(text) / 4))
    return len(encoding.encode(text, disallowed_special=()))


def content_digest(text: str) -> str:
    return DIGEST_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise PromptBundleError(f"Duplicate manifest key: {key!r}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def parse_manifest(text: str):
    """Parse one manifest text, rejecting duplicate YAML keys."""
    try:
        parsed = yaml.load(text, Loader=_UniqueKeyLoader)
    except PromptBundleError:
        raise
    except yaml.YAMLError as exc:
        raise PromptBundleError("Prompt manifest is not valid YAML") from exc
    if not isinstance(parsed, Mapping):
        raise PromptBundleError("Prompt manifest must be a mapping")
    return parsed


def read_manifest(path: Path) -> Mapping:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise PromptBundleError(f"Prompt manifest is unavailable: {path}") from exc
    if "\x00" in text:
        raise PromptBundleError("Prompt manifest contains NUL bytes")
    return parse_manifest(text)


def _require_text(value, field_name: str) -> str:
    if type(value) is not str or not value.strip() or value != value.strip():
        raise PromptBundleError(f"Prompt manifest field {field_name} must be non-empty text")
    return value


def _require_bool(value, field_name: str) -> bool:
    if type(value) is not bool:
        raise PromptBundleError(f"Prompt manifest field {field_name} must be boolean")
    return value


def _require_int(value, field_name: str) -> int:
    if type(value) is not int or value < 0:
        raise PromptBundleError(f"Prompt manifest field {field_name} must be a non-negative integer")
    return value


def _resource_root(contributor: str, *, business_root: Path, framework_root: Path) -> Path:
    if contributor == "BusinessPromptContributor":
        return business_root
    return framework_root


def _resource_fields(entry) -> dict:
    if not isinstance(entry, Mapping):
        raise PromptBundleError("Prompt manifest resource must be a mapping")
    allowed = {"key", "resource_key", "priority", "contributor", "file", "version",
               "digest", "required", "enabled"}
    unknown = set(entry) - allowed
    if unknown:
        raise PromptBundleError(f"Unknown prompt resource field: {sorted(unknown)[0]}")
    if ("key" in entry) == ("resource_key" in entry):
        raise PromptBundleError("Prompt resource requires exactly one of key or resource_key")
    result = dict(entry)
    result["resource_key"] = result.pop("key", None) or result.pop("resource_key", None)
    return result


def _validate_resources(resources) -> tuple[PromptResource, ...]:
    if not isinstance(resources, (list, tuple)) or not resources:
        raise PromptBundleError("Prompt manifest resources must be a non-empty list")
    validated: list[PromptResource] = []
    seen_keys: set[str] = set()
    for entry in resources:
        fields = _resource_fields(entry)
        missing = {"resource_key", "priority", "contributor", "file", "version",
                   "digest", "required", "enabled"} - fields.keys()
        if missing:
            raise PromptBundleError(f"Prompt resource is missing field: {sorted(missing)[0]}")
        key = fields["resource_key"]
        if type(key) is not str or not key.strip() or key in seen_keys:
            raise PromptBundleError(f"Invalid or duplicate prompt resource key: {key!r}")
        seen_keys.add(key)
        contributor = fields["contributor"]
        if contributor not in CONTRIBUTOR_PRIORITIES:
            raise PromptBundleError(f"Unknown prompt contributor: {contributor!r}")
        priority = _require_int(fields["priority"], f"resources[{key}].priority")
        if priority != CONTRIBUTOR_PRIORITIES[contributor]:
            raise PromptBundleError(f"Prompt resource {key} has the wrong priority for {contributor}")
        file = validate_prompt_path(fields["file"])
        version = _require_text(fields["version"], f"resources[{key}].version")
        digest = fields["digest"]
        if (type(digest) is not str or not digest.startswith(DIGEST_PREFIX)
                or len(digest) != len(DIGEST_PREFIX) + 64
                or any(c not in "0123456789abcdef" for c in digest[len(DIGEST_PREFIX):])):
            raise PromptBundleError(f"Prompt resource {key} has an invalid digest")
        required = _require_bool(fields["required"], f"resources[{key}].required")
        enabled = _require_bool(fields["enabled"], f"resources[{key}].enabled")
        if required and not enabled:
            raise PromptBundleError(f"Required prompt resource cannot be disabled: {key}")
        validated.append(PromptResource(
            resource_key=key, priority=priority, contributor=contributor, file=file,
            version=version, digest=digest, required=required, enabled=enabled,
        ))
    return tuple(validated)


def _validate_group(entries: tuple[PromptResource, ...], *, contributor: str, stems: tuple[str, ...]):
    if len(entries) != len(stems):
        raise PromptBundleError(
            f"{contributor} requires exactly {len(stems)} listed prompt resources"
        )
    for resource, stem in zip(entries, stems, strict=True):
        if Path(resource.file).stem != stem:
            raise PromptBundleError(
                f"{contributor} expects {stem}.md in order; got {resource.file}"
            )
        if not (resource.required and resource.enabled):
            raise PromptBundleError(f"{contributor} resources are required and enabled: {resource.resource_key}")


def _validate_groups(resources: tuple[PromptResource, ...]) -> None:
    contract = tuple(r for r in resources if r.contributor == "ProtectedExecutionContractContributor")
    if len(contract) != 1 or not (contract[0].required and contract[0].enabled):
        raise PromptBundleError(
            "The protected execution contract requires exactly one required and enabled resource"
        )
    agent = tuple(r for r in resources if r.contributor == "AgentPromptContributor")
    _validate_group(agent, contributor="AgentPromptContributor", stems=AGENT_PROMPT_STEMS)
    business = tuple(r for r in resources if r.contributor == "BusinessPromptContributor")
    _validate_group(business, contributor="BusinessPromptContributor", stems=BUSINESS_PROMPT_STEMS)
    task_context = tuple(r for r in resources if r.contributor == "TaskContextContributor")
    if len(task_context) > 1:
        raise PromptBundleError("TaskContextContributor accepts at most one resource")


def validate_prompt_bundle(
    manifest: Mapping[str, object] | str | Path,
    *,
    business_root: Path,
    framework_root: Path,
    context: PromptBuildContext | None = None,
) -> PromptBundleSnapshot:
    """Read, verify, and render one candidate bundle before it can be published."""
    from .manager import PromptManager

    if isinstance(manifest, (str, Path)):
        manifest = read_manifest(Path(manifest))
    if not isinstance(manifest, Mapping):
        raise PromptBundleError("Prompt manifest must be a mapping")
    allowed = {"version", "bundle", "bundle_version", "app_id", "environment",
               "release_seq", "budget", "resources"}
    unknown = set(manifest) - allowed
    if unknown:
        raise PromptBundleError(f"Unknown prompt manifest field: {sorted(unknown)[0]}")
    missing = allowed - set(manifest) - {"budget"}
    if missing:
        raise PromptBundleError(f"Prompt manifest is missing field: {sorted(missing)[0]}")
    if manifest["version"] != PROMPT_BUNDLE_SCHEMA_VERSION:
        raise PromptBundleError("Unsupported prompt manifest version")
    bundle_key = _require_text(manifest["bundle"], "bundle")
    bundle_version = _require_text(manifest["bundle_version"], "bundle_version")
    app_id = _require_text(manifest["app_id"], "app_id")
    environment = _require_text(manifest["environment"], "environment")
    release_seq = _require_int(manifest["release_seq"], "release_seq")

    budget = manifest.get("budget") or {}
    if not isinstance(budget, Mapping) or set(budget) - {"warn_tokens", "limit_tokens"}:
        raise PromptBundleError("Prompt manifest budget must only declare warn_tokens and limit_tokens")
    warn = budget.get("warn_tokens")
    limit = budget.get("limit_tokens")
    if warn is not None:
        warn = _require_int(warn, "budget.warn_tokens")
        if warn == 0:
            raise PromptBundleError("budget.warn_tokens must be positive")
    if limit is not None:
        limit = _require_int(limit, "budget.limit_tokens")
        if limit == 0:
            raise PromptBundleError("budget.limit_tokens must be positive")
    if warn is not None and limit is not None and warn > limit:
        raise PromptBundleError("budget.warn_tokens must not exceed budget.limit_tokens")

    resources = _validate_resources(manifest["resources"])
    _validate_groups(resources)

    loaded: list[PromptResource] = []
    for resource in resources:
        root = _resource_root(resource.contributor, business_root=business_root, framework_root=framework_root)
        try:
            text = read_prompt_file(root, resource.file)
        except ValueError as exc:
            raise PromptBundleError(f"{resource.resource_key}: {exc}") from exc
        text = text.strip()
        if not text:
            if resource.required:
                raise PromptBundleError(f"Required prompt resource is empty: {resource.resource_key}")
        if content_digest(text) != resource.digest:
            raise PromptBundleError(f"Prompt resource digest mismatch: {resource.resource_key}")
        loaded.append(PromptResource(
            resource_key=resource.resource_key, priority=resource.priority,
            contributor=resource.contributor, file=resource.file, version=resource.version,
            digest=resource.digest, required=resource.required, enabled=resource.enabled, text=text,
        ))

    snapshot = PromptBundleSnapshot(
        bundle_key=bundle_key, bundle_version=bundle_version, app_id=app_id,
        environment=environment, release_seq=release_seq, resources=tuple(loaded),
        budget_warn_tokens=warn, budget_limit_tokens=limit,
    )
    from .manager import validate_static_placeholders

    validate_static_placeholders(snapshot)
    if context is None:
        from .task_context import trusted_task_context_variables

        context = PromptBuildContext(
            run_id="prompt-bundle-validation", variables=trusted_task_context_variables()
        )
    PromptManager().build(snapshot, context)
    return snapshot


def replace_snapshot_resource(snapshot: PromptBundleSnapshot, resource_key: str, text: str) -> PromptBundleSnapshot:
    """Return a derived snapshot with one resource text replaced (tests and candidates)."""
    resources = tuple(
        PromptResource(
            resource_key=r.resource_key, priority=r.priority, contributor=r.contributor,
            file=r.file, version=r.version, digest=content_digest(text.strip()),
            required=r.required, enabled=r.enabled, text=text.strip(),
        ) if r.resource_key == resource_key else r
        for r in snapshot.resources
    )
    return PromptBundleSnapshot(
        bundle_key=snapshot.bundle_key, bundle_version=snapshot.bundle_version,
        app_id=snapshot.app_id, environment=snapshot.environment,
        release_seq=snapshot.release_seq, resources=resources,
        budget_warn_tokens=snapshot.budget_warn_tokens,
        budget_limit_tokens=snapshot.budget_limit_tokens,
    )
