# 评审记录

## 评审摘要

- 当前轮次　1 / 3（无额外授权轮次）
- 本次操作　首次评审
- 评审结论　正式评审通过（适用版本 `63aa64a`）
- 未解决阻塞项　0 项（待复验 0 项）
- 非阻塞建议　1 项（`R01`）
- 必要验收　7 / 7 通过（AC01–AC07 全部通过，无取消项、无失败项、无证据缺口）
- 下一步　结束评审。按 `AGENTS.md` 流程，向 `main` 创建 PR 前须在本地运行完整离线 Python 测试（`backend/` 下 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`）；合入 `main` 并验证后运行 `/doc-sync template-fetch-source` 同步现行文档并关闭规格。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P2 | 非阻塞建议 | `backend/scripts/template.py` 为 `add-frontend` 添加了 `--f` 显式别名（`add_argument("--frontend-dir", "--f", required=True)`）以保留引入 `--fetch-from` 前的 `argparse` 缩写行为，执行 `add-frontend --help` 时会公开展示未写入文档的双横线单字母选项 `--f`。 | 不影响任何功能与兼容性，仅令 `--help` 界面出现非常规双横线单字母别名（可选维持现状或后续在明确不承诺未文档化缩写时清理）。 | 人工查看 `python backend/scripts/template.py add-frontend --help`（不要求修复或复验）。 |

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标分支 `main`，共同祖先 `5e12289`（`5e1228912e80d674976d6cf1a4dc62a7bd6c541c`），实施分支 `codex/template-fetch-source`，实施提交 `63aa64a`（含 `2b3b861`、`63aa64a`）。已跟踪文件工作区干净（`git diff HEAD` 为空）；仅 `.scratch/template-fetch-source/` 为未跟踪规格目录（与 `docs/agents/issue-tracker.md` 约定一致）。改动文件共 4 个：`backend/scripts/template.py`、`backend/scripts/tests/test_lifecycle.py`、`docs/releases/README.md`、`docs/feature-catalog.md`。
- 检查范围与证据
  - **需求**：逐项对照 `.scratch/template-fetch-source/spec.md` 的 9 条用户故事、3 节实施决策与 Out of Scope。`init`、`add-frontend`、`upgrade` 均支持 `--fetch-from`，`finish` 与 `project-name` 及退出码／输出格式保持不变；省略 `--fetch-from` 时完全兼容既有行为；显式空／纯空白值在拉取和写盘前报错；本地相对路径在 `os.chdir` 切换至仓根前按调用方工作目录解析（含 Windows 盘符相对路径与 HTTPS／SCP 镜像地址区分）；权威 `repository` 与 `vX.Y.Z` 标签校验以及 `application.json["template"]` 不变式均保持严格。
  - **设计**：严格遵守 ADR 0021（前端保护区仍限于 `renderers/`，未扩大保护范围；`upgrade` 的 `.git/template-upgrade.json` 不持久化临时传输源）与 ADR 0022（`init` 不改写 `.env.example`、不生成私有环境文件）。`fetch_release` 与 `recorded_baseline` 统一由调用方显式传入 `fetch_from`，避免内部漏传导致静默回退；`git fetch` 保留 `--` 选项终止符；检索确认无其他模块调用被修改的内部函数签名。
  - **质量与回归**：评审方在 `backend/` 独立运行 `uv run --locked pytest -q scripts/tests/test_lifecycle.py`（对应版本 `63aa64a`），全部 22 项用例通过（耗时 68.42s），与实施方验收记录一致。
  - **验收与文档**：AC01–AC06 均由 `test_lifecycle.py` 命令行端到端用例在离线本地 Git 传输下完整覆盖并通过；AC07 核对 `docs/releases/README.md` 新增“从本地副本或内网镜像拉取”小节及 `docs/feature-catalog.md` 对应条目，独立校验两份文档共 51 条相对链接（33 + 18）及新增锚点 `#从本地副本或内网镜像拉取` 全部有效。
- 结论与依据　**正式评审通过**（适用版本 `63aa64a`）。无 P0/P1 阻塞项，AC01–AC07 全部有对应版本的通过证据；登记 1 条非阻塞 P2 建议 `R01`。
