"""Load and validate framework prompt templates and business prompt declarations."""
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from agentscope.agent import ContextConfig
from agentscope.app.storage import AgentData

from ....config import paths
from ....extensions import BusinessApp, BusinessPrompts, read_prompt_file, render_template, template_placeholders

TEMPLATES_ROOT = Path(__file__).resolve().parent / "templates"

FRAMEWORK_TEMPLATE_SCHEMA: Mapping[str, frozenset[str]] = MappingProxyType({
    "system/common.md": frozenset(),
    "system/agent.md": frozenset({"instructions"}),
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


@dataclass(frozen=True)
class FrameworkTemplates:
    templates: Mapping[str, str]

    def __getitem__(self, key: str) -> str:
        return self.templates[key]


def load_framework_templates(root: Path | None = None) -> FrameworkTemplates:
    """Read and validate all required framework prompt templates from disk."""
    base = TEMPLATES_ROOT if root is None else root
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
    return _cached_framework_templates(TEMPLATES_ROOT)


@dataclass(frozen=True, kw_only=True)
class CompiledPrompts:
    instructions: str
    requirements: Mapping[str, str]
    compression: str | None = None
    custom_compression: bool = False

    def render_requirement(self, name: str, params: Mapping[str, str]) -> str:
        template = self.requirements.get(name)
        if template is None:
            raise KeyError(f"Unknown requirement prompt template: {name}")
        return render_template(template, params)


def compile_prompts(business: BusinessApp, *, business_root: Path | None = None,
                    templates_root: Path | None = None) -> CompiledPrompts:
    """Validate framework templates and business prompt declarations at startup/preflight."""
    load_framework_templates(templates_root)
    declaration = business.prompts
    if declaration is not None and not isinstance(declaration, BusinessPrompts):
        raise ValueError("app.business.application.prompts must be BusinessPrompts")

    context_config = business.agent.chat_config.context_config
    default_compression = ContextConfig.model_fields["compression_prompt"].default

    if declaration is None:
        raw_role = business.agent.system_prompt
        if not isinstance(raw_role, str) or "\x00" in raw_role or not raw_role.strip():
            raise ValueError("app.business.application.agent.system_prompt must not be blank")
        return CompiledPrompts(
            instructions=raw_role.strip(),
            requirements=MappingProxyType({}),
            compression=None,
            custom_compression=context_config.compression_prompt != default_compression,
        )

    default_system = AgentData.model_fields["system_prompt"].default
    if ("system_prompt" in business.agent.model_fields_set
            or business.agent.system_prompt != default_system):
        raise ValueError("app.business.application.prompts conflicts with AgentData.system_prompt")

    root = paths.BUSINESS_PROMPTS_ROOT if business_root is None else business_root
    instruction_parts: list[str] = []
    for relative in declaration.instructions:
        text = read_prompt_file(root, relative)
        if template_placeholders(text):
            raise ValueError(f"Static instruction prompt must not contain placeholders: {relative}")
        cleaned = text.strip()
        if cleaned:
            instruction_parts.append(cleaned)
    instructions = "\n\n".join(instruction_parts)
    if not instructions:
        raise ValueError("app.business.application.prompts.instructions must not be blank")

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
        if ("compression_prompt" in context_config.model_fields_set
                or context_config.compression_prompt != default_compression):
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
        custom_compression = context_config.compression_prompt != default_compression

    return CompiledPrompts(
        instructions=instructions,
        requirements=MappingProxyType(requirements),
        compression=compression,
        custom_compression=custom_compression,
    )
