Status: in-progress
Blocked by: None

# 独立模板一键联调仓根入口与测试宿主配置

依据：[spec.md](../spec.md) · [design.md](../design.md)

负责人分工：
- 本工单负责：仓根 `dev.ps1` / `dev.sh`、`scripts/template_dev.py`、`scripts/release_template.py` 及发布测试、`test-host/.env.example` / `test-host/vite.config.ts`、`README.md` 及本目录规格、工单与离线隔离回归。
- 协调者负责：`backend/`（保持独立 `local` 默认 PostgreSQL 与显式 SQLite 规则、`backend/service.* update local`）、整合实启与 PR 全量验证。

## 验收清单

- [x] A1　仓根 `dev.ps1` 与 `dev.sh` 参数、环境护栏与只读帮助验证通过（Windows `dev.ps1` 全场景离线测试通过；WSL CentOS10 验证 `bash -n dev.sh` 与 `bash dev.sh` 只读帮助通过）。
- [x] A2　`update` / `start` / `restart` 委托后端、首次 `npm ci` 按锁安装、已有就绪 `local` 后端与受管 `test-host` 实例复用、失败不误停已有服务及配置变更阻断验证通过。
- [x] A3　`test-host/.env.example`、缺省自动生成、已有 `.env.local` 原样保留、Git 护栏与后端凭据零泄漏验证通过。
- [x] A4　`status` 只读退出码（0/3/1）、安全停止不触碰无关进程、端口占用拒启、陈旧与归属不匹配保护验证通过。
- [x] A5　`scripts/tests/test_release_template.py` 与 `test-host` 导入/TypeScript/Vite 回环与代理配置校验通过，业务派生目录未改动。
- [x] Windows 后端与测试宿主实机联调启停、PR 前完整离线回归，见[验证记录](../review.md)。
- [ ] Linux Python 3.13 与原生 Node 完整运行 `dev.sh`，当前 WSL 已覆盖帮助、进程组和脚本委托。

## Comments

2026-12-30，基于 `f13cc6e` 完成仓根一键联调入口与测试宿主配置及离线隔离回归：
- Windows：`python -I -B -X utf8 .scratch/template-dev-host/test_template_dev.py -v` 7 项全部通过（覆盖帮助/参数/环境护栏、`update` 不启服与锁变更重装、已有 `local` 后端复用与失败不误停、非 `local` 后端拒启保护、`test-host/.env.local` 自动生成与旧值保留、Git 护栏、凭据隔离、配置漂移 `restart`、安全停止保留无关 `node` 进程、端口占用、归属不匹配与陈旧记录、跨平台记录冲突与硬链接拒绝）。
- 前端与配置：`cd test-host && node scripts/check-imports.mjs && npx tsc --noEmit` 通过；Vite `resolveConfig` 验证 `host=127.0.0.1`、代理前缀 `/api/agent/` -> `http://127.0.0.1:<BROWSER_PORT>` 及非法 `BROWSER_PORT=0` 拒绝通过。
- WSL：`bash -n dev.sh` 与 `bash dev.sh` 只读帮助通过；当前 WSL 仅安装 Python 3.12.13 与 Windows Node 互操作，未运行 Linux Python 3.13 实机进程态回归。
- 模板发布测试：`uv run --locked --offline --no-sync --directory backend python -B -m pytest -q ../scripts/tests/test_release_template.py` 13 项全部通过（验证放行 `test-host/.env.example`、阻断 `test-host/.env.local` 与仓根交付布局）。未触碰 `backend/`、真实 `.env*`、数据库或现有用户运行服务。
