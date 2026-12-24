from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, BusinessPrompts, ReadOnly, ToolAdapterSet


application = BusinessApp(
    tool_adapters=(ToolAdapterSet(operations={"query": ReadOnly()}),),
    agent=AgentData(name="assistant"),
    prompts=BusinessPrompts(instructions=("agent.md",)),
    branding=Branding(
        welcome="有什么可以帮你？",
        suggestions=("帮我起草一封工作邮件", "如何把一个复杂任务拆成可执行的步骤？"),
    ),
)
