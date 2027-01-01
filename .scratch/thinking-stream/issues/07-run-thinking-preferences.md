# 07: 深度思考开关与用户偏好

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: [03 模型思考能力与参数配置](03-model-thinking-capability.md)

## 交付目标

用户可以为新提问和重新生成选择深度思考。选择跨会话保留，按用户、应用及 Agent 隔离。已经受理的运行不受后续切换影响，选择不扩大可公开范围。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 模型参数、能力与历史](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#模型参数能力与历史)、[设计第 5、6 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D02](../design-review.md#问题总览)。

复用 03 的能力声明和参数映射。前端只表达选择，后端负责严格校验并固定每次运行的选项。偏好存储方式由实施时按隔离要求确定。用模拟网关核对请求，真实部署验收交 08。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A10 先用可直接打开的 HTML 原型确认开关、跟随服务端和禁用提示，再做浏览器验证。支持切换的目标配置首次默认开启，未知默认值显示跟随服务端。旧服务缺能力信息或不支持时禁用并说明原因，不发送已有偏好。
- [x] A10 关闭后新建会话验证沿用偏好。切换用户先清空旧选择，确认身份后再加载。切换应用、Agent 及切回原身份时核对隔离与恢复。
- [x] A10 抓取新提问与重新生成请求，确认 thinking_enabled 只接受严格布尔值或缺省，显式 false 保留。拒绝 null、数字、字符串和原生模型参数。显式请求不支持能力时返回可识别错误且不创建运行。
- [x] A10 验证旧客户端空体重试可用。对已关闭思考的旧回答重新开启并再生成，使用当前选择及原问题和原业务上下文重新授权。拒绝重试查询参数、替换输入或输出类型，保留分支起点及写入幂等约束。
- [x] A03、A10 并发两次运行分别开启与关闭，发送后再次切换。核验各自回答、工具选择及续接均沿用受理值，其他生成参数和共享配置不变，自动压缩不带业务覆盖。关闭后公开工具步骤仍可见。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A10　原型与浏览器契约验证默认开启、未知时跟随服务端、旧端禁用、可见禁用提示和省略请求参数。
2. A10　`test_preference_survives_login_rotation_but_never_crosses_users_or_agents` 与浏览器切换验证不同身份和 Agent 隔离，同一身份重新登录、跨入口和新会话沿用原选择。另切换应用名再切回，偏好键按应用隔离并恢复。
3. A10　`test_per_run_option_and_retry` 及不支持能力的用例核对严格布尔、缺省、false、非法值和原生字段。浏览器抓取新提问与重新生成请求。
4. A10　旧客户端空体、切换后再生成与拒绝替换输入通过。重试分支、对象重授权和写入幂等复用既有运行、权限与确认回归。
5. A03、A10　`test_concurrent_choices_continue_across_tools` 在两次运行中分别捕获三次独立开关值。工具仍可见，`test_control_does_not_override_history_compression` 确认压缩请求保持独立。网关实际生效值待 08。
