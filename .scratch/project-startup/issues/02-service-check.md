# 02 双端离线检查与配置声明

Status: ready-for-agent

Blocked by: 01

依据[规格](../spec.md)和[设计](../design.md) M2、M3，A01、A10、A11。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [ ] 从组件根读取 v1 声明，双端 check 对解释器、按锁安装、轻量、桥接、模型、芯境、目标和作用域给出一致判定。对项目 ID、服务 ID、示例及白名单做契约检查。
- [x] 私有文件、进程覆盖、空值、占位、协议错误与特殊字符往返分别核对。检查无网络、落盘或秘密输出，0、1、2 与 JSON 一致。后续各单只登记已实现动作，发布前核全。

## 验证记录

2026-12-28 Windows 使用 backend/.venv 的 Python 3.13 和 PowerShell 5.1。新增 check local 先复现返回 2，修正后 fast/test_startup_commands 全部 15 例通过，实际服务入口覆盖 SQLite、测试轻量尚未绑定、芯境缺项、桥接缺项、错误作用域和退出码。外层审计发现 urllib3 导入时会探测回环 IPv6，短进程加只读离线守卫，复核未产生写入、绑定、连接或子进程。URL 特殊字符、私有配置及示例项通过。fast/test_environment 因 Windows 子进程默认编码不一致发生一次诊断解码失败，统一 PYTHONUTF8 后原节点通过，未改监听逻辑。

使用初始化器 startup_contract.load 与 startup.schema.json 直接解析 backend/startup.json 通过。项目名称沿用 application.json，不覆盖显式 AGENT_ID，示例中没有可替换身份常量，identity 为空。受管文件清单按 S3 预留，03、07、08、10 补齐实现和交付核对。prepare 目前仅 SQLite 可完成，PostgreSQL 由 06–08 实现。Git Bash 的语法和错误参数码通过，未在 Linux 平台执行，后续同 11 复验。
