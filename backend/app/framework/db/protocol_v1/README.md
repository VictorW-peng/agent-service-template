# PostgreSQL 14+ 目标核验与 DBA 审阅

本目录包含平台 v1 的 [project_meta 定义](project-meta.sql) 和按修订核准的[结构清单](structure.json)。SQL 只能由服务在已批准的空目标上、持有整库锁并复查后执行。原库存在未登记的表、工具历史或其他对象时，应保留原库，先核查原版本与备份，单独评估接管。不得执行脚本补登记、手改版本或清库。

## 目标

仅使用 UTF8 主库。启动环境提供 PROJECT_ID、POSTGRESQL_DATABASE_URL 与 DATABASE_TARGET_FILE。目标文件是 UTF-8 JSON。format 为整数 1，project_id、environment、instance_id、database_name 来自装配和部署批准，database_id 来自已提交的库登记，首次受控批准可省略。dedicated 为布尔，domains 按实际组合列出 agentscope、agent_app、可选 light_app 和独立业务域。approved_routes 每项包含 host、port、server_addr、server_port、database_oid，端口和 OID 为整数。生产和远程目标由部署者核验服务器身份，使用受信 TLS 或受控代理映射。不得将批准文件、运行配置、迁移凭据或首管输入入库、随包或写入日志。克隆、恢复或地址切换后须重新核准目标。

## 结构清单

在独立一次性 PostgreSQL 17.12 空库的单个回滚事务内，以锁定依赖和仓内冻结修订顺序重放。对照 SDK、框架和轻量的真实版本目录，逐对象复核后随代码评审。不得从待升级数据库提取当前结构作为批准依据。结构数组按域、修订分组，行依次是对象类型、父对象、名称和定义。定义覆盖列顺序、类型、非空、默认、生成方式、排序规则、持久性、行安全、约束、索引、序列归属和函数体。结构相同的新修订可显式引用同一份结构。对象属主通过注册的登录角色单独核对。工具表及附属对象由服务核验，不放入 managed_object。

每个额外业务域在版本目录的同级提供 structure.json，按所支持起点到唯一目标的顺序声明。BusinessSchema.requires_framework 声明兼容的 agent_app 修订字符串元组。先以库内登记约束核验已安装版本，再以每条流的目标约束核验升级后的版本。其他服务和未升级的流沿用已登记约束。同版本禁止刷新依赖。仅改变兼容范围时也须新增一条业务修订，upgrade 可为空操作，并在 structure.json 中引用上一版结构。不得删除原依赖或改写已发布修订。保留原表、目录和工具历史，缺清单、无兼容范围依据或依赖冲突时先单独审查。应用负责其业务修订，禁止在修订里切换连接、提交事务、管理角色或对其他域执行写入。

## 迁移和授权顺序

1. 对备份进行独立恢复验证，核对目标路由与登记，停写并隔离流量。独立部署使用 `python -m app.migrate` 或 `bash service.sh db-migrate production`。该操作不启动 Web，不创建成员。运行账号使用原连接，生产迁移账号只通过本次进程的 DATABASE_MIGRATION_CREDENTIAL_FILE 提供。该受限 JSON 含 driver（postgresql+asyncpg）、host、port（整数）、database、username、password 和 ssl。缺项、额外字段、同身份或未批准的路由均阻断。迁移完成后撤除输入。
2. 两端分别只读预检，在两条固定会话上取得并交叉确认独立随机锁，释放后复查消失。先获取整库双整数会话锁 (1095782476,1)，再获取原 AgentDB1 事务锁。等待上限分别为 15 秒。连接变化或锁丢失时停止，核查真实登记后重试。
3. 同一事务内按 agentscope、agent_app、所选 light_app、扩展顺序执行，首次建域并执行整个修订图。支持已登记起点为 SDK 0004_sops 到 0005_voice_profiles、框架 0009_tool_confirmation 或 0010_embedded_mcp_service 到 0011_native_thinking、轻量 light_0001 或 light_0002 到 light_0003。更早存量须独立核准。light_0003 取得成员表排他锁，只将尚未让出保留编号的序列前移，已有较大值不回退。每个域已有同版历史仅复核。
4. 按 [权限声明](../permissions.py)、[轻量授权](../../../business/light/db/__init__.py)和扩展 grants 给独立运行角色最小授权。每个域只授 USAGE，工具表只授 SELECT。序列仅向声明列对应的实际序列授 USAGE。application_audit 只授 INSERT。运行身份不得拥有 DDL、重置序列、改登记或迁移历史的权限。迁移同一事务内比对实际结构与授权，提交后由运行连接复读，最后再写本机绑定。元数据域所有者与迁移登录不同须在追加域前由所有者使用 approve_domain 预授权。
5. 任何失败先隔离服务，检查是否已提交。失败前版本不明、存在 preparing 或未登记结构须停止并独立核查。事务回滚后可重试，提交后中断只补取已核定绑定。禁止重新执行已登记修订或以覆盖版本记录修复。需要回退时先验证旧版兼容性，否则恢复备份到新批准目标并重验。

