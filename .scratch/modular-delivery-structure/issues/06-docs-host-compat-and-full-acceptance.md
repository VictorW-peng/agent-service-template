# 06: 模板文档更新、宿主兼容核验与全量集成验收

Status: ready-for-agent

Blocked by: 05: 双轨子树挂载与三方合并升级引擎

## What to build

在完成所有结构、脚本、前端与子树升级改造的集成版本上，更新模板仓库面向开发者与业务团队的入口文档、开发指南、发布与迁移指引，实测白盒前端对话模块接入符合 `app-service-platform` 依赖基线的宿主前端并通过编译检查，最后运行完整离线 Python 测试、双端生命周期脚本验证与浏览器 E2E 验收，逐项回填规格验收清单与证据记录，为正式评审与合并到 `main` 做好准备。

## 依据与交付接口

- **规格依据**：[用户故事 1–16](../spec.md#user-stories) · [实现决策 1–6](../spec.md#implementation-decisions) · [验收清单 MS01–MS10](../spec.md#验收清单) · [Further Notes](../spec.md#further-notes)
- **设计依据**：[测试设计](../design.md#测试设计) · [待确认问题](../design.md#待确认问题)
- **交付边界**：本单仅在 `agent-service-template` 内完成集成验证与文档更新，不修改 `mcp-service-template`、`app-service-platform` 或平台主仓 `ai-agent-platform`（平台主仓文档与子模块指针留待本分支合入 `main` 后另行同步）。

## Acceptance criteria

- [ ] **文档与迁移说明同步**：更新模板仓库总览、根 `AGENTS.md`（更新新测试入口与目录说明）、业务开发指南（单仓挂载、宿主前端 4 处接入点、`/api/agent` 代理与 Bearer/Cookie 鉴权配置）、发布指南（三环境、双轨交付与单仓子目录发版）及旧版 `v0.1.x` 手工迁移指引，核对仓库内文档相对链接无断链。
- [ ] **MS09（宿主前端接入构建）**：在隔离临时副本中将白盒前端对话模块放入符合 `app-service-platform` 依赖基线的宿主前端目录（配置 `baseUrl`、`getAuthHeaders` 与 `resetChatIdentity`），验证 TypeScript 类型检查与生产构建通过且不引入第二套前端工程。
- [ ] **全量离线回归与双端验收**：在最终集成提交上执行完整离线 Python 测试（覆盖全部后端与脚本测试）、Windows 双端生命周期脚本实测（含 `install`/`verify`/`build`/`start`/`stop`/`restart`/`clean`）、测试宿主构建/契约测试/Playwright 浏览器全量回归；Linux Shell 与容器镜像专项按实际环境实测或按协作规范记录跳过/未执行原因。
- [ ] **MS01–MS10 验收汇总**：对照规格验收清单逐项记录验证版本、命令、结果与跳过原因，确保每项验收均有可追溯证据，并将工单与规格状态保持准确以提交 `/sdd-review modular-delivery-structure`。
