from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp


application = BusinessApp(
    AgentData(
        name="assistant",
        system_prompt="Answer in the user's language. If a tool is unavailable, explain which facts could not be verified.",
    ),
    branding=Branding(
        welcome="有什么可以帮你？",
        suggestions=("帮我起草一封工作邮件", "如何把一个复杂任务拆成可执行的步骤？"),
    ),
)
