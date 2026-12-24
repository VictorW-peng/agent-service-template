"""Strongly-typed builders for the six explicit system prompt sections."""
from collections.abc import Sequence

from ....extensions import render_template
from .assets import framework_templates


def build_base_sections(instructions: str) -> str:
    """Build sections 1 (common constraints) and 2 (Agent-specific instructions)."""
    assets = framework_templates()
    common = assets["system/common.md"]
    agent = render_template(assets["system/agent.md"], {"instructions": instructions.strip()})
    return f"{common}\n\n{agent}"


def build_requirements_section(requirements: str) -> str | None:
    """Build section 3 (current run requirements) when non-empty."""
    if not requirements:
        return None
    assets = framework_templates()
    return render_template(assets["system/requirements.md"], {"requirements": requirements})


def build_environment_section() -> str:
    """Build section 4 (runtime environment)."""
    return framework_templates()["system/environment.md"]


def build_knowledge_section(*, enabled: bool, structured: bool = False, strict: bool = False,
                            fields: Sequence[str] = ()) -> str | None:
    """Build section 5 (knowledge retrieval & citations) when knowledge is enabled."""
    if not enabled:
        return None
    assets = framework_templates()
    parts = [assets["system/knowledge_base.md"]]
    if structured:
        instruction = assets["system/knowledge_structured.md"]
        if strict:
            instruction += assets["system/knowledge_strict.md"]
            if fields:
                instruction += render_template(
                    assets["system/knowledge_strict_fields.md"],
                    {"fields": "、".join(fields)},
                )
        parts.append(instruction)
    return "\n\n".join(parts)


def build_capabilities_section(*, discovery_enabled: bool, skill_items: Sequence[tuple[str, str]] = (),
                               has_tools: bool = False) -> str:
    """Build section 6 (available capabilities)."""
    assets = framework_templates()
    lines: list[str] = []
    if discovery_enabled:
        lines.append(assets["system/capabilities_discovery.md"])
    skill_template = assets["system/capabilities_skill_item.md"]
    for name, description in skill_items:
        lines.append(render_template(skill_template, {"name": name, "description": description}))
    if not lines:
        lines.append(assets["system/capabilities_tools_only.md"] if has_tools
                     else assets["system/capabilities_no_tools.md"])
    return render_template(assets["system/capabilities_section.md"], {"content": "\n".join(lines)})
