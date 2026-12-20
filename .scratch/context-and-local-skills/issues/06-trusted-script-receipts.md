# 06: 受信脚本执行与交付回执

Status: done

Blocked by: 05 Skill 挂载与按需阅读

## 交付目标

业务团队可为整份受信 Skill 开启脚本执行。助手能用随包工作簿计算并按权限交付统计值。用户停止时脚本随之终止，业务可以根据真实执行回执判断是否允许交付。

## 分工与接口

本单实施者在 05 的快照和选择范围内接入受信 Python 入口，复用任务 04 的两侧筛选和 03 的完整性判断。先固定调用身份、原始参数和默认公开策略，再接通子进程。业务通过统一结果回调取得本次不可变回执，原文本回调仍可用。

只使用审核过的本地测试包，可按设计约定构造随包依赖，无需等待 02。向 07 交付按包加载依赖和执行失败分类，向 08 交付可控成功、失败及停止场景。MVP 进程共享后端容器资源，仅允许运维视同后端代码发布的受信包。

**规格依据**　[用户故事 25、29–34、36](../spec.md#user-stories) · [决策 1](../spec.md#1-沿用任务-04-的运行与数据边界) · [决策 5](../spec.md#5-本地-skill-的启用更新和读取) · [决策 6](../spec.md#6-受信脚本与执行边界) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.4 Skill 的可选业务扩展](../design.md#24-skill-的可选业务扩展) · [6.5 成功与失败](../design.md#65-成功与失败) · [7.1 受信工具和可见性](../design.md#71-受信工具和可见性) · [7.2 资源寻址](../design.md#72-资源寻址) · [7.3 Python 脚本协议和结果](../design.md#73-python-脚本协议和结果) · [7.4 必需脚本如何确认](../design.md#74-必需脚本如何确认)

## 验收

本单负责 D01、D02、D03、D04、D05、I01、I03、I05 的最终验收记录。07 在实部署环境复验两包依赖隔离，08 核对失败交付与重启后的回执边界。

- [x] **D01 整包授权。** 省略或关闭脚本许可只能阅读。开启后可运行同一包的两个已审核脚本，无需逐个注册。阅读本身不启动脚本，新增已审核脚本从新运行可用。
- [x] **D02 执行前拒绝。** 覆盖同批首次选包并执行、已移除的工具、替换标识或参数、非法参数声明、路径、非 Python 文件、跨包输入、命令与临时代码。用子进程启动标记证明拒绝发生在执行前。
- [x] **D03 资源与环境。** 用后端解释器在独立工作目录执行脚本，读取随包二进制模板。核对仅本包加载私有依赖，父进程和其他包不受污染，测试凭据与原始工作簿未传给模型或不应访问它们的进程。
- [x] **D04 停止与失败。** 对耗时、超量、异常退出和无法确认的脚本，检查进程树回收、无异常原文、无自动重跑。必需脚本缺席或失败时阻止交付，不推进起点。用户停止仍遵循整轮停止语义。
- [x] **D05 执行与展示。** 对执行成功但模型侧转换失败、JSON 超限、文本截短或公开隐藏的情况逐一核对。区分只要求执行成功和还要求模型结果完整的业务。事件、补读、历史各按自身范围展示，脚本结果不能替代终稿。
- [x] **I01 声明兼容。** 复验 03 的声明与路径校验，覆盖四类原有工具、脚本和含默认值终稿。检查旧声明与回调、不可变回执、空数组、必保路径缺失、选择次数和模板导入隔离。
- [x] **I03 身份与泄露。** 并发执行或复用外部调用 ID 时回执不串用。无专用规则也从开始事件起屏蔽原始增量。公开结束事件发出后，业务仍能取得正确回执。复验 04、05 的撤权、混合摘要、缺开始事件及内部内容隔离。
- [x] **I05 包与进程。** 覆盖链接、复制中变更、不可读目录、取消与启动竞争、两条输出管道超量及后代进程退出。用不同版本的本地测试依赖交替调用，核对副本、工作文件和加载路径隔离。

## 验证记录

走真实 HTTP、SSE、SDK 和本地子进程，使用可控业务回调按执行次数、回执、终态和下一次追问交叉验证。区分进程输出硬上限与模型或公开结果各自的展示限额。

在 `backend/` 运行。Windows 使用 Python 3.13.9、AgentScope 2.0.12 和锁定环境，设置 `PYTHONDONTWRITEBYTECODE=1`。沿用 `with_model` 的 SQLite 和受控模型端点，通过应用 HTTP、SSE、SDK 和真实子进程核对结果。工单 05 的副本及文件检查复用其实现和关联用例。

| 验收项 | 观察结果 |
| --- | --- |
| D01、D02 | 省略、关闭和打开许可进行对照。阅读未触发脚本，开启后下次运行执行原脚本及新增脚本各一次。同批首次选包、收窄入口、更换标识、脚本或参数、错误路径、命令、临时代码、无效声明与外部引用都没有生成启动标记。还验证了重复键、非有限数字、非法 Unicode 与超过 64 KiB 的输入。 |
| D03、I05 | 后端解释器以隔离模式读取带工作表 XML 的 ZIP 工作簿测试夹具，计算 123 + 2。两个本地测试包交替加载同名库 1.1、2.0、1.1，父进程工作目录、加载路径不变，未传入测试凭据。四次调用的工作目录分别创建并回收。目录链接、硬链接、复制中变更和模拟不可读目录不会开放问题包。依赖不完整与目标 ABI 不匹配分别反馈，未启动脚本。 |
| D04、I05 | 子进程创建后、返回句柄前暂停并请求停止，确认未释放脚本且进程已退出。标准输出超过 1 MiB、标准错误超过 64 KiB、用户停止、整轮超时时验证进程及后代退出。单脚本默认上限断言为 30 秒，测试临时缩短到 2 秒触发。非零退出、非法 JSON、重复键和非有限结果均为失败，原异常未出现在日志、请求或公开内容。必需步骤缺席或失败由回调拒绝，五次实际尝试共五次启动，追问仍见原成功回答。 |
| D05、I03 | 并发执行三个耗时不同的脚本，另有多次复用外部调用 ID 的场景。回执按发起顺序且标识各异。模型转换失败、JSON 超限和文本截短时执行仍成功，公开结果独立选择，实时与补读的工具结束状态及值一致。默认隐藏时无结果增量，已结束的事件不消耗业务回执。仅要求执行成功可交付，另要求完整模型结果时拒绝，脚本伪造的终稿字段没有生效。撤权后的追问不再带入原值。关联回归覆盖混合摘要、缺少可信开始记录和内部阅读隔离。 |
| I01 | 旧回调和四类原有工具的选择规则回归通过。脚本回执只读，模型只选择一次，空数组与完整记录成功，必保字段缺失阻止交付。结构化终稿仍由原输出工具填入默认值。模板导入检查通过。 |

**命令与版本**

- 以 `2661269` 为基线，声明、执行和进程管理分段提交到 `23cbdf7`。关联回归 `uv run --locked pytest -q -p no:cacheprovider --tb=short tests/framework/fast/test_imports.py tests/framework/test_extensions.py tests/framework/test_archive.py tests/framework/test_tool_results.py tests/framework/test_local_skills.py tests/framework/test_context_readback.py tests/framework/test_context_retention.py tests/framework/test_structured_results.py -n 4 --dist worksteal` 通过 150 项及 61 个子测试。
- `56c1438` 的运行代码改为只跟踪在执行的任务。执行 `uv run --locked pytest -q -p no:cacheprovider --tb=short tests/framework/test_skill_scripts.py tests/framework/test_store.py::StoreTests::test_new_run_does_not_merge_sdk_tool_blocks_without_a_trusted_start tests/framework/test_agent_service.py` 通过 29 项及 2 个子测试。随后只补充严格输入和不可读目录用例，`uv run --locked pytest -q -p no:cacheprovider --tb=short tests/framework/test_skill_scripts.py -k 'unreadable or reject_unapproved'` 通过 2 项。
- 在 WSL CentOS10 内使用已有 `cls07-backend:local` 做 Linux 复验。与 Windows 29 项同版，补充最后两项测试前运行以下命令，15 项通过。只读挂载当前应用、测试和纯 Python 测试工具，解释器及运行依赖来自镜像。未安装依赖，未使用外网。

```powershell
$folder = (wsl -d CentOS10 -- pwd).Trim()
$mounts = @()
foreach ($item in 'pytest','_pytest','iniconfig','pluggy','pygments','py.py') {
    $mounts += @('-v', "$folder/.venv/Lib/site-packages/$($item):/test-tools/$($item):ro")
}
wsl -d CentOS10 -- docker run --rm --init --network none -e PYTHONPATH=/test-tools -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 -v "$folder/app:/service/backend/app:ro" -v "$folder/tests:/service/backend/tests:ro" @mounts cls07-backend:local .venv/bin/python -B -m pytest -q --tb=short -p no:cacheprovider tests/framework/test_skill_scripts.py
```

以上命令均退出 0，无跳过。Nacos 依赖报告 Pydantic 弃用警告。只验证受信代码执行，没有验证不受信脚本隔离。实际制包及 Compose 切换由 07 验证，重启和跨运行场景由 08 验证。未调用真实模型或 PostgreSQL，未运行与本单无关的前端和全量离线测试。
