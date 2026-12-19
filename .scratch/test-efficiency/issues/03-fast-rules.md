# 03 · 快速单元组与用例分层

Status: done

**交付行为**　对生成参数校验做分层，保留应用拒绝错误配置和真实请求行为。组合导入规则及运行生命周期用例，提供可独立选择的快速组。

**Blocked by**　无，可立即开始

**实施归属**　impl-03。共享接口与其他工单的职责见[设计 §1–2、§6–7](../design.md)及[分工](../design.md#8-工单分工)。

## 验收

- [x] A02 给出单例、快速组、模块、跨模块选择方法，局部运行不执行无关集成场景。
- [x] A06 对照原有规则组合和错误脱敏，保留装配、模型请求与错误反馈的回归。给出迁移清单。

## 验证记录

2026-12-19 在 Windows 上验证 `ce2b923`。从 `backend/` 复用工单 01 锁定环境的 Python 3.13.9 和 pytest 9.2.0，设置 `PYTHON_DOTENV_DISABLED=1`、`PYTHONPATH=tests`。使用 `python -B -m pytest -p no:cacheprovider` 加下列参数。合并 01 后可用 `uv run --locked pytest` 加同一路径选择。

| 范围 | 参数 | 结果 |
| --- | --- | --- |
| 单例 | `-q tests/framework/fast/test_imports.py::ImportPolicy::test_dependency_matrix` | 1 项通过，20 个子测试 |
| 快速组 | `-v tests/framework/fast` | 17 项通过，57 个子测试。用 `pytest.main(["-p", "no:cacheprovider", "-v", "tests/framework/fast"])` 在返回后核对 `sys.modules`，未加载应用装配、业务入口、`support.runs` 或集成测试模块 |
| 生成参数模块 | `--collect-only -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py` | 单独收集 15 项，均在下一行执行通过 |
| 跨模块 | `-v tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py tests/framework/test_tool_boundary.py` | 19 项通过，40 个子测试，含工具授权 4 项 |

以上无跳过。加载集成用例时 Nacos SDK 报 1 条 Pydantic 配置弃用警告。全量与端到端计时由工单 04 统一执行。

## 迁移清单

- `framework.test_imports` 4 项和 `framework.test_runtime` 8 项移入 `framework.fast`，保留类名和方法名。静态检查仍扫描 `backend/app` 和 `backend/tests`，补充目录存在性检查及嵌套业务测试可用 `support`、不可引用框架用例的两个子场景。
- `GenerationTests.test_invalid_configuration` 的 26 组输入由 `fast/test_generation_rules.py` 通过 `resolve_generation` 验证。覆盖值与错误脱敏 10 组归入 `test_invalid_overrides`，受保护字段 12 组归入 `test_protected_extensions`，环境格式 3 组归入 `test_invalid_environment`，显式 null 仍拒绝非法默认值 1 组归入 `test_invalid_default_rejected_even_when_cancelled`。新增 `test_merge_overrides_and_cancel_defaults` 检查覆盖、取消、输出长度映射和嵌套参数替换。
- `test_generation.py` 保留原 10 个节点。上述启动用例保留非法嵌套值并核对字段路径和错误脱敏。其他 9 项仍检查端点切换与真实请求体、400/422 错误反馈、调试输出与开关、历史压缩、重启重试、惰性类型、对象字段与非法扩展声明。全量保留原场景，新增 5 个规则节点。
