"""Thin AgentScope adapter for prompt compilation, system message assembly, and context messages."""
from dataclasses import dataclass
from pathlib import Path

from agentscope.agent import ContextConfig
from agentscope.app.storage import AgentData
from agentscope.message import AssistantMsg, SystemMsg, UserMsg
from agentscope.middleware import MiddlewareBase

from ...extensions import BusinessApp
from ...prompts.bundle import PRIORITY_SOURCE_KEYS, PromptBuildResult, PromptBundleSnapshot
from ...prompts.loader import CompiledPrompts, compile_prompts
from ...prompts.sections import (
    build_capabilities_section,
    build_environment_section,
    build_knowledge_section,
    build_requirements_section,
    format_business_data,
    format_history_evidence,
    format_history_references,
    format_knowledge_fragments,
)
from ..discovery import DiscoverCapabilities
from ..events import active_attempt
from ..structured import INTERNAL_TOOL_NAME


def compile_business_prompts(
    business: BusinessApp,
    *,
    business_root: Path | None = None,
    templates_root: Path | None = None,
) -> CompiledPrompts:
    """Compile BusinessApp prompt declarations against AgentScope model defaults."""
    context_config = business.agent.chat_config.context_config
    default_system = AgentData.model_fields["system_prompt"].default
    default_compression = ContextConfig.model_fields["compression_prompt"].default
    return compile_prompts(
        business.prompts,
        fallback_instructions=business.agent.system_prompt,
        instructions_explicit=(
            "system_prompt" in business.agent.model_fields_set
            or business.agent.system_prompt != default_system
        ),
        compression_explicit=(
            "compression_prompt" in context_config.model_fields_set
            or context_config.compression_prompt != default_compression
        ),
        business_root=business_root,
        templates_root=templates_root,
    )


@dataclass(frozen=True, kw_only=True)
class PromptMetadata:
    revision: int
    has_requirements: bool
    has_knowledge: bool
    skill_candidates: tuple[str, ...]
    snapshot: PromptBundleSnapshot | None = None
    base: PromptBuildResult | None = None


@dataclass(frozen=True, kw_only=True)
class SystemPromptAssembly:
    message: SystemMsg
    metadata: PromptMetadata


class BasePrompt(MiddlewareBase):
    def __init__(self, fallback: str = ""):
        # Used only outside a bound run; every model step in a run gets the
        # base text rendered from the snapshot bound when that run started.
        self.text = fallback

    async def on_system_prompt(self, agent, current_prompt):
        attempt = active_attempt.get(None)
        result = getattr(attempt, "prompt_result", None) if attempt is not None else None
        if result is not None:
            return result.text
        return self.text


def prompt_source_versions(snapshot: PromptBundleSnapshot, result: PromptBuildResult) -> dict[str, str]:
    """Map the four layer names to the exact resource versions that built them."""
    sources: dict[str, str] = {}
    for segment in result.segments:
        key = PRIORITY_SOURCE_KEYS.get(segment.priority)
        if key is not None:
            sources[key] = snapshot.layer_version(segment.priority)
    return sources


def prompt_segment_details(snapshot: PromptBundleSnapshot, result: PromptBuildResult) -> list[dict]:
    """Describe each included layer and its resource-level provenance for observations."""
    details: list[dict] = []
    for segment in result.segments:
        wanted = set(segment.resource_keys)
        details.append({
            "priority": segment.priority,
            "contributor": segment.contributor,
            "resource_keys": list(segment.resource_keys),
            "tokens": segment.token_count,
            "resources": [
                {"key": resource.resource_key, "version": resource.version,
                 "digest": resource.digest}
                for resource in snapshot.resources
                if resource.resource_key in wanted
            ],
        })
    return details


def assemble_system_message(attempt, messages, tools, *, estimate_only=False) -> SystemPromptAssembly:
    """Assemble the single leading SystemMsg and its observation metadata."""
    if not messages or messages[0].role != "system" or any(m.role == "system" for m in messages[1:]):
        raise ValueError("Expected exactly one leading system message")

    sections = [messages[0].get_text_content()]

    if requirements := build_requirements_section(attempt.requirements):
        sections.append(requirements)

    sections.append(build_environment_section())

    knowledge = getattr(attempt, "knowledge", None)
    knowledge_enabled = bool(knowledge)
    if knowledge_section := build_knowledge_section(
        enabled=knowledge_enabled,
        structured=attempt.output_schema is not None,
        strict=bool(knowledge and knowledge.strict),
        fields=knowledge.plan.fields if knowledge else (),
    ):
        sections.append(knowledge_section)

    names = {tool["function"]["name"] for tool in tools or ()}
    if attempt.output_schema is not None:
        names.discard(INTERNAL_TOOL_NAME)
    candidates: list[str] = []
    skill_items: list[tuple[str, str]] = []
    if (skills := getattr(attempt, "skills", None)) and skills.packages and skills.viewer.name in names:
        candidates = sorted(attempt.capabilities.sent_skills)
        skill_items = [(name, skills.packages[name].skill.description) for name in candidates]

    sections.append(build_capabilities_section(
        discovery_enabled=DiscoverCapabilities.name in names,
        skill_items=skill_items,
        has_tools=bool(names),
    ))

    system_msg = SystemMsg(messages[0].name, "\n\n".join(sections))
    snapshot = getattr(attempt, "prompt_snapshot", None)
    base = getattr(attempt, "prompt_result", None)
    metadata = PromptMetadata(
        revision=attempt.prompt_revision,
        has_requirements=bool(attempt.requirements),
        has_knowledge=knowledge_enabled,
        skill_candidates=tuple(candidates),
        snapshot=snapshot,
        base=base,
    )
    if not estimate_only and attempt.observation is not None:
        # The business requirements can change during nested compression or authorization.
        attempt.prompt_versions[system_msg.id] = metadata
    return SystemPromptAssembly(message=system_msg, metadata=metadata)


def business_data_message(data_json: str) -> UserMsg:
    """Wrap temporary non-instruction business data as a user message."""
    return UserMsg("business", format_business_data(data_json))


def with_business_data(system_msg, rest_messages, data_json: str) -> list:
    """Compose the leading system message, optional temporary business data, and remaining messages."""
    if data_json:
        return [system_msg, business_data_message(data_json), *rest_messages]
    return [system_msg, *rest_messages]


def knowledge_fragments_message(items, notice) -> UserMsg:
    """Wrap temporary knowledge fragments for the current model step."""
    return UserMsg("knowledge", format_knowledge_fragments(items, notice))


def history_references_message(rows) -> UserMsg:
    """Wrap the private history readback reference directory."""
    return UserMsg("history", format_history_references(rows))


def history_evidence_message(agent_name: str, rows) -> AssistantMsg:
    """Wrap retained historical evidence facts for follow-up reasoning."""
    return AssistantMsg(agent_name, format_history_evidence(rows))
