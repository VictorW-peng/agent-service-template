# 从聊天助手接入业务流程

默认助手的后端入口是 [application](../backend/app/business/__init__.py)，前端入口是 [App](../frontend/src/business/App.tsx)。初始化后的仓库可直接修改这两个文件。完整实现见[设备分析示例](../examples/equipment/README.md)。升级已有应用先读[旧版本衔接步骤](releases/existing-app.md)。

## 给每次提问绑定业务逻辑

仅需调整角色和能力时，修改 `BusinessApp.agent` 的原生 `AgentData`，用 `local_tools=(lookup,)` 显式注册本地函数。导入业务包时只声明配置。一个服务沿用一套模型、队列、工作区和会话存储。

需要在推理前后执行规则时，给 `BusinessApp` 传入同步函数 `bind`。每次尝试都会新建中间件实例，下面的片段可放进业务包。

```python
from agentscope.middleware import MiddlewareBase
from app.extensions import RunHooks


class OutputPolicy(MiddlewareBase):
    async def on_system_prompt(self, agent, current_prompt):
        return current_prompt + "\n先给结论，并注明仍需核实的数据。"


def bind(run):
    return RunHooks(middlewares=(OutputPolicy(),))
```

同一轮可能多次推理。若要预查状态，在原生 `on_reply` 委托前查询并把允许交给模型的字段存到本轮实例，`on_system_prompt` 只读缓存。业务调用使用 `await run.call_mcp(service, name, arguments)`，由业务代码确定服务和工具。不要把模型给出的任意名称转交此接口。调用前核对目标对象，服务端在实际读写时也要校验权限。

需要改写执行过程时，用 `agent_cls` 指定原生 `Agent` 子类。在 `reply_stream` 内通过 `run_for(self)` 取本轮信息。保留服务传入的构造参数和中间件，逐项转发原生流事件，退出时关闭嵌套流并传播取消。只重写 `reply` 不会改变服务的流式调用路径。

## 页面如何指定业务对象

业务首页导出默认组件和 `chatOptions`。将 `home` 设为 `"/chat"` 可把首页留给业务页面。`/chat/{session_id}` 始终进入完整对话。业务路由使用相对路径的 `APIRouter`，传给 `BusinessApp.router` 后统一挂载到 `/api/business`。

```tsx
import { ChatPanel, useChatBinding } from "../chat";

function Assistant({ workshop, device }: { workshop: string; device: string }) {
  const binding = useChatBinding({
    key: JSON.stringify([workshop, device]),
    context: { workshop_id: workshop, device_id: device },
  });
  return <ChatPanel binding={binding} />;
}
```

`key` 决定页面接续的会话。固定键可跨对象共享会话，进入对象时分配新的键可每次另起一段对话。键应在本次访问期间稳定。整页刷新后若需恢复嵌入会话，由宿主保存并传回 `sessionId`。会话关联不会限制共享历史的可见性。

后端用 `ContextPolicy(schema, authorize)` 声明引用类型和授权函数。Pydantic 模型启用 `strict=True`、`frozen=True`、`extra="forbid"`，只包含必要标识。异步授权函数接收当前请求和对象，省略对象时收到 `None`。无权限抛出 `PermissionError`，对外返回 403。授权服务异常返回 503。未声明上下文的应用拒绝额外字段。

提问时向 `POST /api/runs` 传入 `input`、可选的 `session_id` 和已声明的 `context`。重试时只向 `POST /api/runs/{run_id}/retry` 发送无请求体的请求，服务端恢复原问题和原对象并重新鉴权。对象字段演进时同步迁移旧引用，避免历史问题失去目标。

授权函数和本次运行共用同一个引用实例。引用按字段名保存为 JSON，重新校验已规范化的引用必须得到相同结果。例如补充车间前缀时，先检查标识是否已有前缀。无法原样恢复的引用在受理前返回 422，历史引用无法恢复时重试返回 409。两种情况都不会创建运行。

## 正文、归档和重试

需要归档时，在 `bind` 中定义接收正文的异步函数，作为 `RunHooks(after_saved=archive)` 返回。SDK 保存回复与状态后才执行该函数，等待时间计入运行时限。必要步骤失败可抛出 `BusinessFailure` 子类，以类属性 `code` 和 `public_message` 提供固定公开文案。可选步骤的异常由业务代码自行处理。

最终回复为空或仅含空白时，运行失败并跳过归档。工具调用前的进度说明不能代替最终回复。`code` 使用 1 至 64 个字符的非空白字符串，超长或无效时回退为 `business_error`。无效的公开文案使用默认提示“业务处理失败。”。

只有成功终态推进追问起点。已经提交的业务写入在停止或失败后仍然保留。用 `original_run_id`、对象和操作类型组成查重键，用 `run_id` 记录每次尝试。`retry_of_run_id` 只指向直接来源。写入响应丢失时先按查重键核对，再决定复用或补偿。

有业务表时声明 [BusinessSchema](../backend/app/db/business.py)，由管理员准备独立 schema。通过 `async with run.transaction() as conn` 或 `async with business_transaction(request) as conn` 使用短事务，在外部模型或工具调用之前结束事务。用 `python -m app.migrate` 核对迁移和运行权限。
