# 09 对话发送前提示与禁用

Status: done

Blocked by: 04、05

依据[规格](../spec.md)和[设计](../design.md) F5，A07、A10。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [x] 挂载模块四种入口从应用信息更新状态，缺模型或状态未知时拦截按钮、快捷键、推荐问题、自定义提交和重试。草稿、停止、获准历史、身份清理和状态恢复符合已核验原型。
- [x] 测试宿主回归覆盖同一身份更新、过时状态收到专属 503、权限错误、换人、撤权和恢复后发送。核心无新增宿主与样式依赖，仅 API 不引入界面。

## 验证记录

2026-12-28 从独立页读屏缺失的失败用例开始。test-host 使用 playwright.contract.config.ts 和 Chromium，contract.spec.ts 选择 checks model availability、failed run retries explicitly、welcome uses、viewer changes discard、object denial preserves、only the latest focus 共 9 例通过。四入口 390×860 验证缺项、非法布尔、焦点复核、草稿保留、Enter 和表单提交、推荐问题、专属 503 和撤权，既有运行场景验证禁重试、恢复后重试、停用模型仍可停止、换人与历史。仅模拟 API，未宣称实际模型可达。

自审核对能力变化不替换 viewer，使用同一数据源拦截标准与绑定回调。node scripts/check-imports.mjs 和 TypeScript --noEmit 通过，核心未引入界面或宿主。
