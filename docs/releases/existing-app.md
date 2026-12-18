# 存量应用升级到独立业务域

先按[发布指南](README.md#首次升级到业务目录拆分版)单独采纳目录保护脚本，再执行整版升级。对照旧提交、升级报告和目标标签逐项适配。此时不要运行 `finish`。

- 保留 `application.json` 中的应用名、创建版本和当前基线，沿用原 `AGENT_PRINCIPAL_ID`、`AGENT_ID` 和 SDK 工作区卷。两项身份参数未设置时，都取应用名。改显示名用 `Branding.name`。
- 将原 `agent.py` 的提示词、启动时注册的工具和欢迎语分别移到 `backend/app/business/__init__.py` 的 `AgentData.system_prompt`、`BusinessApp.local_tools` 和 `Branding`。业务 API 通过 `BusinessApp.router` 挂在 `/api/business` 下，原有调用方同步换路径。
- 在 `frontend/src/business/App.tsx` 导出首页和 `chatOptions`，业务首页使用 `home: "/chat"`，保留 `/chat/<session_id>`。检查展示组件、资源地址、依赖声明、锁文件和部署配置，逐个处理共享文件冲突。
- 若模板修订头已是受支持的官方版本且没有私有对象，直接进行下文的升级验证。未声明业务域的应用仍只需 `agentscope` 和 `agent_app`。

## 已经有业务目录的应用

升级脚本不会改写业务入口或业务测试。原来在 `app/business/__init__.py` 直接定义的 `application` 可继续使用。若采用新版布局，把声明放在同目录的 `agent.py`，从包入口导出，提示词随包放在 `prompts/system.md`。不要只复制新版包入口。

| 旧项目的引用 | 升级选择 |
| --- | --- |
| `app.extensions`、AgentScope 原生 API | 保持原导入。历史修订中的 `app.db.errors.DatabaseStartupError` 也可保留。 |
| `app.agent`、`app.runs`、`app.store`、`app.tools` 和其他内部模块 | 通过 `BusinessApp`、`RunHooks`、`run_for` 和 `run.call_mcp` 扩展执行。读写业务表用 `run.transaction()` 或 `business_transaction(request)`。通过 `BusinessSchema` 声明独立修订，用 `python -m app.migrate` 升级。 |
| `../chat` | 原导出继续可用。新页面从 `../framework/chat` 导入组件、绑定与类型，从 `../framework/api` 导入 `request`。将直接引用内部组件、状态或 `run.ts` 的代码改用上述入口。 |
| 模板测试、共享夹具、示例函数 | 在业务目录维护自己的函数和测试辅助代码。使用 `app.main.create_app` 的注入参数或通过 HTTP 验证。后端业务测试包须含 `__init__.py`，前端业务测试用 `*.spec.ts`，避开契约专用文件名。 |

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
4. 原样归档旧私有修订到模板扫描目录之外。新代码的模板目录只含官方修订，业务目录在 `backend/app/business/db/versions/`，通过 `BusinessSchema` 声明。两个目录各有一个头，分别使用各自 schema 的 `alembic_version`。

## 升级验证和恢复

在 `backend/` 运行 `uv run --locked python -m app.migrate`，分别核对 SDK、模板和业务版本。模板 `0003_run_context` 回填重试链，记录副本数据量、回填时间和锁等待。若可见会话有断链、跨会话引用或环，先查明数据来源并修复。

- **修订执行失败**时本次迁移事务回滚。按错误中的域、目标修订和阶段核对版本及对象，修复后重跑。此前单独提交的衔接仍有效，不要重复移动表。
- **提交后运行权限校验失败**时版本已前移，服务不会就绪。按报错对象检查 schema 的 USAGE、版本表 SELECT、表的 CRUD 子集和取号权限。管理员补齐后重跑原命令，重复启动不会恢复已撤销的权限。
- **需要退回旧应用**时保持停写。若已提交变更与旧版不兼容，按演练过的逆向路径恢复，或从同一恢复点还原数据库、权限和工作区，再启动原镜像。开放写入后须先核对新增数据和外部业务结果，避免覆盖。

重复启动服务，打开原会话链接，对照 `GET /api/sessions/{sid}` 与 `GET /api/runs/{rid}` 核对原文、直接来源及原始运行。向 `POST /api/runs` 传入原 `session_id` 和新 `input`，检查回答接续原上下文，业务接口仍能读取旧报告。分别追加模板和业务修订时，核对另一侧版本保持不变。回归通过后在原升级分支暂存适配结果，执行 `python scripts/template.py finish`，确认清单只更新 `baseline`。
