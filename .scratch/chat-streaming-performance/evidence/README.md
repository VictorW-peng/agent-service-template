# 流式输出验收记录

## 对照环境

2026-12-16 在 Windows 上用 Python 3.13.9、Node.js 24.18.0、npm 11.11.0 和仓库锁定的依赖。Playwright 驱动 Chromium，通过同源 HTTP 访问单进程 Uvicorn、正式前端构建和测试模型。测试应用使用随机身份。两版使用同一台机器和同一专用 PostgreSQL 15.17，监听回环地址，执行 `uv run --locked python -m app.migrate` 初始化。远程库单独记录，不混入本机样本。

生产基线为 `e3527ac`。在仅加入测试脚本的 `70d0fbf` 运行密集分片和完整速度矩阵。原始记录在 [baseline.jsonl](baseline.jsonl)，每行包含版本、条件、状态、时钟校准、原始时刻、延迟与计数。

## 复跑方法

在对应版本的 `frontend/` 中安装锁定依赖并构建。将 `BROWSER_TEST_POSTGRESQL_URL` 设为已迁移专用库的连接串。以下是基线矩阵的 PowerShell 命令，输出文件需使用新路径，脚本按行追加。

```powershell
npm ci --no-audit --no-fund --prefer-offline
npm run build
$env:BROWSER_PORT='19241'
$env:BROWSER_HOST_PORT='19242'
$env:STREAM_OUTPUT=Join-Path (Get-Location) 'baseline.jsonl'
$env:STREAM_STAGE='baseline'
$env:STREAM_CASES='dense,matrix'
npx playwright test streaming.spec.ts --max-failures=1
```

矩阵用网页发送首问，或在已有 16,001 字回答的同一会话中由 API 追问。每组 100 段，计划间隔 20 毫秒，按 1 或 5 个网页订阅、每次正文写入附加等待 0 或 50 毫秒分组。每组第 0 次预热，取第 1 至 3 次的中位数。另测 1 毫秒间隔的 100 段密集输出。矩阵直接监听前台页面的 SSE，保持订阅总数准确。暂停样本另接独立实时和默认 SSE。

每轮开始和结束各做 7 次往返取时，选各自耗时最短的一次，以中点估计偏移。以两次偏移的平均值把模型实际发送时刻换算到浏览器时钟。误差估计取最大半往返加两次偏移之差的一半。用同一绘制帧首次读到各标记的时间计算延迟，P95 取 100 个标记中升序第 95 个。首段、末段均从模型发出对应标记起算。单列点击或 API 提交至首个模型标记的等待，以及末段可见到页面终态的耗时。

正文事务按实际写入事件的事务计数。正文期间的补读从发出首个标记计至末次正文提交，完整订阅补读、快照请求、控制事务和 SSE 心跳单列在原始记录的 `stats`。未完成的运行不参与速度比较。

## 边界样本与版本兼容

| 版本 | 条件 | 观察 |
| --- | --- | --- |
| [27e5aa7](baseline-boundaries.jsonl) | `STREAM_CASES=pause,long`，基线模式 | 首问与续问均在放行前收到 0 段。百秒实验中 90 段已保存，随后运行超时 |
| [135b687](committed-only.jsonl) | `STREAM_CASES=pause`，端口 19261/19262，批量提交已启用，实时协议尚未启用 | 两个默认协议样本在放行后接收完整正文，正文提交期间补读 0 次 |
| [29b1d1b](timeouts.jsonl) | `STREAM_CASES=long`，候选模式，端口 19271/19272 | 每秒一段，共 101 段，末段于 100.036 秒可见，刷新及末段追问通过 |

使用 `27e5aa7` 与 `6d39349` 的独立工作树分别执行 `npm run build`，只替换对方测试应用的 `frontend/dist/index.html` 和相应资源，不替换后端。端口 19371/19372，SQLite 和回环模型，分别执行 `npx playwright test tests/framework/chat.spec.ts`。旧网页配新服务 8/8，新网页配旧服务 8/8，包括网页与 API 互相追问、切换、截断、同名工具和归档确认。这里验证单进程同源部署的两种中间状态。严格客户端整版回退仍需保留新增字段过滤。

## 联合验收初测