## DBA 变更明细

[审阅 SQL](review.sql) 以 Python 3.13、AgentScope 2.0.12 和 uv.lock 中的 Alembic、SQLAlchemy、asyncpg 在独占 PostgreSQL 17.12 空库逐修订生成。按 Domain 和 Revision 选择区间，起点不含、终点包含。空库包含建域与基线。每个域只取对应起点的一组 Grants，review_runtime 是占位角色，空授权段表示没有增量。版本表增删仅说明 Alembic 实际动作，禁止手工执行。归属定义见 project-meta.sql，依次通过 approve_domain、begin_stream、finish_stream 记录实际角色、起止版本及结构清单。动态业务扩展须另附同口径的 SQL 和授权。

light_0003 的 RESTART 只在空成员表且下一个值为 1 时执行。现有成员必须含可用首管、正确绑定且下一个值高于已用最大值。所有动态数据条件以对应冻结修订和独立命令复核为准。审阅文件含空库实际执行分支，不能直接投产。授权与跨登录身份请在目标环境执行只读验证。

## Linux 源码部署

部署前用 Python 3.13 和 uv 在隔离目录执行 bash service.sh install production --wheels DIR。离线 wheels 须按锁备齐，含 SDK 的五个版本文件。默认使用 deploy/source/agent.service.in 和 validate。独立迁移完成后撤出迁移文件，再开通首管并启动。生产环境不允许向 Web 或安装脚本注入一次性文件。

需要 auto 时，先在部署环境演练托管隔离。仅支持 Linux，另需系统 Python 3.11+、root 控制的只读版本目录、两个不同的非特权账号及独立的运行工作区。参考 deploy/source/agent-auto.service.in，以系统 Python 的隔离模式运行 launch.py。启动器不导入业务代码。生产配置放在两个账号均只读的服务根 .env.production 中，显式选择 auto。受控目标和公钥对两端可读。首次绑定时仅迁移身份可写目标目录，绑定后收回写权限。准备 AGENT_MIGRATION_INPUT 指向独立迁移身份拥有的普通文件，权限 0400 或 0600，运行身份须不能读取。该指针仅供启动器校验路径及属主，迁移子进程单独得到 DATABASE_MIGRATION_CREDENTIAL_FILE。托管重启需要部署者提供当次可用文件，切回 validate 时卸载并撤销。

启动器以运行身份先做生产预检，再以迁移身份执行 db-migrate，校验本次私有 Unix 套接字的进程、身份、随机挑战、项目、目标、版本和实际修订，短进程成功退出后才以运行身份启动。Web 仅读复核，不能直接用 service.sh run production 绕过。首次缺首管时停下自动重启，按独立流程开通后重新托管启动。不得在共享可写源码、未核验权限或不支持进程身份核验的宿主上开启 auto。服务健康、信号和恢复须按部署环境单独演练。

## 隔离库回归

