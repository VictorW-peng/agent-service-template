# 03: 模型思考能力与参数配置

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: None (can start immediately)

## 交付目标

部署方按内网网关别名声明思考参数，应用能向调用方说明能否切换以及已知默认值。已有部署升级后保留原请求，历史压缩继续独立使用原有参数。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 模型参数、能力与历史](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#模型参数能力与历史)、[设计第 5 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D02、D03](../design-review.md#问题总览)。

向 07 提供应用信息中的 thinking_control、默认值解析和按声明映射布尔值的能力。只通过 LiteLLM 使用现有 OpenAI 兼容链路。声明与实际路由是否一致由 08 验证，不凭别名、URL 或单次响应推断。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A03 对比升级前后未配置和 none 模式的请求，确认无新增参数、原有业务扩展可用。检查应用信息只公开 supported 和 default_enabled，未知默认值为 null。
- [x] A03 分别模拟 chat_template_kwargs 下的 enable_thinking 和 thinking 两种声明。对比开启、关闭、省略及顶层 null 的实际 HTTP 载荷，后两者在无运行覆盖时由服务端决定。检查配置示例与启动读取一致。
- [x] A03 用未知声明、双开关、同名业务扩展冲突、非法类型、额外或受保护字段启动，确认指出配置路径且不请求模型。
- [x] A03 捕获回答、工具选择、续接与压缩请求。业务参数不进入自动压缩。模拟网关丢参、覆盖和 400/422 拒绝，确认 Agent 不删参重试，HTTP 成功不能单独证明开关生效。
- [x] A05 离线模拟 reasoning_content、reasoning、无推理、空串遮蔽、同值与冲突、同帧正文及工具参数分片。核对超时与解析一致。若需兼容双字段，统一规范化并去重。冲突或跨帧推理混入正文的路由不得开放，不靠页面删标签。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A03　`test_fixed_mode_preserves_existing_business_parameters`、`test_generation.py` 验证未配置与 none 不注入字段，保留原业务参数。能力对象仅含两项，默认值未知时为 null。
2. A03　`test_per_run_option_and_retry`、`test_follow_server_omits_template` 抓取两种模板的开、关、省略及顶层 null 请求。核对 `backend/.env.example`、配置清单和启动解析。
3. A03　`test_strict_template_parameter`、`test_unknown_or_conflicting_model_declaration_fails_at_startup` 及原有扩展校验覆盖未知声明、类型、双字段、冲突与保留项，启动阶段拒绝。
4. A03　`test_gateway_cannot_trigger_parameter_removal_or_automatic_fallback` 模拟丢参、覆盖、400 和 422，均只发一次。工具续接固定选择，自动压缩不带覆盖。
5. A05　`test_thinking.py`、`test_timeouts.py` 对照空主字段、同值、冲突、无推理、同帧正文及工具参数分片。拆开的标签若已在 content 中会随正文交付，反例证明必须在部署前剔除该路由，不可依赖关闭开关或页面过滤。真实路由核验留在 08。
