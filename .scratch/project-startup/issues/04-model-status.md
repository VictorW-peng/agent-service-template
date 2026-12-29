# 04 缺模型时保留登录与授权历史

Status: ready-for-agent

Blocked by: 01

依据[规格](../spec.md)和[设计](../design.md) F5，A07、A10。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [x] 在 local、test 通过公开健康、应用信息、登录管理、历史和运行入口验证缺模型状态。缺项与占位统一脱敏，发送、追问与重试在准入后返回约定的 503，无会话、运行、消息、模型或工具副作用。
- [ ] 以 Cookie 与 Bearer 分别验证未登录、撤权、无法复核、非本人历史、对象权限及换人优先处理。生产缺模型仍拒绝，配置完整但调用失败与真实回复分别记录。

## 验证记录

2026-12-28 先复现应用信息缺字段、模型占位和健康探针行为不符，修正后在 backend 按节点执行 test_preflight、test_runs 的 test_contract_and_missing_model、test_storage_startup 的 test_restart_without_model_keeps_history_and_respects_deletion、test_light_composition 的 test_no_model_keeps_login_and_management、test_admission_precedes_missing_model 和 test_local_conversation，共 41 例及 9 个子例通过。授权后缺模型不创建会话，已有历史可读、可删，Cookie、Bearer、换人、撤权与复核异常保持原语义。生产预检和直接启动拒绝缺项或明确占位。

自审补跑 test_access 的 test_no_model_still_checks_ownership_and_context 和 test_runs 的 test_model_failure_persisted_without_upstream_secrets 通过，覆盖非本人、对象撤权、专属 503 及配置齐全后上游失败脱敏。使用确定性模型测试正常回复。真实模型不在当前授权范围，A10 的真实回复另列待验。

02 自审的 test_imports 发现上述鉴权用例直接依赖框架配置。改用 support.runs 统一选择测试环境，重新执行 test_imports 和两种鉴权用例，7 例与 104 个子例通过。