tests/framework/test_startup_postgres.py 仅按场景选择运行。测试程序通过专用 AGENT_STARTUP_TEST_DB 指向外部测试夹具，需 127.0.0.1 的独占临时库，文件名以 agt_ 开头，含 host、port、database、database_oid、migration 与 runtime 登录字段。每个写入场景使用独立全新空库，复用前只读检查，不要针对用户环境执行。跨实例用例另需同目录 peer 子目录下的同名专用夹具。只读测试和回滚故障注入不等于生产部署隔离、备份恢复或跨服务联验。

## 容器交付

开发使用独立的 .env.local.compose.local 或 .env.test.compose.local，按行写 KEY=value，不加包裹引号。Compose 需支持 env_file 的 raw 格式。只投递本服务所需的生效项。原生 .env.local 不会自动传入。APP_ENV 由编排指定。服务外部 PostgreSQL 使用容器可达的地址。桥接需可达且证书链受信的 HTTPS origin，缺少时补足地址或改为本机原生回环。保持 TLS 校验。芯境公钥按开关投递只读文件，XJ_PUBLIC_KEY_FILE 指向容器可读路径。

1. PostgreSQL 启动前先由部署方核准容器所见实例与路由，在组件 .startup 目录提供 local.json，首次可省略 database_id。设置 DATABASE_TARGET_FILE=.startup/local.json。不得在该目录放服务环境、迁移凭据、首管文件或他方私有配置。外部公钥可通过额外的单文件只读绑定提供。
2. 在组件根执行 `docker compose -f compose.yaml -f compose.prepare.yaml run --rm --no-deps app .venv/bin/python -m app.startup prepare local`。仅这个前台任务允许持久化本服务的目标绑定。需要首管时用受控终端。测试环境选择 APP_ENV=test 并相应修改文件名、参数和策略。
3. 所有选中服务准备完成后，使用 `docker compose -f compose.yaml up -d app`。常驻服务只读挂载绑定目录。不要用 run --volume 替换同一个只读目标，部分 Compose 版本会保留原权限。

生产将镜像和配套发布目录一起交付。deploy.sh prepare 装载并核对镜像。默认 validate 使用 check、activate，另需 AGENT_TARGET_DIR 指向该服务独立的只读目标目录，默认发布目录上一级的 .startup，容器路径为 /service/backend/.startup。独立 db-migrate 时使用同一镜像、compose.yaml 和 compose.prepare.yaml，提供受限的迁移文件单文件只读挂载和仅本次进程可见的 DATABASE_MIGRATION_CREDENTIAL_FILE。独立 admin-init 使用常规只读目标及运行角色，终端或一次性 FIRST_ADMIN_FILE 只能在这一步提供。两个任务均以 compose run --rm --no-deps --pull never 启动，退出后撤出输入。生产开发配置互不复用。

需要 auto 时先停用常规 activate 和自动重启策略。仅适用于受信 Linux 本机 rootful Docker、无 UID 重映射、专用系统管理器和只读部署包。托管入口为 `bash deploy.sh auto`，故障与重启都从这个入口重新开始。生产配置文件选择 auto，仅在启动器设置不同的非零 AGENT_RUNTIME_UID、AGENT_MIGRATION_UID 及 AGENT_MIGRATION_INPUT 指针，两端容器各用与 UID 同号的 GID。预置运行账号可写的独立工作卷，两个身份均可读运行配置和目标，只有迁移身份可写首次绑定及读取单独的 0400 或 0600 受限文件。首次批准可用 0640 和设置 setgid 的受控目录，目录属主为迁移身份、属组为运行组。绑定替换保留相同属组的读权限。随后收回迁移身份的目录写权限。目标目录和迁移凭据不可重叠。

启动器固定镜像 ID，前置检查、迁移、常驻分别使用本次创建的容器，仅迁移任务挂载独立凭据，只有常驻单元发布服务端口。通过本机进程身份、容器 ID、随机挑战及数据库复核完成交接。短任务或运行进程出错时先隔离流量，核查本次容器退出与秘密撤出，禁止重启旧容器。生产启用前必须在实际环境核验目录权限、容器 PID 映射、套接字、健康、失败清理和重启，未验证时使用默认 validate 与独立迁移。
