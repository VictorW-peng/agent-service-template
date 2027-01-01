# 单账号 PostgreSQL 14+ 变更审阅

适用于空的 UTF8 专库以及已登记的 v2 工程。先核准 [目标样例](agent-target.example.json)，首次省略 database_id。项目、环境、域、实际库、实例和路由必须一致。已有后端时复用其登录与登记。双方预建应用域时参考[对端预留样例](agent-reserved.example.json)。不得把其中的构造值当作部署批准。

1. Infra 提供每应用每环境一个登录、CONNECT、缺域时的库 CREATE 以及目标域 USAGE 和 CREATE。仅预建应用域可归本登录、当前库所有者或 pg_database_owner，元数据、受管对象及工具历史归本登录。禁止实例管理权限和无关授权。常驻登录有改表能力，validate 约束服务行为，无法隔离同库其他域。
2. 停止写入，备份整个库及绑定并验证还原。核对 [元数据 SQL](project-meta.sql)、[结构](structure.json) 和[域修订 SQL](review.sql)。锁定的 SDK 从空或 0004_sops 到 0005_voice_profiles，框架从空、0009_tool_confirmation 或 0010_embedded_mcp_service 到 0011_native_thinking，轻量从空、light_0001 或 light_0002 到 light_0003。独立业务修订另审，依赖变更也要新增修订。
3. SQL 只供审阅，不含完整登记及工具历史操作。用同版本服务执行 db-inspect 和明确的 db-migrate。整库锁 (1095782476, 1) 先于内部锁，最长等待 15 秒。DDL 可能排他锁表。未绑定先保证目标目录能原子写回。重启已绑定的 auto 实例仍检查并执行增量。测试与生产默认 validate。disabled 不执行内置迁移。
4. 执行 db-validate 核对登记、对象、工具版本和权限。轻量另行 admin-init，使用库锁后取事务锁 (1095782476, 2)。核验登录、历史和业务。写回中断时按原批准重新 prepare。失败保持流量隔离，核查失败阶段、锁和实际目录，按已审恢复方案还原至独立重新核准的目标。禁止补版本、改权限、自动降级或接管旧库。
