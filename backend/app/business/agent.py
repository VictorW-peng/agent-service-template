from pathlib import Path

from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, ReadOnly, ToolAdapterSet


prompt = Path(__file__).with_name("prompts").joinpath("system.md").read_text(encoding="utf-8").strip()
application = BusinessApp(
    tool_adapters=(ToolAdapterSet(operations={"query": ReadOnly()}),),
    agent=AgentData(name="assistant", system_prompt=prompt),
    branding=Branding(
        welcome="有什么可以帮你？",
        suggestions=("帮我起草一封工作邮件", "如何把一个复杂任务拆成可执行的步骤？"),
    ),
)
