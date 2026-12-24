"""Six-section system prompt orchestration and base prompt middleware."""
from dataclasses import dataclass

from agentscope.message import SystemMsg
from agentscope.middleware import MiddlewareBase

from ...discovery import DiscoverCapabilities
from ...structured import INTERNAL_TOOL_NAME
from .sections import (
    build_base_sections,
    build_capabilities_section,
    build_environment_section,
    build_knowledge_section,
    build_requirements_section,
)


@dataclass(frozen=True, kw_only=True)
class PromptMetadata:
    revision: int
    has_requirements: bool
    has_knowledge: bool
    skill_candidates: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class SystemPromptAssembly:
    message: SystemMsg
    metadata: PromptMetadata


class BasePrompt(MiddlewareBase):
    def __init__(self, instructions: str):
        self.text = build_base_sections(instructions)

    async def on_system_prompt(self, agent, current_prompt):
        return self.text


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
    metadata = PromptMetadata(
        revision=attempt.prompt_revision,
        has_requirements=bool(attempt.requirements),
        has_knowledge=knowledge_enabled,
        skill_candidates=tuple(candidates),
    )
    if not estimate_only and attempt.observation is not None:
        # The business requirements can change during nested compression or authorization.
        attempt.prompt_versions[system_msg.id] = metadata
    return SystemPromptAssembly(message=system_msg, metadata=metadata)
