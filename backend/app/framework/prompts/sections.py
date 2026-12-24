"""Pure-text builders for the six system prompt sections and runtime auxiliary prompts."""
from collections.abc import Sequence

from ..runtime.contracts import canonical_json
from .loader import framework_templates
from .template import render_template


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


def compression_prompt(base_prompt: str, current_time: str) -> str:
    """Format the history compression prompt with current time and framework addon."""
    assets = framework_templates()
    rendered = base_prompt.replace("{current_time}", current_time)
    return f"{rendered}\n{assets['runtime/compression_addon.md']}"


def format_business_data(data_json: str) -> str:
    """Format temporary non-instruction business data text."""
    assets = framework_templates()
    return render_template(assets["runtime/business_data.md"], {"data": data_json})


def format_knowledge_fragments(items, notice) -> str:
    """Format temporary knowledge fragments payload text."""
    assets = framework_templates()
    payload = canonical_json(dict(items=items, notice=notice))
    return render_template(assets["runtime/knowledge_fragments.md"], {"payload": payload})


def format_history_references(rows) -> str:
    """Format private history readback reference directory text."""
    assets = framework_templates()
    return render_template(assets["runtime/history_references.md"], {"payload": canonical_json(rows)})


def format_history_evidence(rows) -> str:
    """Format retained historical evidence facts text."""
    assets = framework_templates()
    return render_template(assets["runtime/history_evidence.md"], {"payload": canonical_json(rows)})


def format_history_citations(run_id: str, answer: str, citations) -> str:
    """Append historical source notes to a delivered answer when citations exist."""
    if not citations:
        return answer
    assets = framework_templates()
    sources = canonical_json(dict(run_id=run_id, citations=citations))
    return render_template(assets["runtime/history_citations.md"], {"answer": answer, "sources": sources})


def follow_up_prefix() -> str:
    """Return the prefix used for delivered structured results in follow-up history."""
    assets = framework_templates()
    return assets["runtime/follow_up_structured.md"].removesuffix("{{payload}}")


def format_follow_up_structured(value) -> str:
    """Format a validated structured output object for follow-up conversation turns."""
    assets = framework_templates()
    return render_template(assets["runtime/follow_up_structured.md"], {"payload": canonical_json(value)})
