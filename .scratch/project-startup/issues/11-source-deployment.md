# 11 生产源码启动与独立变更交付

Status: ready-for-agent

Blocked by: 08

依据[规格](../spec.md)和[设计](../design.md) M3、S1、S2、F2、F3，A04、A05、A11。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [ ] Linux 原生及托管重启覆盖 validate、显式 auto、独立迁移与撤出凭据。验证短任务与常驻 OS 身份、管道、进程环境和文件权限，绕过、历史结果重放、缺凭据或失败均阻止启动。
- [ ] 在独立源码包和离线安装中核对协议副本、修订、锁、命令与 DBA 区间 SQL。对照在线执行结果、首次及增量授权、备份回退、依赖版本与包体影响。

## 验证记录

2026-12-29 源码包用例首先复现缺 startup.json。修正后 scripts/tests/test_release.py 的 source 与 identity_and_resources 6 例通过。test_standalone_source_checks_offline_from_tag 以独立本地 Git 标签打包，归档 444494 字节，解包后用既有 Python 3.13 锁定依赖执行真实离线 check，核实 19 路径、短命令及协议材料。当前依赖含 AgentScope 2.0.12 的五个修订。未在 Linux 全新 wheels 环境重装。

从 PostgreSQL 17.12 独立空库回滚事务按 SDK、框架、轻量捕获 review.sql，按授权实现导出各起点 GRANT。另一次回滚事务逐条重放审阅 SQL（跳过占位授权），三域真实头、结构与批准清单相同，回滚后为空。实际角色的授权由 07 及 test_production_runtime_admission 覆盖，双登录身份从空库开通首管、默认只读、直接 auto 与旧路径拒绝、disabled 外管和显式验证通过。

scripts/tests/test_production_launch.py 的 13 例拒绝作用域漂移、重放和无目标结果。WSL CentOS10 本机 Docker 以缓存 python:3.13-slim、禁网络、只读文件系统、临时内存目录运行 scripts/tests/probe_launch.py。真实 Linux 双 UID、文件不可读、套接字与进程退出核对，服务及数据库结果用模拟进程，成功、失败、不同头、同 UID 拒绝、重启与重复交换共 5 组通过，容器自动清理。生产预检、安装和导入边界等 36 例通过。自审核对 root 启动器只用标准库，Web 不继承任务文件，凭据权限与撤出由部署者负责。未在实际 systemd 和正式 Linux 依赖下端到端启动，部署现场不得据此直接启用 auto。
