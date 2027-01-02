# Agent Service Template

## Agent skills

### Issue tracker

Track specs and implementation issues in this project's `.scratch/` directory. For paths, numbering, and comments, see [issue tracker](docs/agents/issue-tracker.md).

### Triage labels

When triaging an implementation issue, use the five [triage labels](docs/agents/triage-labels.md). For completion and wayfinder exploration states, see the [issue tracker](docs/agents/issue-tracker.md#本项目约定).

### Domain docs

This project has a single domain context. For glossary terms and architectural decisions, see [domain docs](docs/agents/domain.md).

定制业务 Agent、提示词、工具、中间件、业务 API、业务表或前端页面时，先查[开发指南的任务表](docs/business-agent.md#开发业务-agent)，按任务定位业务目录、公开接口和验证步骤。

## 目录边界

- `backend/` 是自包含服务，配置、脚本、清单和测试只从服务目录读取。遵循[局部技术约定](backend/AGENTS.md)。`backend/template.json` 是模板版本来源。
- `frontend-module/` 是可选挂载的对话源码。保持 `core/` 独立于界面、样式和宿主，业务工具与结构化终稿渲染器放在 `renderers/`。
- `test-host/` 用于模板联调与浏览器回归。测试宿主、根目录发布脚本、示例和本仓 SDD 规则均不随业务挂载交付。挂载和升级边界见[业务指南](docs/business-agent.md#代码归属与升级保护)。

## 开发工作流

调用 `/grill-with-docs` 后，本轮只澄清需求，按需记录术语和架构决策。汇总已确认的行为、架构约束和范围，停下等用户主动调用 `/to-spec`。用户对设计选项的回答只确认该选项。

`/to-spec` 对照已确认决策编写 `.scratch/<feature>/spec.md`，有 `docs/templates/spec.md` 时沿用其章节，否则使用内置模板。交给用户评审。`ready-for-agent` 表示规格已就绪。规格评审通过且用户明确要求开始实现后，才写实现代码。

对于需求明确、用户直接要求实现的小改动，可在对话中完成。一旦使用 `/grill-with-docs`，小改动也遵循上述步骤。跨会话特性在 `.scratch/<feature>/` 中维护规格和工单。选择流程时可运行 `/ask-matt`。

- **设计与拆单**　复杂特性在规格确定后用 `/to-design <feature>`。需要设计评审时先通过评审。`/to-tickets` 发布前核对关键决策均有工单和验收方式承接，有 `design.md` 时工单引用对应章节。仅凭仓库文档应能独立实施。
- **实施**　按规格、设计和工单开发。多人分工时，在规格或工单中写明负责人、依赖和共享接口。需求或架构需调整时交回设计方确认，再更新依据。开发自审用 `code-review`。
- **正式评审**　有设计的特性合入前用 `/sdd-review <feature>`。用户针对明确特性要求审核实现或复审修复时也用 `sdd-review`。检查分支相对目标分支的差异，按[工单约定](docs/agents/issue-tracker.md#本项目约定)交接问题与修复。
- **分级验证**　开发、工单合并、自审、评审修复与复验、临时集成 PR 默认只跑覆盖本次改动的[关联用例](README.md#日常验证)。先查已有记录，优先选单个用例或模块。通过后即停止，仅在新增改动、失败、风险未覆盖或明确要求时扩大范围。纯文档只查内容和引用。
  - 只改 Windows 或 Linux 脚本，只验证对应平台。共享配置加载、监听或启停行为影响两端时，双端各验证受影响的场景。
  - 浏览器、实机启停、持久化恢复、PostgreSQL、真实模型、镜像和 Compose 按影响或明确验收要求[单独选择](README.md#专项验收)。评审修复按问题编号复验，历史缺口单列，未受影响的专项复用有效证据。
  - 开发验证需要 PostgreSQL 时，默认复用 `backend/.env.local` 配置的库，无需重复确认。缺少测试变量时从该配置临时注入。需隔离时优先用同一实例的专用测试库，另建实例前须说明原因并征得同意。
  - **仅在向 `main` 创建非纯文档 PR 前**（可在正式评审通过后、`/doc-sync <feature>` 关闭规格前或收尾时），PR 作者须确保拟提交代码版本已在本地通过[完整离线 Python 测试](README.md#完整离线测试)，纯文档与规格收尾提交可复用该通过结果。混合改动、复用条件和记录要求见[验证范围](docs/contributing.md#验证范围)。
- **验收**　把规格和工单的验收项写成复选框，逐项记录验证方法和结果。通过的项勾选，失败或未执行的项保持未勾选并注明原因。所有项都已通过或由用户明确取消后，实施工单才可设为 `Status: done`。
- **现行文档与原型**　从[现行文档索引](docs/current/README.md)按模块查找已接受的需求和对应代码。实现偏离需求时登记缺陷。涉及 UI 变更时，先用可直接打开的 HTML 确认页面行为，首次制作时创建 `docs/prototype/` 存放原型。`/prototype` 产生的一次性探索原型留在本地研究分支。新需求或优化在当次对话完成实现后，直接将现行事实同步到 `docs/current/`、根 `README.md` 与[开发指南](docs/business-agent.md)，不在正式文档中堆叠任务编号、`.scratch/` 过程链接或已被取代的旧方案。
- **收尾**　正式评审通过后，在当前特性分支完成合入前验证，运行 `/doc-sync <feature>`，核对评审与验收，同步受影响的模块文档和已有 UI 原型，将规格设为 `Status: done` 并一并归档本特性的 `review.md`，随后随特性通过同一个 PR 合入目标分支。特性目录留在原位供追溯，新需求或缺陷另开特性。多人并行修改共享文档易冲突时，也可在合入后再另提纯文档收尾 PR。
