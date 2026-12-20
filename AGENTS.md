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
- `frontend-module/` 是可选挂载的对话源码。保持 `core/` 独立于界面、样式和宿主，业务工具渲染器放在 `renderers/`。
- `test-host/` 用于模板联调与浏览器回归。测试宿主、根目录发布脚本、示例和本仓 SDD 规则均不随业务挂载交付。挂载和升级边界见[业务指南](docs/business-agent.md#代码归属与升级保护)。

## 开发工作流

调用 `/grill-with-docs` 后，本轮只澄清需求，按需记录术语和架构决策。汇总已确认的行为、架构约束和范围，停下等用户主动调用 `/to-spec`。用户对设计选项的回答只确认该选项。

`/to-spec` 对照已确认决策编写 `.scratch/<feature>/spec.md`，有 `docs/templates/spec.md` 时沿用其章节，否则使用内置模板。交给用户评审。`ready-for-agent` 表示规格已就绪。规格评审通过且用户明确要求开始实现后，才写实现代码。

对于需求明确、用户直接要求实现的小改动，可在对话中完成。一旦使用 `/grill-with-docs`，小改动也遵循上述步骤。跨会话特性在 `.scratch/<feature>/` 中维护规格和工单。选择流程时可运行 `/ask-matt`。

- **设计与拆单**　复杂特性在规格确定后用 `/to-design <feature>`。需要设计评审时先通过评审。`/to-tickets` 发布前核对关键决策均有工单和验收方式承接，有 `design.md` 时工单引用对应章节。仅凭仓库文档应能独立实施。
- **实施**　按规格、设计和工单开发。多人分工时，在规格或工单中写明负责人、依赖和共享接口。需求或架构需调整时交回设计方确认，再更新依据。开发自审用 `code-review`。
- **正式评审**　有设计的特性合入前用 `/sdd-review <feature>`。用户针对明确特性要求审核实现或复审修复时也用 `sdd-review`。检查分支相对目标分支的差异，按[工单约定](docs/agents/issue-tracker.md#本项目约定)交接问题与修复。
- **验证**　开发、工单合并、评审复验和临时集成 PR 按改动选关联用例。仅在向 `main` 创建非纯文档 PR 前，PR 作者须在本地通过完整离线 Python 测试，可复用覆盖拟提交版本的结果。纯文档只查内容和引用，混有源码、测试、依赖或运行配置改动时按非纯文档处理。按[验证范围和记录示例](docs/contributing.md#验证范围)写明版本、命令、结果、跳过与未执行的原因。
  - 在 `backend/` 用 `uv run --locked pytest -q tests/framework/fast` 跑快速组，或[按节点和模块选择](README.md#日常验证)。完整离线验证先运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`（勿追加 `tests`，以免漏掉服务的 `scripts/tests`），再运行 `uv run --locked pytest -q ../scripts/tests` 验证模板仓发版脚本。
  - 页面或接口契约改动在 `test-host/` 执行 `npm ci`后，按需运行 `npm run build`、`npm run test:contract` 和 `npm run test:e2e`。涉及持久化或恢复时，按需在 `backend/` 运行 `uv run --locked python tests/check_restart.py`。
  - 按 [README](README.md#专项验收) 单独验证 PostgreSQL、真实模型、镜像或 Compose。离线通过不能替代规格和工单要求的专项证据。
- **验收**　把规格和工单的验收项写成复选框，逐项记录验证方法和结果。通过的项勾选，失败或未执行的项保持未勾选并注明原因。所有项都已通过或由用户明确取消后，实施工单才可设为 `Status: done`。
- **现行文档与原型**　从[现行文档索引](docs/current/README.md)按模块查找已接受的需求和对应代码。实现偏离需求时登记缺陷。涉及 UI 变更时，先用可直接打开的 HTML 确认页面行为，首次制作时创建 `docs/prototype/` 存放原型。`/prototype` 产生的一次性探索原型留在本地研究分支。
- **收尾**　合入目标分支并验证后，运行 `/doc-sync <feature>`，核对评审与验收，同步受影响的模块文档和已有 UI 原型。完成后将规格设为 `Status: done`，留在原目录供追溯。新需求或缺陷另开特性。
