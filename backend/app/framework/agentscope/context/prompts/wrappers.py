"""Runtime auxiliary prompts and temporary context message wrappers."""
from agentscope.message import AssistantMsg, UserMsg

from ....extensions import render_template
from ....runtime.contracts import canonical_json
from .assets import framework_templates


def compression_prompt(base_prompt: str, current_time: str) -> str:
    """Format the history compression prompt with current time and framework addon."""
    assets = framework_templates()
    rendered = base_prompt.replace("{current_time}", current_time)
    return f"{rendered}\n{assets['runtime/compression_addon.md']}"


def business_data_message(data_json: str) -> UserMsg:
    """Wrap temporary non-instruction business data as a user message."""
    assets = framework_templates()
    return UserMsg("business", render_template(assets["runtime/business_data.md"], {"data": data_json}))


def with_business_data(system_msg, rest_messages, data_json: str) -> list:
    """Compose the leading system message, optional temporary business data, and remaining messages."""
    if data_json:
        return [system_msg, business_data_message(data_json), *rest_messages]
    return [system_msg, *rest_messages]


def knowledge_fragments_message(items, notice) -> UserMsg:
    """Wrap temporary knowledge fragments for the current model step."""
    assets = framework_templates()
    payload = canonical_json(dict(items=items, notice=notice))
    return UserMsg("knowledge", render_template(assets["runtime/knowledge_fragments.md"], {"payload": payload}))


def history_references_message(rows) -> UserMsg:
    """Wrap the private history readback reference directory."""
    assets = framework_templates()
    return UserMsg("history", render_template(assets["runtime/history_references.md"], {"payload": canonical_json(rows)}))


def history_evidence_message(agent_name: str, rows) -> AssistantMsg:
    """Wrap retained historical evidence facts for follow-up reasoning."""
    assets = framework_templates()
    return AssistantMsg(
        agent_name,
        render_template(assets["runtime/history_evidence.md"], {"payload": canonical_json(rows)}),
    )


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
