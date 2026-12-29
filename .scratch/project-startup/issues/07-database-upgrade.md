# 07 专库首建、增量与独立迁移

Status: ready-for-agent

Blocked by: 06

依据[规格](../spec.md)和[设计](../design.md) S1–S3、F1、F2，A02–A05、A08、A09。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [ ] 受控确认后以开发账号及双身份独立命令分别从空库到三域和获准扩展，自动建 light_app、预留成员编号，逐对象授权。持锁复查、先库后域、提交后复读，验证新表及序列权限。同版重跑无重复步骤。
- [ ] 以真实并发、断连、异址同库、同名异库、未知依赖、同项目追加、提交前后中断证明 UUID 分配唯一、失败可恢复且历史不重放。运行身份可业务读写，不能修改历史、改表、重置序列或篡改审计。

## 验证记录

2026-12-28 从 db-migrate 未提供的失败用例起，按 tests/framework/test_startup_postgres.py 在获准独占 PostgreSQL 17.12 夹具逐项运行。每个写入场景使用不同空库，运行和迁移账号只在测试进程内读取，生产凭据文件读取使用内存替身。真实结果如下。

- test_migration_and_readonly_revalidation 三域首建、空成员表、序列预留 2、重跑和验证通过。test_production_separate_roles 以真实受限账号验证，缺迁移输入阻断。角色分离后可查询成员，实测禁止 DDL、改登记和版本、读删审计、重置序列。
- test_route_proof_with_peer_and_loopback_alias 同名错实例拒绝，本机一次性转发异址同库通过，两端锁已释放，转发及连接已关闭。
- test_incremental_concurrent_recovery 在事务内失败回滚，提交后绑定中断复用已登记身份。SDK 0004、框架 0009 和轻量 0002 并发升级只有一方执行，成员序列 40 未回退。另验九种结构、历史和登记异常及绑定冲突。
- test_first_claim_and_extension 双方并发首建取得相同库身份，追加 reports 独立修订并验证业务读写和原三域历史保留。离线 light_database、xinjing_database、application_only_entry、导入规则 24 例通过。物理断连、独立部署密钥文件隔离与真实应用混合库另列待验。

2026-12-29 test_disconnected_migration_then_two_prepares 在真实迁移事务中完成 DDL 后断开本方物理连接，确认绑定原样、整库登记不存在。随后两个独立 Python 子进程执行 prepare，返回一份 migrated 和一份 validated，均为 ready，数据库登记与绑定一致，三条流、首管和审计分别为 3、1、1。两进程及测试连接均已关闭。自审移除旧的未登记升级路径，原锁及多头测试迁往实际的整库锁和计划预检入口。
