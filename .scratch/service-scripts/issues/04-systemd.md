# 04 systemd 源码部署

Status: done

**负责人**　systemd 实施代理

**What to build**　普通 Linux 服务器可独立安装运行、预检并切换版本。

**Blocked by**　02、03

**接口和验证**　见[设计](../design.md)第 04 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS05 源码包带齐原生部署文件，支持运行依赖与离线 wheels
- [x] SS06 预检和切换前复核不影响旧进程，服务管理器托管及失败保护

## 验证记录

本单验收范围是原生部署文件和命令契约。两轨实机、完整 wheels 安装和业务运行结果由 [06](06-acceptance.md) 单列。

- SS05　Windows 临时业务仓复用 `ImageRelease.source_project`，替换为本单实际部署文件后打标签 `agent/v1.0.0`。运行 `release.py --artifact source` 验证 `equipment-agent-1.0.0` 归档根的脚本和单元模板与源码逐字节相符。uv 0.9.26 按真实锁离线导出无开发组，未包含 pytest。对已有 Python 3.13 环境进行 `uv pip sync --dry-run`，解析 137 项，未改动环境。
- SS05　主代理在项目 dependencies 镜像内断网，使用已有 uv 缓存执行 `bash deploy.sh prepare`，`uv pip check` 确认 135 项兼容，成功导入 `agentscope.app.storage` 和 `asyncpg`。独立 wheels 目录只验证命令参数。
- SS05、SS06　从服务目录在 WSL CentOS 10 执行 `python3 -B -m unittest discover -s scripts/tests -p test_source_deploy.py -v`，测试应用 billing 1.2.3，9 项通过。以替身验证 uv 离线参数、拒绝覆盖和安装失败保护、运行账号与生效配置、清单不一致、配置变更后拒绝切换、脱敏、保护其他单元、启用与重启、错误服务不能通过探活。另将生成的单元用 GNU install 写至临时目录，`systemd-analyze verify` 通过。没有安装系统单元、切换真实服务或访问外部依赖。

### 2026-12-21 实机补验

CentOS Stream 10 的全新离线安装复现了仅允许 wheel 导致依赖解析失败的问题。当前锁内 `alibabacloud-endpoint-util`、`alibabacloud-tea`、`alibabacloud-tea-openapi`、`alibabacloud-tea-xml` 只有源码包。修复保留 `--offline --no-index --require-hashes`，允许用现场预置的构建工具安装这些依赖。补测先失败后通过，`python3.13 -B -m unittest scripts.tests.test_source_deploy` 10 项通过。实机结果见[工单 06](06-acceptance.md#linux-实机验收)。

## 操作约定

独立版本目录执行 `bash deploy.sh prepare [--wheels DIR]`。已有 .venv 或安装中断时换全新目录。使用 `bash deploy.sh check [--user USER]` 和 `bash deploy.sh activate [--user USER]`，部署员需有 sudo 权限或由管理员执行，默认服务账号 agent。使用受信制品和独立部署账号，运行账号只需能读取源码并执行解释器。系统提供 python3，准备阶段另需本机 Python 3.13 和 uv。

单元 `agent-<name>.service` 由 systemd 加载 `/etc/<name>/production.env`。现场预建 `/var/lib/<name>/workspace` 并授权运行账号。检查、启动、探活使用相同账号及环境，固定 production、工作区和禁用版本目录 dotenv。切换前显示旧目录，旧版本文件保留，探活失败提示查看单元日志，不自动回滚数据库。
