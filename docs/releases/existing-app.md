# 存量应用升级到独立业务域

> 本文仅适用于旧基线的历史迁移。v2 项目不接管存量，按[首次部署](../first-deployment.md)申请新专库。

## 从 v0.1.x 整仓布局手工迁移

`v0.2.0` 起，模板按子树交付。旧整仓布局无法使用 `upgrade` 跨越此版本。先在旧版环境完成或放弃挂起的升级，保存已上线提交、应用清单、模板基线、现场配置、镜像和可恢复的数据库与工作区备份。在隔离副本上演练以下步骤。

1. **初始化新挂载目录。** 在业务仓的迁移分支按[创建和升级业务应用](README.md#创建和升级业务应用)执行新版 `init`。保留原应用名，指定待发布的业务版本。单仓选空的 `agent/`，另建独立仓时选空仓根 `.`。按需在宿主前端内选择空模块目录。不要在旧仓根执行 `init --dir .`。
2. **核对身份。** 保留新生成的 `application.json` 和 `template.json`。新清单记录新布局的创建版本、基线及挂载路径，原清单仅供追溯。沿用原 `AGENT_PRINCIPAL_ID`、`AGENT_ID`、用户编号映射和持久工作区。两项身份参数留空时都使用应用名。只改显示名用 `Branding.name`。
3. **迁入业务定制。** 从旧版基线与业务提交的差异中找出定制，按下表迁移。框架修改逐项核对，依赖合入新 `pyproject.toml` 后重新锁定。避免把旧版脚本、模板声明或虚拟环境覆盖到新目录。
4. **验证并切换。** 按下文演练数据升级、身份隔离、宿主构建、历史链接及追问，再按[发布指南](README.md#发布应用)交付。切换前停写并做最终备份，保留回退入口。手工迁移没有待完成的 `upgrade`，验证后直接提交迁移结果，无需 `finish`。后续版本再按新基线升级。

| 旧版内容 | 新位置与适配 |
| --- | --- |
| `backend/app/business/`、`backend/tests/business/` | 相对后端服务根放到 `app/business/`、`tests/business/`。更早版本将原 `agent.py` 的提示词、工具和欢迎语分别迁入 `AgentData.system_prompt`、`BusinessApp.local_tools` 和 `Branding`。后端业务 API 通过 `BusinessApp.router` 挂在 `<前缀>/business`。 |
| `frontend/src/business/`、`frontend/public/business/`、业务页面测试 | 页面、静态资源及测试迁入宿主前端。业务工具渲染器迁入模块的 `renderers/`。宿主挂载 `ChatProvider` 和所需组件，完整页可用 `home="/chat"` 保留 `/chat/<session_id>`，配置深链回退到宿主首页。 |
| 根 `.env` 和相对路径 | 按[迁移旧配置](README.md#迁移旧配置)拆分，现场配置放在私有的 `.env.<环境>` 或由平台注入。`AGENT_WORKSPACE_DIR`、`AGENT_STATIC_MCP_FILE`、`AGENT_SKILLS_DIR` 的相对路径从后端服务根解析，逐一核对实际落点。 |
| 前端静态托管、双镜像和原 Compose | 页面与静态资源由宿主发布。移除独立前端服务及 `FRONTEND_IMAGE`、`FRONTEND_PORT`。后端交付源码包或单镜像 `<registry>/<应用名>:<版本>`。参考编排使用 `BACKEND_IMAGE` 和 `BACKEND_PORT`，保持原持久卷映射。 |
| 固定 `/api` 和旧代理 | 默认保持 `/api`。共用网关改为 `/api/agent` 时，同步配置 `AGENT_API_PREFIX`、宿主 `baseUrl`、调用方与探针。保留路径及鉴权信息，关闭 SSE 缓冲，检查流式首字、断线恢复和换人清理。 |

本次目录变更不改变数据库迁移链。若模板修订头已是受支持的官方版本且没有私有对象，可跳过私有修订衔接，适配业务引用后进行[升级验证和恢复](#升级验证和恢复)。未声明业务域的应用仍只需 `agentscope` 和 `agent_app`。

## 已经有业务目录的应用

新布局下后续的模板升级会跳过业务入口和业务测试。原来在 `app/business/__init__.py` 直接定义的 `application` 可继续使用。若采用新版布局，把声明放在同目录的 `agent.py`，从包入口导出，提示词随包放在 `prompts/system.md`。不要只复制新版包入口。

| 旧项目的引用 | 升级选择 |
| --- | --- |
| `app.extensions`、AgentScope 原生 API | 保持原导入。 |
| `app.db.errors.DatabaseStartupError` | 旧导入路径已移除。模板修订 `0003_run_context` 已改从 `app.framework.db.errors` 导入，修订号和迁移逻辑不变，已执行的修订无需重跑。若自定义修订仍引用旧路径，升级前须处理该依赖，否则 Alembic 无法加载修订。 |
| `app.agent`、`app.runs`、`app.store`、`app.tools` 和其他内部模块 | 通过 `BusinessApp`、`RunHooks`、`run_for` 和 `run.call_mcp` 扩展执行。读写业务表用 `run.transaction()` 或 `business_transaction(request)`。通过 `BusinessSchema` 声明独立修订，用 `python -m app.migrate` 升级。 |
| `../chat`、`../framework/chat`、`../framework/api` | 改从挂载模块的 [index.ts](../../frontend-module/index.ts) 导入组件、绑定、`createTransport` 和类型。业务接口使用宿主自己的请求封装。[退出或换人](../business-agent.md#登录退出与切换账号)时调用 `resetChatIdentity`。 |
| 模板测试、共享夹具、示例函数 | 在业务目录维护自己的函数和测试辅助代码。使用 `app.main.create_app` 的注入参数或通过 HTTP 验证。后端业务测试包须含 `__init__.py`，前端业务测试由宿主维护。 |

先运行后端离线测试和前端构建排查跨层引用，再执行浏览器回归。若受保护目录中有旧引用，依据检查输出的来源和目标逐处适配。下文的私有修订示例只在原版本环境执行。

## 先在副本演练私有修订衔接

暂停所有写入和自动重启，备份数据库、权限和工作区，保存原镜像、配置和已发布的完整修订目录。在隔离副本核实可恢复性，再安排正式窗口。记录以下查询的结果，并用旧代码核对从最后一个官方版本开始的每次升级和降级操作。

```sql
SELECT version_num FROM agentscope.alembic_version;
SELECT version_num FROM agent_app.alembic_version;
SELECT relname, relkind, relacl
FROM pg_class WHERE relnamespace = 'agent_app'::regnamespace;
```

逐表检查外键、视图、函数、触发器、索引、默认值、序列归属及引用旧表名的 SQL。按公开运行标识导出报告主键、内容和关联，记录行数、序列状态和运行身份的有效权限。若头未知、分叉或与备份不符，停止切换。

### 示例：单个私有修订只创建一张报告表

以下路径仅适用于已核实的旧历史 `0002_audit_defaults → legacy_report`。旧修订只创建 `agent_app.report15` 及其自有序列和索引，降级仅执行 `DROP TABLE IF EXISTS agent_app.report15`。业务表以 `run_id` 关联公开的 `t_run.run_no`。若降级还会删除其他对象、重写数据或要求旧表存在，需要单独设计并审查衔接步骤。不要改写已发布修订、直接修改版本表、用 stamp 跳过迁移或重建库。

1. 管理员准备独立业务 schema（例为 `reports`），`POSTGRESQL_DATABASE_URL` 中的应用账号需具备该 schema 的 USAGE、CREATE、移动旧表所需的所有权及声明的表、序列权限。新业务目录中的首条修订应验证接管的结构，空库则创建相同结构。发现不兼容对象时中止。后续修订只接业务头。
2. 在旧环境用应用账号，在同一连接和事务内执行以下衔接。示例接收 SQLAlchemy 同步连接，可通过异步连接的 `run_sync` 调用。迁移事务提交前还须核对下列数据，失败抛异常回滚。

```python
from alembic import command
from sqlalchemy import text
from app.db.migrations import MIGRATION_LOCK, migration_config


def bridge(conn):
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
    version = text("SELECT version_num FROM agent_app.alembic_version")
    if conn.scalars(version).all() != ["legacy_report"]:
        raise RuntimeError("unexpected legacy head")
    conn.execute(text("ALTER TABLE agent_app.report15 SET SCHEMA reports"))
    config = migration_config("agent_app")
    config.attributes["connection"] = conn
    command.downgrade(config, "0002_audit_defaults")
    if conn.scalars(version).all() != ["0002_audit_defaults"]:
        raise RuntimeError("unexpected template baseline")
```

3. 与备份逐行对照报告，确认关联没有新增缺失。用 `pg_get_serial_sequence('reports.report15', 'id')`、序列的 `last_value` 和 `is_called` 核对归属与取号状态。自有序列和索引随表移动，独立序列和硬编码引用要单独处理。检查迁移前后有效权限，已有对象的缺权由管理员修复。
4. 原样归档旧私有修订到模板扫描目录之外。新代码的模板目录只含官方修订，业务目录位于后端服务根下的 `app/business/db/versions/`，通过 `BusinessSchema` 声明。两个目录各有一个头，分别使用各自 schema 的 `alembic_version`。

## 升级验证和恢复

在后端服务根目录确认 `APP_ENV` 与 `POSTGRESQL_DATABASE_URL` 指向演练环境，运行 `uv run --locked python -m app.migrate`，分别核对 SDK、模板和业务版本。模板 `0003_run_context` 回填重试链，记录副本数据量、回填时间和锁等待。若可见会话有断链、跨会话引用或环，先查明数据来源并修复。

- **修订执行失败**时本次迁移事务回滚。按错误中的域、目标修订和阶段核对版本及对象，修复后重跑。此前单独提交的衔接仍有效，不要重复移动表。
- **提交后运行权限校验失败**时版本已前移，服务不会就绪。按报错对象检查 schema 的 USAGE、版本表 SELECT、表的 CRUD 子集和取号权限。管理员补齐后重跑原命令，重复启动不会恢复已撤销的权限。
- **需要退回旧应用**时保持停写。若已提交变更与旧版不兼容，按演练过的逆向路径恢复，或从同一恢复点还原数据库、权限和工作区，再启动原镜像。开放写入后须先核对新增数据和外部业务结果，避免覆盖。

以下示例使用默认 `/api` 前缀。重复启动服务，打开原会话链接，对照 `GET /api/sessions/{sid}` 与 `GET /api/runs/{rid}` 核对原文、直接来源及原始运行。向 `POST /api/runs` 传入原 `session_id` 和新 `input`，检查回答接续原上下文，业务接口仍能读取旧报告。分别追加模板和业务修订时，核对另一侧版本保持不变。使用两个正式用户验证列表、会话详情与订阅隔离。来自共享历史版本的应用还须核对[旧会话归属](../first-deployment.md#登录与历史升级)。
