# 02 生产预检与就绪核对

Status: done

**负责人**　preflight 实施代理

**What to build**　提供独立于部署方式的应用检查，错误可定位且无机密。

**Blocked by**　None

**接口和验证**　见[设计](../design.md)第 02 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS06 有效配置通过，缺项、身份及版本错误拒绝，无外部副作用
- [x] SS06 健康检查核对实际监听及返回值，生产不退回 SQLite

## 验证记录

2026-12-21，Windows、Python 3.13、模板 0.2.0，离线业务夹具 fixture 1.2.3。运行 `backend/tests/framework/test_preflight.py` 及导入边界、监听参数、调试入口、生成参数、鉴权、存储启动关联节点，33 项通过，另有 7 个子测试通过。

- `app.serve --check` 使用测试访问策略与模拟凭据。禁止绑定和外连时有效配置通过，工作区无残留。环境、访问策略、模型、PostgreSQL 地址、工作区、监听与目标身份异常均拒绝，诊断未输出测试机密。
- 本机 HTTP 替身验证 `app.serve --check-health` 的自定义前缀、通配地址、显式覆盖、响应状态、应用、版本和模型配置。独立入口 `python -m app.framework.config.health` 复用同一探针，在禁用第三方包时核对清单。应用生命周期验证生产缺库拒绝、本地 SQLite 可用。

这里只验证应用行为。Linux 两种产物、切换前复核及实机连接按 04–06 分工记录。
