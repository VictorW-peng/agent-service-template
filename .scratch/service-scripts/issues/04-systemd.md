# 04 systemd 源码部署

Status: ready-for-agent

**负责人**　systemd 实施代理

**What to build**　普通 Linux 服务器可独立安装运行、预检并切换版本。

**Blocked by**　02、03

**接口和验证**　见[设计](../design.md)第 04 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [ ] SS05 源码包带齐原生部署文件，支持运行依赖与离线 wheels
- [ ] SS06 预检和切换前复核不影响旧进程，服务管理器托管及失败保护

## 验证记录

待实施验证。
