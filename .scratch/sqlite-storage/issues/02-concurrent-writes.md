# 02: SQLite 并发写入与事务安全

Status: done

Blocked by: None (can start immediately)

## 交付目标

同一空闲会话同时收到两次提问时，只受理一次，另一请求能获知正在进行的运行。不同会话可以同时推理、调用工具和接收流式回答，查询历史时只能读到已提交且相互一致的内容。

**协作约定**　使用现有文件型 SQLite 测试工厂和独立连接，直接验证 HTTP、SSE 和运行存储。负责 Store 的写事务、一致读取和并发测试。保持数据库工厂、SDK 接口和 PostgreSQL 锁语义不变。工单 03 在默认入口接通后复用这些场景。

**规格依据**　[用户故事 10、11](../spec.md#user-stories) · [验收 06](../spec.md#验收清单)

**设计依据**　[接口选择](../design.md#接口选择) · [事务与并发](../design.md#事务与并发) · [保存、重启和续问](../design.md#保存重启和续问) · [内部约束与执行检查](../design.md#内部约束与执行检查)

## 验收

- [x] 并发提交同一会话的两次提问，暂停模型响应直至两次受理均返回。断言一个 202、一个 409，冲突响应指向获准的运行，只有一条受理事件且模型只执行一次。
- [x] 两个会话能同时到达可控模型端。交错写入正文、工具记录和终态，并行读取快照、订阅和补读。逐会话核对事件有序且无重复、正文和终态正确、上下文互不干扰。
- [x] 用两条连接验证短写事务提交前只能读到旧视图，结束读事务并放行写入后可读到完整新视图。模型、工具等待和订阅消费均不占用写事务。
- [x] 持有外部写锁至受理超时，确认返回 503、没有残留运行或模型调用。释放锁后再提问能成功。取消或抛错后下一笔写入也能正常完成。
- [x] 自动化回归覆盖受理回执丢失、同源事件重复提交、停止与完成竞争、删除和分批清理。核对只有成功终态推进对话上下文，数据库故障不会重放模型或工具。

**验证记录**　2026-12-18，基于 f209806，Python 3.13.9。在独立工作树的 backend 运行，禁用 dotenv，清空 STORE_TEST_POSTGRESQL_URL，未连接真实 PostgreSQL。

1. 同会话并发测试修复前收到 202、503，改为写前锁定后收到 202、409，活动运行一致，新增一条受理和一次模型调用。
2. 两会话同时到达模型和工具，核对模型输入、工具输出、正文、终态及事件序号。订阅与全量回放一致，中途快照的游标补读与后缀一致。
3. 独立连接读到提交前后的状态和事件数分别为 accepted/1、running/2。工具和订阅等待时可另取写锁。WAL 测试工厂模拟读取中删除，原有两处查询均出现 Missing，修复后本次可读、下次不可见。
4. 写锁超时返回 503，未派发，释放后成功。取消停止事务后仍能完成，终态和事件数为 completed/3。
5. 复用 runs、store、store_purge 和 committed_stream 的回执、去重、停止、上下文及清理回归。另向双会话测试注入一次终态写入失败，合计三次保存尝试，两个工具调用和四次模型请求均无重放。

```powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:STORE_TEST_POSTGRESQL_URL=''
$env:PYTHONPATH='tests'
& ../../../../backend/.venv/Scripts/python.exe -B -m unittest framework.test_sqlite_concurrency framework.test_runs framework.test_store framework.test_store_purge framework.test_committed_stream
# 61 项通过。补充终态故障注入后单独复测 5 项通过。
& ../../../../backend/.venv/Scripts/python.exe -B -m unittest discover -s tests -p test_sqlite_concurrency.py
```
