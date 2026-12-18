# 03: 环境变量选库与统一启动

Status: done

Blocked by: [01 SQLite 文件持久化与初始化](01-sqlite-file.md)、[02 SQLite 并发写入与事务安全](02-concurrent-writes.md)

## 交付目标

开发人员只填写模型配置就能启动默认助手。应用用同一条命令启动，只按环境变量选择存储。填写 `POSTGRESQL_DATABASE_URL` 后沿用已有数据库，连接或校验失败时明确报错，已有 SQLite 历史不受影响。

**协作约定**　整合工单 01 的文件适配器和工单 02 的事务行为。负责默认装配、驱动交付、启动说明及共用重启测试入口。向工单 04、05 提供相同的重启测试命令和隔离配置，两张工单可分别执行。独立迁移命令只负责已配置的 PostgreSQL 迁移。

**规格依据**　[用户故事 1、2、3、4、5、17](../spec.md#user-stories) · [验收 01、02、09](../spec.md#验收清单) · [统一入口与选库规则](../spec.md#统一入口与选库规则)

**设计依据**　[目标位置和依赖方向](../design.md#目标位置和依赖方向) · [调用契约](../design.md#调用契约) · [启动与关闭](../design.md#启动与关闭) · [实施与回退顺序](../design.md#实施与回退顺序) · [入口和隔离](../design.md#入口和隔离)

## 验收

- [x] 从空工作区按常规入口启动，不注入测试数据库。分别测试 `POSTGRESQL_DATABASE_URL` 未设置和设为空串。仅配置模型，首问返回 202 并最终完成，能查询会话、运行和事件，启动日志能定位本地文件。
- [x] 覆盖 PostgreSQL 连接与模板业务表声明的四种有无组合。进程环境变量优先于本地配置。声明模板业务表却未配置 PostgreSQL 时启动即报错，不创建本地库。
- [x] 只配置 `POSTGRESQL_DATABASE_URL`。验证同一个引擎执行迁移、权限校验并交付应用使用。非空非法值、连接不可用、迁移或权限校验失败均阻止启动，无凭据泄露、无静默换库，本地标记数据不变。
- [x] 本机与镜像分别固定启动命令和参数，仅改变环境变量验证选库。将现有 SQLite 驱动纳入运行依赖，更新锁文件。按镜像的非开发依赖安装方式验证两种配置可启动，保持单进程和已有卷布局，不新增数据库服务。
- [x] 常规启动复测工单 01 的异常文件保护及工单 02 的并发受理。验证恢复完成后才接收请求，关闭后资源释放，既有注入契约、健康检查和导入分层保持有效。
- [x] 重启测试移除选库参数和直接注入本地文件的逻辑。隔离开发机连接和本地配置，仅将显式提供的 `STORE_TEST_POSTGRESQL_URL` 映射为测试子进程的 `POSTGRESQL_DATABASE_URL`。两种存储使用相同的测试命令，记录实际数据库类型，未配置专用库时不报告 PostgreSQL 通过。
- [x] 更新本机、镜像、首次部署、业务接入和重启测试说明。写明只改环境变量、正式部署须提供 PostgreSQL、文件位置、备份重建和切换后历史独立。检查默认与自定义工作区的数据库及附属文件均不进入 Git 或镜像。

## 验证记录

2026-12-18，用户确认本机选库已通过人工验收。默认助手未配置 PostgreSQL 时使用 SQLite，填写 PostgreSQL 连接时使用 PostgreSQL。实际容器启动结果见下方 WSL 验证。

以下为原版本的验收证据。2026-12-18，基于 `013ecd2` 的工单 03 工作树，Python 3.13。在 `backend/` 执行：

```powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:PYTHONPATH='tests'
& ../../../../backend/.venv/Scripts/python.exe -B -m unittest framework.test_storage_startup framework.test_sqlite_concurrency.SQLiteConcurrencyTests framework.test_store_migrations framework.test_imports
uv lock --offline
uv export --offline --locked --no-dev --no-emit-project --no-hashes | Select-String 'aiosqlite'
git check-ignore .agent-workspace/.storage/agent.sqlite3 app/custom/.storage/agent.sqlite3 app/custom/.storage/agent.sqlite3-journal
& ../../../../backend/.venv/Scripts/python.exe -B tests/check_restart.py --help
```

- 25 项通过。常规入口在两种空配置下都能返回 202、完成运行并读回事件，关闭后能删除库文件。当时的八种配置均已覆盖，隔离子进程验证空串可覆盖配置文件。默认入口复测不兼容文件、并发 202/409、写锁超时和双会话交错。健康检查、导入分层通过。
- 非法连接、不同库和连接失败时未泄露凭据，原文件标记未变。迁移锁与权限单测通过。故障注入与重启结果见下文。
- 运行依赖导出包含 `aiosqlite==0.22.1`。Git 忽略检查三项命中。核对 Docker 构建上下文排除规则末尾覆盖默认与自定义目录，镜像仍为单进程且工作区卷不变。帮助已无选库参数。

### 集成验证

- 第 3 项，157cc14，在 backend 以 `python -B -` 运行 TestClient。创建有效本地库后，分别在 PostgreSQL 的 upgrade 和 verify 注入带模拟密码的异常。两次均终止启动，格式化异常未含密码，本地库逐字节不变。
- 第 4 项，157cc14，按 Dockerfile 用 `uv export --offline --locked --no-dev --no-emit-project --output-file <临时清单>`、`uv venv <临时环境>` 和 `uv pip sync --offline --require-hashes --python <临时解释器> <临时清单>` 安装。Windows 下 aiosqlite 0.22.1 加载成功。同一 TestClient 入口仅切换 `POSTGRESQL_DATABASE_URL`，SQLite 和 PostgreSQL 的 GET /api/sessions 均返回 200。本机缺少 Docker，容器启动待验。
- 第 5、6 项，157cc14，分别清空和指定 STORE_TEST_POSTGRESQL_URL，执行 `uv run --locked python tests/check_restart.py`。两库均核对实际方言，五个强退时点各连续重启两次通过。547733b 离线全量回归通过，覆盖原注入契约。

### WSL 容器验证 · 第 4 项通过

2026-12-18，`f2758f0`，WSL 2 CentOS10，Docker Engine 29.9.3，Compose v5.7.1。

- 从 `git archive f2758f0` 提取构建所需的已提交文件，在 WSL 临时目录使用原 Dockerfile 执行 `docker build --network=host --progress=plain -t sqlite-verify:f2758f0 .`。构建阶段使用宿主网络下载依赖，运行阶段使用 Compose 默认网络。镜像按锁文件安装非开发依赖，容器内确认 aiosqlite 0.22.1。
- 从仓库根目录执行 `docker compose --env-file /dev/null -p sqlite-verify-f2758f0 -f compose.yaml -f - up -d --no-build --force-recreate --wait --wait-timeout 100 app`。通过标准输入覆盖镜像标签、清空 env_file 和宿主端口映射，固定独立测试身份和工作区，禁用 Nacos。沿用镜像命令 `.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`、健康检查和工作区卷。
- 三次启动仅切换 POSTGRESQL_DATABASE_URL（空、获准的专用库连接、空），未使用第二个账号。日志依次确认 SQLite、PostgreSQL、SQLite。三次均健康，容器内 GET /api/health 和 GET /api/sessions 均返回 200。两次 SQLite 启动均只读核对 user_version=1 且 t_run 可查询，卷内 /service/workspace/.storage/agent.sqlite3 的 inode 和大小保持一致。
- 验证后执行同项目的 `down --volumes`，移除专用测试镜像和临时构建目录。未改本机 Docker 配置或原镜像。

### 单账号启动回归

2026-12-18，`f2758f0` 加单账号工作区改动。环境变量选库、非空非法连接、连接失败、迁移异常和权限校验异常均由后端回归覆盖。迁移、校验和运行只创建并共用一个 PostgreSQL 引擎，结束后释放。失败时异常信息不含模拟密码，本地文件标记不变。详细命令与结果见[工单 05](05-postgres-business.md#单账号回归)。

此轮未改 Dockerfile、Compose 和依赖。第 4 项容器证据沿用上方 `f2758f0` 的单账号场景，本轮未重建镜像。
