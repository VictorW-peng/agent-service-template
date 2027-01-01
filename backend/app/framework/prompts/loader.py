"""Load and validate framework prompt assets and business prompt declarations."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from ..config import paths
from .bundle import (
    PromptBundleError,
    PromptBundleSnapshot,
    PromptBuildContext,
    PromptBuildResult,
    PromptResource,
    content_digest,
    parse_manifest,
    validate_prompt_bundle,
)
from .declarations import BusinessPrompts
from .manager import PromptManager, validate_static_placeholders
from .task_context import trusted_task_context_variables
from .template import read_prompt_file, render_template, template_placeholders

PROMPTS_ROOT = Path(__file__).resolve().parent

FRAMEWORK_TEMPLATE_SCHEMA: Mapping[str, frozenset[str]] = MappingProxyType({
    "system/requirements.md": frozenset({"requirements"}),
    "system/environment.md": frozenset(),
    "system/knowledge_base.md": frozenset(),
    "system/knowledge_structured.md": frozenset(),
    "system/knowledge_strict.md": frozenset(),
    "system/knowledge_strict_fields.md": frozenset({"fields"}),
    "system/capabilities_section.md": frozenset({"content"}),
    "system/capabilities_discovery.md": frozenset(),
    "system/capabilities_skill_item.md": frozenset({"name", "description"}),
    "system/capabilities_tools_only.md": frozenset(),
    "system/capabilities_no_tools.md": frozenset(),
    "runtime/compression_addon.md": frozenset(),
    "runtime/business_data.md": frozenset({"data"}),
    "runtime/knowledge_fragments.md": frozenset({"payload"}),
    "runtime/history_references.md": frozenset({"payload"}),
    "runtime/history_evidence.md": frozenset({"payload"}),
    "runtime/history_citations.md": frozenset({"answer", "sources"}),
    "runtime/follow_up_structured.md": frozenset({"payload"}),
})

# The deprecated single-prompt declaration (AgentData.system_prompt without
# BusinessPrompts) still renders the same four layers: these are the explicit
# framework resources that make up the 05/10/90 layers for that compatibility path.
_LEGACY_FRAMEWORK_RESOURCES = (
    ("platform.contract", "ProtectedExecutionContractContributor", "platform/EXECUTION_CONTRACT.md"),
    ("agent.profile", "AgentPromptContributor", "agent/PROFILE.md"),
    ("agent.soul", "AgentPromptContributor", "agent/SOUL.md"),
    ("agent.agents", "AgentPromptContributor", "agent/AGENTS.md"),
    ("task_context", "TaskContextContributor", "runtime/TASK_CONTEXT.md"),
)


@dataclass(frozen=True)
class FrameworkTemplates:
    templates: Mapping[str, str]

    def __getitem__(self, key: str) -> str:
        return self.templates[key]


def load_framework_templates(root: Path | None = None) -> FrameworkTemplates:
    """Read and validate all required framework prompt templates from disk."""
    base = PROMPTS_ROOT if root is None else root
    loaded: dict[str, str] = {}
    for relative, expected_keys in FRAMEWORK_TEMPLATE_SCHEMA.items():
        text = read_prompt_file(base, relative).strip()
        if not text:
            raise ValueError(f"Framework prompt template must not be empty: {relative}")
        actual_keys = template_placeholders(text)
        if actual_keys != expected_keys:
            raise ValueError(
                f"Framework prompt template {relative} placeholders mismatch: "
                f"expected {sorted(expected_keys)}, got {sorted(actual_keys)}"
            )
        loaded[relative] = text
    if not loaded["runtime/follow_up_structured.md"].endswith("{{payload}}"):
        raise ValueError("Framework template runtime/follow_up_structured.md must end with {{payload}}")
    return FrameworkTemplates(MappingProxyType(loaded))


@lru_cache(maxsize=4)
def _cached_framework_templates(root: Path) -> FrameworkTemplates:
    return load_framework_templates(root)


def framework_templates() -> FrameworkTemplates:
    return _cached_framework_templates(PROMPTS_ROOT)


class PromptBundleSource:
    """Explicit manifest source that only ever moves to a fully valid candidate."""

    def __init__(self, manifest_path: Path, *, business_root: Path, framework_root: Path):
        self.manifest_path = manifest_path
        self.business_root = business_root
        self.framework_root = framework_root
        self.last_error: PromptBundleError | None = None
        self._snapshot = self._load()

    def _load(self) -> PromptBundleSnapshot:
        text = read_prompt_file(self.manifest_path.parent, self.manifest_path.name)
        manifest = parse_manifest(text)
        context = PromptBuildContext(
            run_id="prompt-bundle-validation",
            variables=trusted_task_context_variables(),
        )
        snapshot = validate_prompt_bundle(
            manifest,
            business_root=self.business_root,
            framework_root=self.framework_root,
            context=context,
        )
        validate_static_placeholders(snapshot)
        return snapshot

    @property
    def snapshot(self) -> PromptBundleSnapshot:
        return self._snapshot

    def refresh(self) -> PromptBundleSnapshot:
        """Try the current manifest; keep the last valid snapshot on any failure."""
        try:
            candidate = self._load()
        except PromptBundleError as exc:
            self.last_error = exc
            return self._snapshot
        self._snapshot = candidate
        self.last_error = None
        return candidate


@dataclass(frozen=True, kw_only=True)
class CompiledPrompts:
    snapshot: PromptBundleSnapshot
    requirements: Mapping[str, str] = field(default_factory=dict)
    compression: str | None = None
    custom_compression: bool = False
    task_context_enabled: bool = True
    source: PromptBundleSource | None = None

    def render_requirement(self, name: str, params: Mapping[str, str]) -> str:
        template = self.requirements.get(name)
        if template is None:
            raise KeyError(f"Unknown requirement prompt template: {name}")
        return render_template(template, params)

    def build_context(self, run_id: str, *, variables: Mapping[str, str] | None = None) -> PromptBuildContext:
        return PromptBuildContext(
            run_id=run_id,
            variables=trusted_task_context_variables() if variables is None else variables,
            task_context_enabled=self.task_context_enabled,
        )

    def build_for_run(self, run_id: str, *, variables: Mapping[str, str] | None = None,
                      snapshot: PromptBundleSnapshot | None = None) -> tuple[PromptBundleSnapshot, PromptBuildResult]:
        """Capture the current approved snapshot for one new run and render it."""
        chosen = self.source.refresh() if (snapshot is None and self.source is not None) else snapshot
        if chosen is None:
            chosen = self.snapshot
        context = self.build_context(run_id, variables=variables)
        return chosen, PromptManager().build(chosen, context)

    def preview(self, *, variables: Mapping[str, str] | None = None) -> PromptBuildResult:
        context = self.build_context("prompt-preview", variables=variables)
        return PromptManager().build(self.snapshot, context)

    def fingerprint(self) -> str:
        return self.snapshot.fingerprint()


def _legacy_snapshot(instructions: str, templates_root: Path) -> PromptBundleSnapshot:
    resources: list[PromptResource] = []
    for key, contributor, relative in _LEGACY_FRAMEWORK_RESOURCES:
        text = read_prompt_file(templates_root, relative).strip()
        priority = {"ProtectedExecutionContractContributor": 5, "AgentPromptContributor": 10,
                    "TaskContextContributor": 90}[contributor]
        resources.append(PromptResource(
            resource_key=key, priority=priority, contributor=contributor, file=relative,
            version="legacy", digest=content_digest(text), required=True, enabled=True, text=text,
        ))
    resources.insert(4, PromptResource(
        resource_key="legacy.instructions", priority=30, contributor="BusinessPromptContributor",
        file="legacy.instructions", version="legacy", digest=content_digest(instructions),
        required=True, enabled=True, text=instructions,
    ))
    return PromptBundleSnapshot(
        bundle_key="legacy", bundle_version="legacy", app_id="legacy", environment="legacy",
        release_seq=0, resources=tuple(resources),
    )


def compile_prompts(
    declaration: BusinessPrompts | None,
    *,
    fallback_instructions: str,
    instructions_explicit: bool = False,
    compression_explicit: bool = False,
    business_root: Path | None = None,
    templates_root: Path | None = None,
    task_context_enabled: bool = True,
) -> CompiledPrompts:
    """Validate framework templates and business prompt declarations without SDK coupling."""
    framework_root = PROMPTS_ROOT if templates_root is None else templates_root
    load_framework_templates(framework_root)
    if declaration is not None and not isinstance(declaration, BusinessPrompts):
        raise ValueError("app.business.application.prompts must be BusinessPrompts")

    if declaration is None:
        if (not isinstance(fallback_instructions, str)
                or "\x00" in fallback_instructions
                or not fallback_instructions.strip()):
            raise ValueError("app.business.application.agent.system_prompt must not be blank")
        snapshot = _legacy_snapshot(fallback_instructions.strip(), framework_root)
        return CompiledPrompts(snapshot=snapshot, requirements=MappingProxyType({}),
                               task_context_enabled=task_context_enabled)

    if instructions_explicit:
        raise ValueError("app.business.application.prompts conflicts with AgentData.system_prompt")

    root = paths.BUSINESS_PROMPTS_ROOT if business_root is None else business_root
    manifest_text = read_prompt_file(root, declaration.bundle)
    manifest = parse_manifest(manifest_text)
    snapshot = validate_prompt_bundle(manifest, business_root=root, framework_root=framework_root,
                                      context=None)
    source = PromptBundleSource(root / declaration.bundle, business_root=root, framework_root=framework_root)

    requirements: dict[str, str] = {}
    for name, relative in declaration.requirements.items():
        text = read_prompt_file(root, relative)
        template_placeholders(text)
        cleaned = text.strip()
        if not cleaned:
            raise ValueError(f"Requirement prompt template must not be empty: {name}")
        requirements[name] = cleaned

    compression: str | None = None
    if declaration.compression is not None:
        if compression_explicit:
            raise ValueError(
                "app.business.application.prompts.compression conflicts with ContextConfig.compression_prompt"
            )
        text = read_prompt_file(root, declaration.compression)
        if template_placeholders(text):
            raise ValueError(f"Compression prompt must not contain placeholders: {declaration.compression}")
        compression = text.strip()
        if not compression:
            raise ValueError("app.business.application.prompts.compression must not be blank")
        custom_compression = True
    else:
        custom_compression = compression_explicit

    return CompiledPrompts(
        snapshot=snapshot, requirements=MappingProxyType(requirements), compression=compression,
        custom_compression=custom_compression, task_context_enabled=task_context_enabled, source=source,
    )
