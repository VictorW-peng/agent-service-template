# 02　显式存储、TLS 与 SDK 恢复

Status: ready-for-agent

负责人：Agent 模板仓

Blocked by: 01

[规格](../spec.md) A4 · [设计](../design.md) S1、P2

## 交付行为与验收

- [x] 从应用入口验证分字段连接、五种 TLS、证书与非法值，缺项不得回退。
- [x] 验证独立 SQLite 重启和 SDK 持久化，轻量、生产和业务表禁止 SQLite。

## 验证记录

分字段、非法输入、五种 TLS 配置、证书加载、SDK 会话与 SQLite 强制中断恢复通过。TLS 为配置与驱动层，尚无专用证书服务器握手证据。

版本、方法和范围见[开发验证记录](../verification.md)，按工单 02 查阅。未执行的验收项保持待验。
