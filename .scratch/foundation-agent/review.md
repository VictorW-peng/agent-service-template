# 台账助手评审与复验

## 第一轮

内嵌 main 工作树，2026-12-27。对照[验收路径](spec.md#testing-decisions)、[03 运行规则](issues/03-runtime.md)与[应用契约](../../../app-project-templates/standards/agent-access-v1.md)。**首轮未通过，第二轮复审已通过，真实组合待验收。** Codex 以实际运行代码及内存替身复现 R01–R03。平台用 Java 和 PostgreSQL 复现 R04。Antigravity 对照聊天宿主、生产入口和测试环境复现 R06、R07。首轮交回时五项尚待处理。

| 编号 | 等级与状态 | 证据与影响 | 要求的复验 |
| --- | --- | --- | --- |
| R01 | P1 已通过 | framework/runtime/events.py 160–167、api/events.py 18–35。同人两次登录 A、B 同时订阅 A 的运行。预览发送受阻，撤台账权并复核 A 后，B 仍收到未落库的工装名单。 | 取消失权运行在所有订阅中的未完成交付。B 自己的独立任务仍运行。另验仅 A 退出，B 仍有自己的助手准入。 |
| R02 | P1 已通过 | runtime/output.py 88–90、148–153，content.py 30–32，runs.py 258–261。run.started 之后取得独立数据范围，仅输出结构化终稿时，重建上下文收到已被拒绝复用的终稿。 | 追问和重试均须先检查当前复用权限。纯结构化内容无正文事件也受约束，保留本人对已交付历史的回看。 |
| R03 | P1 已通过 | runtime/events.py 263、output.py 81–82、run_access.py 113–118、runs.py 172–175。每次决定 100 毫秒，时限 450 毫秒，同一登录两个对话均获准。只有其中一个加 live 订阅，两者都会因争用锁失败。 | 同样时限下两者均完成。超时、撤权时仍拒绝交付，互不拖累。禁止延长超时或删去关键复核。 |
| R04 | P1 已通过 | business/foundation_client.py 每次请求重载证书使首次 /api/app 出现 503。 | 使用验签开启的预加载上下文，按请求隔离凭据。原 5 秒时限下平台已复测成功，[真实查询与审计](../../../app-project-templates/.scratch/foundation-agent/platform-verification.md)已通过。 |
| R05 | P2 已通过 | 原客户端允许含逗号的服务配置，与 Java 不一致。 | 01 已补拒绝及回归。检查配置缺失、关闭及正常值。 |
| R06 | P1 已通过 | frontend-module/components/ChatWidget.tsx 25、35–48、87–127 和 ChatDrawer.tsx 7–61。直接挂载收起的悬浮组件即会请求应用信息，Esc 依靠测试宿主模拟。 | 去掉模拟开关与外部 Esc 补丁，用真实组件复验首开前零请求、收起还焦、再开保留状态、嵌套弹层优先处理。 |
| R07 | P1 已通过 | backend/tests/conftest.py 8 与 framework/config/environment.py 9–52。进程有桥接配置时只清 AGENT_ID，business/agent.py 导入失败。 | 使用模拟进程配置执行收集及定向测试，桥接和轻量变量在测试中隔离。运行时显式缺配仍拒绝。 |

01 与 05 离线回归 26 项通过。上述问题的复验由本仓负责，真实应用与派生组合由平台另记。

03 在原时限下修复运行与订阅，39 项离线用例通过，见[运行工单](issues/03-runtime.md)。04 修复直接挂载和按键处理，移除模拟宿主补丁，5 项新场景和 7 项回归通过，见[聊天工单](issues/04-chat.md)。R07 已用预置环境复验收集和执行共 27 项。

## 第二轮增量复审

Codex 按原次序重放 9 个离线场景，R01–R05 已通过。双登录阻塞预览在撤权、退出及超时时中断，另一次独立任务完成。失去权限后不会复用纯结构化终稿，450 毫秒预算未变。证书上下文和传输隔离也通过核对。

Antigravity 复验 R05、R06、R07 通过。直挂 6 个浏览器场景已验证，键盘交互由组件提供。预置冲突配置复验 01、05 共 27 项，另有导入和默认鉴权 6 项通过。单跑 scripts/tests 子树不会加载 tests/conftest.py。按标准入口验收。

**R01–R07 代码评审通过，验收待完成。** [Java 组合实测](../../../app-project-templates/.scratch/foundation-agent/platform-verification.md)区分进程内测试与真实 HTTP 侧栏访问。独立路由接线另由[初始化器](../../../project-initializer/.scratch/foundation-agent/review.md)负责。

## 第六批运行层和组合验收

[运行层工单](issues/06-runtime-acceptance.md)的双重取消修正经独立复核，9 种顺序均通过。真实登录、受信 HTTPS 桥接、台账问答和两权分撤在 Java 与 Python 新建及追加项目均通过，见[平台组合记录](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md#第六批提交版联验)。

Windows 短临时目录三进程回归 1,807 项通过、23 项跳过、1 项超时。未调整时限，单独复跑流式模块 13 项通过。专用 PostgreSQL 库中用 unittest 显式执行共 15 项，观测与迁移 7 项、业务域与存储 8 项通过。Linux 在带进程回收的测试容器中补验安装、生命周期、部署与链接共 7 项通过，另有硬链接对照通过。Docker 本机镜像交付、导出和重载通过，未上传镜像。

## 合入前完整离线回归

2026-12-27，在 Windows 上复验 `fix(runtime): finish tool audit once across repeated cancellation`，后续改动仅为文档和验收归档。在 `backend/` 中使用全新的短临时目录执行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15 -p no:cacheprovider --basetemp <临时目录> --tb=short`，1,808 项及 530 个子测试通过，耗时 9 分 28 秒。上次超时未复现。5 条警告来自 Nacos 依赖的配置弃用和 JWT 算法校验测试的密钥长度提示。23 项条件跳过见上节 PostgreSQL、Linux 与 Docker 的专项结果。随后执行 `uv run --locked pytest -q ../scripts/tests -p no:cacheprovider --tb=short`，7 项通过。
