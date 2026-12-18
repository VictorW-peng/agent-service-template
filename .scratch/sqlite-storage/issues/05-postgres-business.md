# 05: PostgreSQL 回归与业务存储验证

Status: ready-for-agent

Blocked by: [03 环境变量选库与统一启动](03-environment-selection.md)

## 交付目标

已有 PostgreSQL 应用升级后继续使用原有迁移、权限和历史。业务团队可在同库独立维护业务表，也可自行接入外部数据源。切换 Agent 存储时，两边历史独立保留。

**协作约定**　复用工单 03 的启动和重启测试入口。负责 PostgreSQL、切换与业务接入用例及相关行为修复。真实联调仅使用已获准的专用测试库。缺少授权或可用实例时先完成可离线验证的部分，真实库验收保留未勾选。

**规格依据**　[用户故事 3、6、7、14、15、16、17、18](../spec.md#user-stories) · [验收 10、11、12](../spec.md#验收清单)

**设计依据**　[已确认范围与现状差异](../design.md#已确认范围与现状差异) · [启动与关闭](../design.md#启动与关闭) · [事务与并发](../design.md#事务与并发) · [内部约束与执行检查](../design.md#内部约束与执行检查)

## 验收

- [ ] 在获准测试库复测单账号及迁移与运行双账号，核对同库检查、迁移锁、各域修订历史和运行权限。独立迁移仍可用，缺少 PostgreSQL 配置时明确失败且不创建 SQLite 文件。
- [x] 用两个连接验证 PostgreSQL 写锁期间可读取已提交的快照和事件。复测提交回执丢失、删除与补读交错、进程重启后的会话历史和成功上下文。核对实际数据库类型并记录结果。
- [x] 固定应用启动命令、参数、工作区和身份。两项连接留空时在 SQLite 保存 A，填写运行连接并重启后在 PostgreSQL 看不到 A、可保存 B。清空两项并重启后可见 A、不可见 B。全程不复制、不删除两边数据。
- [x] 对声明模板业务表的应用，未配置 PostgreSQL 时启动即提示依赖。配置后验证同库独立业务 schema 的迁移、授权及业务读写，原有 Agent 运行数据仍可查询。
- [x] 对只接入外部业务系统的应用，通过可控业务接口完成查询。仅提供业务侧连接时 Agent 运行数据写入 SQLite，添加模板 PostgreSQL 连接后改写入 PostgreSQL。业务侧无需向模板注册第二套数据源。
- [x] 将上述可重复场景纳入回归测试，核对业务扩展接口不变、无新增 PostgreSQL 修订或跨库迁移。区分离线结果和专用库实测证据，不在记录中暴露凭据。

## 验证记录

2026-12-18，Windows，Python 使用主仓库 backend 虚拟环境，在工作树 backend 运行。禁用自动加载本机配置，仅从主仓库 .env 读取获准的运行连接并映射到 STORE_TEST_POSTGRESQL_URL。

- 离线，合并工单 04 后的 a139ba1，设 PYTHONPATH=tests，运行 `python -B -m unittest framework.test_storage_startup framework.test_business_database`。14 项执行成功，含 3 项 PostgreSQL 相关跳过。声明业务表且无连接时报错，外部设备路由可在 SQLite 下查询。
- 专用库，d589a48，`python -B -` 通过 unittest.main 运行 framework.test_storage_startup、framework.test_business_database、framework.test_store_postgres，16 项全部通过。含两连接下写锁期间读取快照和事件、提交回执丢失、删除与事件补读交错。用随机独立 schema 和最小业务修订验证版本、运行权限、提交后读回及原会话可见。测试后移除该 schema。未改业务扩展、生产修订或新增数据迁移。
- 切换另以 `python -B -c <固定测试脚本>` 启动四个独立进程，每次使用 app.main:app、同一临时工作区、身份及模型替身。仅改变运行连接，迁移连接保持为空。SQLite 写 A，PostgreSQL 对 A 返回 404 并写 B，SQLite 对 A 返回 200、B 返回 404，PostgreSQL 再次读取 B 返回 200。验收后才删除该脚本创建的 B。回归用例另以同一业务路由查询独立的设备库，两侧均返回 pump。
- 集成验证，157cc14，`uv run --locked python tests/check_restart.py` 在 SQLite 和专用 PostgreSQL 各通过 5 个强退窗口。单账号独立迁移、迁移锁等待后成功由集成方验证。未提供独立迁移账号，真实双账号授权、权限隔离仍待验，保留首项未勾选。

- 在 backend 执行 `python -m app.migrate`。013ecd2 在 PostgreSQL 15.17 用另一连接持有 AgentDB1 事务锁，pg_locks 可见迁移等待，释放后退出码 0。547733b 在隔离工作区移除连接后退出码 1，报 PostgreSQL runtime URL configuration failed，未创建 SQLite 文件。两次之间 PostgreSQL 迁移流程未改动。
