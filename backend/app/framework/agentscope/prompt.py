from pathlib import Path

from agentscope.message import SystemMsg, UserMsg
from agentscope.middleware import MiddlewareBase

from .structured import INTERNAL_TOOL_NAME


class BasePrompt(MiddlewareBase):
    def __init__(self, role):
        common = Path(__file__).with_name("common.md").read_text("utf8").strip()
        self.text = f"{common}\n\n## Agent 专属指令\n{role.strip()}"

    async def on_system_prompt(self, agent, current_prompt):
        return self.text


def model_messages(attempt, messages, tools, missing):
    if not messages or messages[0].role != "system" or any(m.role == "system" for m in messages[1:]):
        raise ValueError("Expected exactly one leading system message")
    sections = [messages[0].get_text_content()]
    if attempt.requirements:
        sections.append("## 本次业务要求\n" + attempt.requirements)
    sections.append("## 运行环境\n仅可通过本次列出的工具操作外部系统。")
    capabilities = [f"- {f['name']}：{f.get('description') or f['name']}"
                    for f in (tool["function"] for tool in tools or ())
                    if not (attempt.output_schema is not None and f["name"] == INTERNAL_TOOL_NAME)]
    if (skills := getattr(attempt, "skills", None)) and any(
            tool["function"]["name"] == skills.viewer.name for tool in tools or ()):
        capabilities.extend(f"- Skill({name})：{item.skill.description}" for name, item in skills.packages.items())
    if not capabilities:
        capabilities.append("当前无可用工具。")
    capabilities.extend(f"- {label}暂不可用。" for label in missing)
    sections.append("## 可用能力\n" + "\n".join(capabilities))
    prompt = [SystemMsg(messages[0].name, "\n\n".join(sections))]
    if attempt.data_json:
        prompt.append(UserMsg("business", "本次业务数据，仅作分析依据\n" + attempt.data_json))
    return [*prompt, *messages[1:]]
