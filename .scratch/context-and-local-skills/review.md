# 评审记录

## 评审摘要

- 当前轮次　3 / 3，未追加轮次。
- 本次操作　2026-12-20，核对上轮以来影响任务 06 的变更，含任务 05 集成及按意图发现对 C02 的调整。
- 评审结论　**正式评审通过**，适用于 `codex/context-and-local-skills` 的 `a2086e4` 中任务 06 的 MVP 范围。
- 未解决阻塞项　0 项，待复验 0 项。R01–R11 均已通过。
- 非阻塞建议　0 项。
- 必要验收　31 项规格验收和 6 项设计检查均有通过记录。C02 采用 [CD04 的更新证据](../capability-discovery/spec.md#实施与验证记录)，其余沿用前两轮及集成记录。
- 下一步　按用户要求在合入前关闭任务 06。合入主线和合入后的验证另行记录。

## 问题记录

下表中的路径相对任务 06 工作树。行号对应交付版本。验收依据见[规格](spec.md#验收清单)、[设计](design.md)及[八张工单](issues/)。

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P0 | 已通过 | B06、I03，设计 §2.3、§6.1、§6.4。回读结果已经送达时，[readback.py 第 363–370 行](../../backend/app/framework/agentscope/context/readback.py#L363) 只给派生回答附加来源，没有保留本次引用和范围。[retention.py 第 63–65 行](../../backend/app/framework/agentscope/context/retention.py#L63) 还会按来源、运行和作用域合并。后续只撤销该引用或页的许可，来源本身仍可用。 | 旧引用已从目录消失，含该页内容的派生回答仍被送入新业务请求或摘要请求。公开历史按原样可查符合约定，再次向模型提供已撤权的依据违反现行授权。 | 同一来源取两页后只撤销其中一页，分别用正常窗口和触发摘要的窗口追问。核对业务与摘要请求均不含受限标记，未撤权页仍可按权限读取，历史 GET 不变。覆盖重启和重试，在接入文档写明如何用 `ContextPolicy.authorize` 返回异步复核函数以及缺少它时的行为。 |
| R02 | P1 | 已通过 | A02、A05，设计 §6.2 第 5 步。[window.py 第 155–168 行](../../backend/app/framework/agentscope/context/window.py#L155) 比较摘要候选时还未加入首批引用、回读工具及提示。第 35–38 行在摘要提交后才记录可撤销位置，第 79–81 行即使放不下一条目录也强制插入。 | 原文可发，成功摘要后反而触发容量失败。实测预算 2,000，原输入 1,975，候选 1,814，加回最少一条目录和工具后 2,006。 | 用下文的有效摘要样本。比较包含工具、提示和必要目录的完整候选，验证无净收益时保留原输入，问题原文仅一次，未向端点发送超限请求。 |
| R03 | P1 | 已通过 | A05、A06，设计 §6.3。[history.py 第 95–105 行](../../backend/app/framework/agentscope/context/history.py#L95) 连摘要固定开销也放不下时没有批次，[window.py 第 141–149 行](../../backend/app/framework/agentscope/context/window.py#L141) 跳过该组，后备只处理终稿和工具。摘要格式无效且输入超限时则提前抛错，连可卸载的工具结果也没处理。 | 两种情况下必要信息均能容纳，短追问分别以窗口不足和回答未完整结束失败。 | 分别验证旧助手长正文可按引用取回，以及摘要格式无效时保留原历史并卸载本次大结果。原工具只调用一次。真实拒绝、超时和停止仍按各自终态处理。 |
| R04 | P1 | 已通过 | A03、B05，设计 §6.2 第 4–5 步、§6.4。[window.py 第 40–53 行](../../backend/app/framework/agentscope/context/window.py#L40) 把同批大小结果全部卸载，第 63–65 行仅取最近几条目录。[readback.py 第 324–325 行](../../backend/app/framework/agentscope/context/readback.py#L324) 的占位没有关联引用。 | 三个结果都只剩“已卸载”，模型却只能看到末两项的引用。首个大结果在最需要核对时无法定位。同名并发调用也缺少结果与引用的对应关系。 | 并发调用同一工具三次，返回一大两小。逐个检查本次每个调用有完整结果或可对应且能读取的引用。优先保留占用更少的小结果，确认无需重做工具。 |
| R05 | P1 | 已通过 | B02，设计 §2.2、§4.1。[retention.py 第 42–45 行](../../backend/app/framework/agentscope/context/retention.py#L42) 用任意文本的开头判断终稿是否在场。真实对象被[单独卸载](../../backend/app/framework/agentscope/context/readback.py#L202)后，若同一回复的普通正文也以“上一轮结构化结果：”开头，[第 263 行](../../backend/app/framework/agentscope/context/retention.py#L263) 仍判定已覆盖。 | 明确要求精确保留的字段从追问输入中消失。仅改普通正文前缀就能改变结果。 | 同时交付同前缀正文和大对象，声明保留 `/id`。按真实交付块身份判断是否已覆盖。在卸载前后、再追问及摘要后均核对原值恰好一次，普通正文仍在。 |
| R06 | P1 | 已通过 | B05，设计 §2.2、§6.4 第 1 步。[retention.py 第 289–292 行](../../backend/app/framework/agentscope/context/retention.py#L289) 为终稿提取字段却未记录唯一的 `Keep.each` 路径。[readback.py 第 33–53 行](../../backend/app/framework/agentscope/context/readback.py#L33) 在多数组或嵌套数组时无法按声明拆分。 | 含 `rows` 和 `notes` 的报告只生成总数为 1 的整对象引用。请求 `rows` 第二行得到 `unavailable`，无法只核对指定记录。 | 给终稿声明 `each="/rows"`，另放独立数组，再覆盖嵌套路径。分别触发摘要卸载和超大对象直接卸载，验证目录的路径、条数及第二行回读，不能携带兄弟字段。 |
| R07 | P1 | 已通过 | C02，规格决策 5、ADR 0018、设计 §6.2 第 2–3 步。[readback.py 第 320–321 行](../../backend/app/framework/agentscope/context/readback.py#L320) 及第 361–362 行把已送达一次的内部阅读对直接移除，[window.py 第 34 行](../../backend/app/framework/agentscope/context/window.py#L34) 在计量前就应用这条规则。 | 首次选择仅返回 `SKILL.md` 符合约定。问题发生在同次运行继续查资料时，即使远低于阈值，模型也无法同时看到主说明、规则与计算结果。 | 默认 1M 窗口下依次选择包、查参考文件、调业务工具。核对后续请求同时保有本轮所需的说明和资料。再用小窗验证可整对移出和按需重读，追问、重试、公开事件及摘要仍不带入旧阅读副本。 |
| R08 | P1 | 已通过 | D02，设计 §7.3 第 1 条。[package.py 第 74–83 行](../../backend/app/framework/agentscope/skills/package.py#L74) 只核对根对象字面声明，[schema.py 第 6–23 行](../../backend/app/framework/tools/schema.py#L6) 按声明方言编译。Draft 7 的根级本地引用使同级封闭约束失效。 | 声明看起来禁止额外字段，实际验证器接受未声明参数。[runner.py 第 43–57 行](../../backend/app/framework/agentscope/skills/runner.py#L43) 随后进入执行流程。 | 制包与运行前分别验证不同方言的本地引用，要求有效约束确实封闭。无效声明或额外参数应在执行前被拒绝，启动次数为零，合法脚本仍可用。 |
| R09 | P1 | 已通过 | 工单 02 交付内容、E01，设计 §8.1 第 1 条。[package_skill.py 第 20–36 行](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/package_skill.py#L20) 未检查普通文件的硬链接数，第 92 行按内容复制。[现场快照](../../backend/app/framework/agentscope/skills/files.py#L16) 则明确拒绝多链接文件。 | 源目录中关联包外文件的硬链接会被制成独立副本，包外内容进入交付物，现场已无法识别原链接。 | 对同一临时样本分别走源目录检查和现场快照。制包应在复制前拒绝，非零退出且不产生交付目录，不影响原包。保留正常文件、符号链接和重解析点回归。 |
| R10 | P1 | 已通过 | E03、E05，设计 §8.1 第 4 条、§8.2 第 3 条。[package.py 第 122–137 行](../../backend/app/framework/agentscope/skills/package.py#L122) 仅检查现场 `RECORD` 仍列出的文件，第 169–188 行的生成清单没有独立的必需文件依据。 | 私有模块缺失且现场文件清单也残缺时，校验仍可成功。[子进程导入路径](../../backend/app/framework/agentscope/skills/bootstrap_script.py#L14) 会让后端同名库补位，可能使用错误版本计算。 | 以制包时的完整文件集合为依据。分别模拟只缺模块、模块与文件记录同时缺失，并让后端有同名库。两者都应在启动前报告包不完整，其他包可用，整包回退后恢复。 |
| R11 | P1 | 已通过 | E01，设计 §8.1 第 3 条。[package.py 第 103–119 行](../../backend/app/framework/agentscope/skills/package.py#L103) 在安装前只检查直接声明。第 206–224 行先允许 pip 解析安装，之后才在第 150–163 行检查传递依赖的来源。 | 联网制包使用允许直接引用的私有索引时，解析器可在检查前尝试从批准源之外取传递依赖。事后拒绝交付无法满足取包范围约定。离线 wheel 仓库模式由容器禁网。 | 在受控解析器或隔离测试环境中记录取包目标。普通传递依赖应能制包，越出批准范围时应在下载前失败，外部取包请求为零，未发布残包。 |

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标 `main` 和共同祖先均为 `5318624`。任务 04 已在基线中。评审从 `60e4a8e` 的任务设计、`333a810` 起的实施提交到集成修复 `f0db13a`，交付头 `422f8b2` 仅更新规格和设计的验收记录。评审前 `git status --short --untracked-files=all`、`git diff HEAD` 均为空，无既有正式评审记录。
- 检查范围与证据　按 `git diff main...HEAD` 检查 90 个文件，核对规格、设计、工单 01–08、ADR 0009、0012–0018 以及任务 04 的交付边界。追踪创建、重试、最终模型请求、工具调用、回调、成功提交、片段恢复与清理，另查统一制包、运行副本、依赖选择和现场切换。没有调整已确认的 MVP 边界。
- 结论与依据　**评审未通过**。R01 涉及撤权后的模型输入，R02–R07 涉及可用性及证据完整性，R08–R11 涉及脚本参数和交付范围。均未收到风险接受决定。

#### 验收核对

以下按唯一编号统计。同一项出现多个问题只计一次。原勾选保留作实施记录，“需复验”表示原有通过样本不足以支持该项整体通过。

| 工单及证据 | 本轮仍认可 | 需复验 | 依据 |
|---|---|---|---|
| [01 窗口与摘要](issues/01-model-window-and-summary.md#验证记录) | A01、A04、B01、I02 | A02、A06 | R02、R03 |
| [02 离线制包](issues/02-offline-skill-package.md#验证记录) | — | E01 | R09、R11 |
| [03 事实与重试](issues/03-retained-facts-and-retry.md#验证记录) | B03、B04 | B02 | R05 |
| [04 卸载与回读](issues/04-authorized-context-readback.md#验证记录) | B07、I04 | A05、B05、B06 | R01–R04、R06 |
| [05 挂载与阅读](issues/05-local-skill-reading.md#验证记录) | C01、C03、C04、C06 | C02 | R07 |
| [06 脚本与回执](issues/06-trusted-script-receipts.md#验证记录) | D01、D03、D04、D05、I01、I05 | D02、I03 | R01、R08 |
| [07 部署与回退](issues/07-offline-deployment-and-rollback.md#验证记录) | C05、E02、E04、I06 | E03、E05 | R10 |
| [08 长会话与双库](issues/08-long-session-and-restart.md#验证记录) | B08、B09 | A03 | R04 |

#### 本轮复核方法与结果

在 Windows、Python 3.13、AgentScope 2.0.12 的任务工作树 `backend/` 中运行。使用既有虚拟环境，设置 `PYTHONDONTWRITEBYTECODE=1`。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q --tb=short -x tests/framework/test_context_retention.py tests/framework/test_context_readback.py tests/framework/test_context_window.py tests/framework/test_long_session.py tests/framework/test_local_skills.py tests/framework/test_skill_scripts.py ../scripts/tests/package_skill_test.py
```

- 首次不带 `-x`，将临时根放入深层工作树路径，出现文件路径找不到、运行失败等错误，63 项失败、39 项通过、1 项跳过。只复跑首个失败在同路径仍失败。将 `TEMP`、`TMP` 改到系统临时目录下本轮专用短路径，代码不变，以上命令 **102 项通过、1 项跳过**。跳过项为 Windows 无权创建符号链接，整组另有 1 条 Nacos 依赖弃用警告。工单 02 有 Linux 符号链接证据，硬链接问题见 R09。已清理本次两处测试目录。
- 另在 `backend/` 设置 `PYTHONPATH=tests`，用 `.\.venv\Scripts\python.exe -B -` 运行临时验证。沿用 `conftest` 隔离配置、`with_model`、`ask`、`model_stream` 和 SQLite，记录实际请求。下表给出复验参数。这些样本尚未加入仓库回归集。
- `git diff --check main...HEAD` 通过。复用[集成自审与验收](spec.md#集成自审与验收)的全量离线结果、两种数据库的量测重启和 Compose 复验，以及工单 02、07、08 的阶段专项。本次未另启真实数据库、容器或外部下载，未重跑全量或评估真实模型摘要语义。R11 来自代码顺序与本机 pip 25.3 解析规则的静态核对，未声称现场发生过外部下载。

| 编号 | 本轮实际观察 |
|---|---|
| R01 | 在同一对象回读第 2 行，回答带有该行标记。只撤销该引用后，普通追问已无原目录项，仍带有回答标记。将旧回答再附 18,500 字符并用 8,000 窗口、1,000 预留、0.6 触发比例追问，捕获的摘要请求仍含该标记。 |
| R02 | 窗口 2,500，预留 500，触发比例 0.8。旧答 1,062 个 ASCII 字符，追问 5,050 字符，默认摘要五字段各 130 字符。记录 `EnvironmentModel.request_tokens` 原值和候选值，最终容量拒绝，见上表。 |
| R03 | 大窗口写入短问和 4,108 字符旧答，切换窗口 1,300、预留 500。短追问在端点调用前失败，新会话同问成功。另用窗口 7,000、预留 1,000，旧答 3,012 字符，工具返回 21,010 字符，单工具上限 8,000 token。摘要返回普通文本时运行失败，工具执行一次，无后续业务请求。 |
| R04 | 窗口 1,250，预留 500。三次同名调用分别返回 2,410、26、26 字符，均变成占位，目录只列两条 26 字符的结果。将输入预算从 750 调至 800 后目录才列全。 |
| R05 | 正文“上一轮结构化结果：待复核”，终稿含 `id` 和 4,800 字符的 `detail`。切换到 800 token 输入预算后有引用、无必保编号。对照组只改正文前缀，编号正常出现。 |
| R06 | 终稿两行，首行含 31,000 字符，另设 `notes` 数组和 `Keep(each="/rows", fields=("/id",), scope="session")`。切到 7,000 token 输入预算后，终稿目录路径为空、总数为 1，取第 2 行不可用。 |
| R07 | 默认窗口依次请求选择、参考文件、计算、答复。逐次查看请求，先只看到索引，再分别只看到主说明、参考资料和计算值，未触发压缩。 |
| R08–R11 | 直接调用 `script_validator` 观察到未声明字段通过。比较制包 `check_entry` 与现场 `inspect_path` 对同一多链接普通文件的处理，结果分别为通过与拒绝。用临时分发包验证缺少模块和对应文件记录时 `verify_package` 通过，按子进程顺序查找同名模块落到后端库。批准源检查限静态分析。 |

<!-- 后续按时间追加。实施方按编号写修复版本、验证结果和待复验状态。设计方写复验结果和结论。证据核对与人工决策保留当前轮次，记录适用版本、决定及范围。 -->

### 第 1 轮 · 实施方修复交接（2026-12-20）

本轮修复基于 `422f8b2`。上下文和阅读修复为 `9e71d26`，制包和脚本修复为 `08642a1`，自审补充修复为 `f8c0ab1`。下表各项均待设计方复验。此前 24 项认可、13 项需复验的划分及首次评审结论保持不变。

| 编号 | 修复版本 | 修复与验证结果 |
|---|---|---|
| R01 | `9e71d26`、`f8c0ab1` | 在回答、摘要、精确字段和派生工具引用中保留原引用、范围及其授权来源，去重时区分页。见 [来源回归](../../backend/tests/framework/test_context_provenance.py)。两页分别授权后撤一页、撤整条引用、取消复核函数，普通追问和小窗重试均不再发送受限依据。重启后获准页仍可取，已交付 GET 不变。派生工具再卸载的引用也受原页授权约束。[接入说明](../../docs/business-agent.md)已补充。 |
| R02 | `9e71d26`、`f8c0ab1` | 按实际工具、系统提示和最少目录计量，候选没有收益时撤销暂存引用。见 [完整请求回归](../../backend/tests/framework/test_complete_budget.py)。2,500 窗口、500 预留、0.8 比例下，五字段各 130 字符的有效摘要没有净收益，保留原答，问题仅一次，无超限发送。 |
| R03 | `9e71d26`、`f8c0ab1` | 摘要放不下时按整块卸载旧答。1,300 窗口和 500 预留下，4,108 字符旧答可按引用取回，读过 Skill 后的已交付正文同样可取，未带入内部资料。摘要格式无效时保留历史，卸载新结果，工具只执行一次。原有拒绝、超时、停止回归通过。 |
| R04 | `9e71d26`、`f8c0ab1` | 工具结果按占用排序试算，允许同批结果分摊首次回读开销。750 输入预算下，2,410、26、26 字符组合仅移出大结果，两个小结果保留。三条各 600 字符组合也能完成，逐项核对完整内容或调用对应的引用，实测回读，原调用各一次。占位不把引用写入后续快照。 |
| R05 | `9e71d26` | 按 SDK 消息和终稿文本块标识确认覆盖范围。正文与交付对象同前缀且正文也是合法 JSON，直接卸载前后及再次追问编号恰好一次。另用摘要路径核对必保字段。 |
| R06 | `9e71d26` | 工具和终稿共用适用的唯一 each 路径。顶层及嵌套 rows 与 notes 共存，摘要和直接卸载四种组合均按两条建引用，读取第二条不带兄弟字段。 |
| R07 | `9e71d26` | [本地阅读回归](../../backend/tests/framework/test_local_skills.py)核对默认窗口下主说明、参考页和计算结果共存。小窗只整对移出已送达阅读，保留业务调用，重读仍是原副本。公开事件和后续运行不携带阅读副本。 |
| R08 | `08642a1` | [制包测试](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/package_skill_test.py)覆盖五种 JSON Schema 方言。旧方言下根引用会覆盖封闭约束，制包和运行均拒绝。新方言合法参数通过，额外参数拒绝。运行前拒绝用启动标记核对。 |
| R09 | `08642a1` | 同一硬链接样本在源目录和现场快照检查均被拒绝，CLI 非零退出，无新交付目录且原文件不变。覆盖重解析点和 Linux 符号链接。 |
| R10 | `08642a1` | [脚本测试](../../backend/tests/framework/test_skill_scripts.py)以制包时独立文件清单核对现场 vendor。仅缺模块、同时缺模块和 RECORD 条目都在启动前拒绝，不借用后端 idna。其他包可执行，整包回退恢复。 |
| R11 | `08642a1` | [镜像制包测试](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/skill_delivery.py)在断网容器内启动双端口受控索引，真实 pip 正常解析传递依赖。直接引用、外部文件链接和跨源重定向均在下载前拒绝，未批准端口收到零次请求，无残包。 |

#### 验证环境与命令

- Windows，Python 3.13，AgentScope 2.0.12。在 `backend/` 设置 `PYTHONDONTWRITEBYTECODE=1`，使用系统临时目录。最初四个预算反例均复现失败。补测三条中等结果、读取后长答及派生工具撤权也先复现，再修复通过。
- WSL CentOS10，目标后端基础镜像按 BuildKit 缓存固定 Dockerfile 的 FROM。以 `cls-review:local` 叠加本轮后端源码。制包专项在项目根目录执行 `SKILL_TEST_IMAGE=cls811-check:local python3 -B -m unittest discover -s scripts/tests -p skill_delivery.py -v`，6 项通过，未启用外部索引下载 1 项。制包与脚本代码自 `08642a1` 后未变。
- 兼容性见[制包说明](../../docs/package-skill.md)。有私有依赖的旧包及回退包都要重制。跨域文件托管使用获准同源镜像或离线 wheel 仓库，升级基础镜像或 pip 时需复跑来源专项。评审前开发快照未记录的历史页范围无法追溯，新测试从带页来源的成功起点恢复。

- 最终版本 `f8c0ab1` 在 `backend/` 执行 `uv run --locked pytest -q --tb=short --show-capture=no -n 4 --dist worksteal --durations=15 -p no:cacheprovider`，591 项及 314 个子用例通过，8 项跳过，4 条 Nacos 依赖弃用警告。跳过的是 6 项 PostgreSQL 专项、Windows 符号链接用例（Linux 已验）和镜像发布用例。本轮未改动数据库结构，沿用工单 08 的 PostgreSQL 阶段证据，未重新连接该库。未评估真实模型摘要质量。
- 在同一版本的 `backend/` 设置 `PYTHONPATH=tests`，不设置专用库变量，分别执行 `uv run --locked python tests/check_restart.py --window measurement` 和 `uv run --locked python tests/check_restart.py --window measurement-pending`。SQLite 两项均通过，包括第二次重启。
- 在 WSL 项目根目录用同版后端源码和配套前端执行 `SKILL_TEST_IMAGE=cls-review-final:local SKILL_TEST_WEB=cls-review-web:local python3 -B -m unittest discover -s scripts/tests -p skill_deployment.py -v`，Compose 专项 1 项通过，已清理测试容器、卷、网络和本轮临时镜像。未推送。
- `git diff --check 422f8b2...f8c0ab1` 通过。以上为实施方修复证据，未代替设计方复验。

### 第 2 轮 · 增量复审（2026-12-20）

- 比较基准与交付版本　保留目标 `main` 和共同祖先 `5318624`。以第 1 轮交付 `422f8b2` 为复审基准，核对 `git diff 422f8b2 f8c0ab1` 中 `9e71d26`、`08642a1`、`f8c0ab1` 三个修复提交。复审前 `git diff HEAD` 为空，未跟踪文件只有包含实施方交接的本记录。规格、设计、工单及已确认的范围未变。
- 检查范围与证据　按用户要求限于 R01–R11 和对应 13 项验收。复核修复差异及交接证据，运行相应的 25 个离线回归用例。第 1 轮其余 24 项继续有效。
- 结论与依据　**正式评审通过**。R01–R11 全部已通过，无未解决阻塞项或待补的必要验收证据。

| 问题 | 复验通过的验收项 | 设计方复验结果 |
|---|---|---|
| R01 | B06、I03 | [来源回归](../../backend/tests/framework/test_context_provenance.py)覆盖撤销单页、整条引用及缺少复核函数。重启、追问、摘要和重试均受原页权限约束，派生字段及工具引用不会带回已撤权的内容，仍获准的页可读，原交付查询不变。[接入说明](../../docs/business-agent.md#复核历史来源和回读权限)已补齐。 |
| R02、R03 | A02、A05、A06 | [完整请求回归](../../backend/tests/framework/test_complete_budget.py)确认摘要候选计入工具和最少目录后没有净收益时保留原文。摘要固定开销放不下时可卸载旧答，格式无效时能卸载新观测，工具只执行一次。真实失败的原有回归沿用实施方同版结果。 |
| R04 | A03、B05 | 一大两小和三条中等结果均通过。模型输入保留完整小结果或与调用关联的引用，实际回读值与调用对应，三次调用均无重复。 |
| R05、R06 | B02、B05 | [终稿回归](../../backend/tests/framework/test_context_provenance.py)确认同前缀正文不会遮蔽必保字段。顶层与嵌套数组在摘要、直接卸载后均可单独读取第二行，未带入兄弟字段。B05 与 R04 合计一次。 |
| R07 | C02 | [按需阅读](../../backend/tests/framework/test_local_skills.py)确认默认窗口下主说明、已选资料及计算结果能在同次运行共存。小窗只整对移除已送达阅读，可重读本次副本，后续运行不沿用阅读资料。 |
| R08 | D02 | [制包声明](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/package_skill_test.py)覆盖五种方言，[运行前检查](../../backend/tests/framework/test_skill_scripts.py)确认无效的根引用及未声明参数不会启动脚本。 |
| R09、R11 | E01 | 同一硬链接样本在制包及现场检查均被拒绝。核对 [来源限制](../../backend/app/framework/agentscope/skills/install_wheels.py)与[镜像专项](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/skill_delivery.py)的真实 pip 断网双端口记录，正常传递依赖可取，未批准端口收到零次请求。制包代码从 `08642a1` 到本次交付无变化。 |
| R10 | E03、E05 | [随包依赖回归](../../backend/tests/framework/test_skill_scripts.py)确认单独缺少模块、同时缺少模块与对应文件记录时都在执行前拒绝，未借用后端同名库，另一份包和整包回退正常。 |

#### 本轮命令与证据边界

Windows、Python 3.13、AgentScope 2.0.12，使用 `backend/` 既有虚拟环境和系统临时目录下的独立短路径。设置 `PYTHONDONTWRITEBYTECODE=1` 后运行以下限定用例。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q --tb=short `
    tests/framework/test_complete_budget.py `
    tests/framework/test_context_provenance.py `
    tests/framework/test_local_skills.py::test_only_requested_pages_from_selected_version_enter_model `
    tests/framework/test_local_skills.py::test_small_window_removes_read_pairs_only_and_allows_rereading_the_run_copy `
    tests/framework/test_skill_scripts.py::test_reject_unapproved_calls_before_launch `
    tests/framework/test_skill_scripts.py::test_damaged_private_library_cannot_fall_back_to_backend `
    ../scripts/tests/package_skill_test.py::test_script_root_reference_must_preserve_closed_schema `
    '../scripts/tests/package_skill_test.py::test_external_link_rejected_before_docker[hardlink]'
```

- 本轮 25 项通过，0 项失败，0 项跳过，耗时 32.73 秒。1 条警告来自 Nacos 依赖的 Pydantic 弃用提示。临时目录已清理。`git diff --check 422f8b2 f8c0ab1` 通过。
- 未扩大测试范围。镜像制包、Compose、SQLite 重启和全量离线结果复用前述实施方交接，PostgreSQL 沿用[工单 08](issues/08-long-session-and-restart.md#验证记录)。本轮没有另启数据库、容器或外部下载。R11 采用受控索引的实测结果，外部索引实下载仅有工单 02 早期记录。
- [升级说明](../../docs/package-skill.md#选择依赖来源)已说明旧依赖包和回退包缺少 `files` 时需重制。联网制包要求同源托管，也可采用离线 wheel 仓库。R01 的复验针对有页来源记录的成功快照，早期开发快照未记录的页范围无法事后还原。

### 第 3 轮 · MVP 关闭前增量复审（2026-12-20）

第 2 轮在 `f8c0ab1` 正式评审通过，R01–R11 均已解决。以 `git diff f8c0ab1 HEAD` 核对至 `a2086e4`，目标分支 `main` 与交付版本的共同祖先为 `d14dbe7`。复审前工作区干净。仅复核影响任务 06 的增量，未发现新的阻塞项，无待补的必要验收证据。独立的能力发现特性仍按其自身流程交接。

| 范围 | 本轮核对与沿用证据 |
| --- | --- |
| A01–A06、I02 | [窗口装配](../../backend/app/framework/agentscope/context/window.py)先缩减可选候选，再整理历史。[最终请求](../../backend/app/framework/agentscope/model.py)仍核对输出预留及权限。复用[能力发现定向回归](../capability-discovery/spec.md#实施与验证记录)中的小窗口、并行结果和长会话用例。 |
| B01–B09、I03、I04 | [来源复核](../../backend/app/framework/agentscope/context/retention.py)保留回读页范围，并核对运行授权。[片段存储](../../backend/app/framework/db/store.py)按所属会话和成功起点读取。`c8464ac` 记录原复验范围内 19 项通过。`1837713` 补齐[两条迁移路径](../../backend/tests/framework/test_run_context_migration.py)，核对了双父修订和数据保留断言。 |
| C01–C06、D01–D05、I01、I05 | `1174b4a` 调整首次可见范围。按[新 C02](spec.md#验收清单)核对 [Skill 隔离](../../backend/tests/framework/test_local_skills.py)、[浏览与选用](../../backend/tests/framework/test_capability_discovery.py)及[脚本入口](../../backend/tests/framework/test_skill_scripts.py)。CD04 覆盖选用、正文送达、资源读取和越级拒绝。 |
| E01–E05、I06 | 制包与交付流程沿用[工单 02](issues/02-offline-skill-package.md#验证记录)和[工单 07](issues/07-offline-deployment-and-rollback.md#验证记录)。[部署探针](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/skill_probe.py)已将发现步骤加入模拟对话，仍在读取主说明后暂停以验证版本切换。 |

本轮为代码、文档与既有证据核对，未重新运行测试或连接外部服务。[工单 08](issues/08-long-session-and-restart.md#验证记录)的重启实测对应 SQLite 格式 3 和 PostgreSQL `0005_context_fragments`。当前 SQLite 格式 5 和 PostgreSQL `0006_context_fragments` 的同版重启、调整发现流程后的 Compose 专项均未在本轮重跑。