- `700c693` 的 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，226 项中 222 通过，4 项需要专用库。设置 `PYTHONPATH=tests`、`STORE_TEST_POSTGRESQL_URL` 后运行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_business_database`，覆盖跳过的 4 项，共 9 项通过。
- `frontend/` 设置 `STREAM_STAGE=candidate`、`STREAM_CASES=pause,dense`，`npm run test:contract` 18/18，`npm run test:e2e` 36/36，均含依赖检查、类型检查和生产构建。重启五窗口的 SQLite 和 PostgreSQL 样本见[06](../issues/06-outcomes-and-recovery.md)。
- 远程 ai_agent_test 执行 `uv run --locked python tests/check_restart.py --postgres --window preview`。第一次准备历史后刚受理目标运行，原 90 秒测试准备上限已到。按测试身份、完整输入序列和重试关联核实后清理了这次会话。`3ff4c73` 只放宽 PostgreSQL 测试父进程的准备时间至 240 秒，复测通过。生产执行时限不变。
- `0d13624` 对照[原始数据](candidate.jsonl)。同一专用库、端口 19241/19242、`STREAM_STAGE=candidate`、`STREAM_CASES=pause,dense,matrix,long`，运行 `npx playwright test`，68/69。内嵌面板的宿主滚动断言预期 530，实际 242，待修复版复验。全部 36 个性能和边界样本完成。两次暂停时独立连接均证实行锁，默认订阅和快照均未提前看到正文，网页及实时 API 均显示 M0001.M0002.。100 秒样本成功，刷新和实际续问通过。
- 初测 20 ms 间隔的慢写组，新会话单窗口网页 P95 中位数由 3900.1 降至 36.6 ms，末段滞后由 4098.1 降至 33.1 ms。正常写入单窗口的新会话与长历史 P95 分别由 24.2、26.7 变为 39.2、34.7 ms。机器同时处理其他工作树的依赖安装，保留初测数据并在自审修复后复测。

## 自审修复后联合验收

最终代码为 `d0822d4`，修复和定向测试见[开发自审](self-review.md)。在 `backend/` 指定本机专用库的 `POSTGRESQL_DATABASE_URL` 与 `STORE_TEST_POSTGRESQL_URL`。执行 `uv run --locked python -m unittest discover -s tests`，229 项全部通过，耗时 152.784 秒。执行 `uv run --locked python tests/check_restart.py --postgres`，accepted、partial、preview、sdk-saved、committed 五个强制退出窗口全部通过。

密集对照用 `27e5aa7` 的基线工作树，仅在原矩阵循环中追加 `sample({ scenario: "dense-matrix", history, windows, delay, trial, interval: 1 })`。生产代码仍为 `e3527ac`。上方基线命令改用 `STREAM_CASES=dense-matrix` 和独立文件，32/32 通过，见[密集输出基线](baseline-dense.jsonl)。

在 `frontend/` 先执行 `npm run test:contract`，依赖边界、TypeScript、Vite 构建及 21 项契约通过。指定同一专用库的 `BROWSER_TEST_POSTGRESQL_URL`，复用上述端口，运行以下命令。使用 Chromium 单 worker。两种发送间隔都包括 8 组条件，每组一次预热和三次测量。

```powershell
$env:STREAM_STAGE='candidate'
$env:STREAM_CASES='pause,dense,matrix,dense-matrix,long'
$env:STREAM_OUTPUT=Join-Path (Get-Location) 'verified.jsonl'
npx playwright test
```

两次暂停均在独立连接确认写锁后观察到网页和实时 API 的 `M0001.M0002.`。默认订阅、已提交正文、游标、上下文起点均没有提前推进。放行后两种协议的确认正文、刷新和追问一致。默认配置下的 101 段长回答成功，末段在首段发出后 100.034 秒可见，刷新全文及实际续问通过。长回答每秒仅一段，写入 101 次。另一个 1 ms 间隔的单窗口样本 100 段只写入 2 次。

同版本在已获准的远程 `ai_agent_test` 设置 `STORE_TEST_POSTGRESQL_URL` 和 `PYTHONPATH=tests`，执行 `uv run --locked python -m unittest -v framework.test_store_postgres`，4/4 通过，耗时 49.143 秒。新增用例覆盖真实提交后丢回执、另一连接发起停止、按同一来源重交获得原序号，以及翻页期间会话被删除。远程结果只验证功能。

## 结论

`d0822d4` 的 PostgreSQL 浏览器回归 101/101 通过，耗时 5.1 分钟，包括内嵌面板的宿主滚动复测。共 33 项常规用例和 68 项带记录的边界及速度样本。见[最终原始记录](verified.jsonl)和[完整对照表](comparison.md)。在证据目录运行 `python -X utf8 compare.py` 可由保留的 JSONL 重算延迟、核验各组样本和误差并输出表格。

- 每批慢写 50 ms 的 8 组中，网页 P95 和末段滞后的中位数全部降低，差值均大于两版时钟误差之和。20 ms 间隔的新会话单窗口，P95 从 3900.1 降至 33.9 ms，末段滞后从 4098.1 降至 29.0 ms。正文提前显示后仍需等待确认，这组从末段显示到终态的间隔由 18.4 增至 101.5 ms。
- 每 100 个标记，20 ms 间隔实际写入 18–19 次，1 ms 间隔写入 2–3 次。单窗口和五窗口正文期间的事件补读均为 0。建立订阅时仍需读取已提交记录。正常写入、五窗口、20 ms 间隔时，新会话与长历史 P95 分别从 216.6、299.7 降至 34.9、35.2 ms。
- 正常写入、单窗口、20 ms 间隔存在退化。新会话 P95 从 24.2 增至 33.7 ms，长历史从 26.7 增至 34.3 ms。额外耗时与按帧发布的等待量级相符，未单独隔离归因。同样条件改为 1 ms 间隔时两组 P95 都下降。以上结论限本机应用层和固定模型节奏，没有测真实模型推理或生产网络。
- 本次在单进程同源环境验证兼容顺序，未发布或变更生产环境。回退条件、配置和新增字段过滤见[部署说明](../../../README.md#流式输出部署与回退)。构建有 Vite 大于 500 kB 的分块警告，主文件 537.59 kB。临时 PostgreSQL 已停止，本机实例、数据目录和测试工作树已清理。

## 合入后验证

2026-12-16，本地 `main` 从 `e3527ac` 快进到 `6bbe02b`。与[正式评审通过](../review.md#评审摘要)的 `46001c1` 相比，仅新增 `review.md`。`git diff --check e3527ac...HEAD` 通过。以下命令复用本机锁定依赖，Python 设置 `PYTHONDONTWRITEBYTECODE=1` 和 `UV_OFFLINE=1`。

| 目录 | 实际命令与条件 | 结果 |
| --- | --- | --- |
| `backend/` | `uv run --locked python -m unittest discover -s tests` | 236 项，231 项通过，5 项需要专用库，耗时 173.998 秒 |
| `backend/` | `uv run --locked python tests/check_restart.py`，临时 SQLite | 受理、已保存部分正文、仅预览末段、SDK 已保存、终态已提交共 5 个窗口全部通过 |
| `frontend/` | `npm run test:contract`、`npm run test:e2e`，端口 19271 和 19272，后者使用临时 SQLite 和可控模型 | 两次构建均通过，契约 21/21，端到端 33/33。主包仍有 537.59 kB 的体积提示 |
| `backend/` | 设置 `PYTHONPATH=tests`，将 `STORE_TEST_POSTGRESQL_URL` 指向已迁移的专用库 `ai_agent_test`，运行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_business_database` | 10/10 通过，含离线跳过的 5 项，耗时 32.960 秒 |
| 仓库根目录 | `backend/.venv/Scripts/python.exe -B -X utf8 .scratch/chat-streaming-performance/evidence/compare.py` | 重算的 79 行与[分组对照](comparison.md)一致 |

本次验证沿用首轮专用库的浏览器性能矩阵和进程恢复证据。合入与已复审版本的运行代码一致，未重跑整套 PostgreSQL 性能矩阵和 PostgreSQL 强制退出实验。速度数据仍对应 `d0822d4`。本特性验证固定分片下的应用行为，未调用真实模型或部署 Compose。

文档同步时在 `frontend/` 通过 `node --input-type=module -` 调用项目 Playwright 和 Chromium，直接打开两份 HTML。6 组原型走查通过，覆盖超时后复制、刷新、详情与重试，停止保留部分正文，重启撤下未保存末段，内嵌超时，侧栏归档失败、焦点与设备切换，以及移动端返回最新回答和停止。重启走查按首个列表项出现触发，避免轮询错过短暂的单项状态。
