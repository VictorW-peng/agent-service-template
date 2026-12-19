# 01 · pytest 入口与离线边界

Status: done

**交付行为**　接入锁定开发依赖，用 pytest 选择框架、业务和脚本，默认离线。为下游保留单进程和 xdist 多进程入口。

**Blocked by**　无，可立即开始

**实施归属**　impl-01。共享接口与其他工单的职责见[设计 §1、§6–7](../design.md)及[分工](../design.md#8-工单分工)。

## 验收

- [x] A01 兼容同步、隔离异步、子测试与清理，受控失败和空选择的状态可辨。
- [x] A03 用临时派生副本核查业务目录存在和不存在时的默认发现，分别注入框架、业务、脚本失败验证整组失败。完整结果由 04 集中核对。
- [x] A04 不启用专项即可离线执行，外部服务和镜像发布有清楚边界，保留原专项入口。
- [x] A10 生产依赖导出不新增测试包，不改变业务目录与发布方式。

## 验证记录

验证版本 `5e01aba`，对照 `8897fda`。Windows、Python 3.13.9、uv 0.9.26、pytest 9.2.0、pytest-xdist 3.9.0。命令从各自的 `backend/` 执行。

### 模板定向检查

- **A01、A04**　以下命令覆盖同步与隔离异步、子测试、子进程本地配置和模板脚本。传入无效的 PostgreSQL 地址作为哨兵，5 项通过，5 项 PostgreSQL 专项和 1 项 Docker 专项按条件跳过。两个进程各报一次 Nacos 依赖的 Pydantic 弃用警告。

  ```sh
  uv run --locked pytest -n 2 \
    tests/framework/test_imports.py::ImportPolicy::test_dependency_matrix \
    tests/framework/test_runtime.py::LifecycleTests::test_admission_dispatches_once_and_commits_returned_state \
    tests/framework/test_store_postgres.py \
    tests/framework/test_business_database.py::MigrationTests::test_business_migration_preserves_agent_history \
    tests/framework/test_storage_startup.py::StorageStartupTests::test_process_settings_override_local_file \
    ../scripts/tests/test_package_sources.py \
    ../scripts/tests/test_lifecycle.py::Lifecycle::test_real_image_delivery --durations=3
  ```

- **A03**　`uv run --locked pytest --collect-only -q` 默认收集框架 429 项、脚本 10 项，模板没有业务目录。脚本节点在默认清单中显示文件名，单独复验时在前面加 `../scripts/tests/`。组合版本的全量执行与清单核对由 04 负责。
- **A04**　单独运行 `uv run --locked pytest ../scripts/tests/test_package_sources.py ../scripts/tests/test_lifecycle.py::Lifecycle::test_real_image_delivery -ra`，2 项通过，Docker 跳过。仅选脚本时 pytest 以仓库根目录为 `rootdir`，未加载后端配置，脚本目录的 `conftest.py` 独立隔离发布开关。真实 PostgreSQL 和镜像交付仍从原 unittest 专项入口显式启用，重启脚本未变。本工单不连接真实服务或构建、推送镜像。
- **A10**　`uv lock --offline --check` 通过。对照变更前后的 `uv export --offline --locked --no-dev --no-emit-project --no-hashes --quiet`，138 项生产依赖及版本一致。仅开发组新增 6 个包，未修改业务目录、Dockerfile 或发布脚本。

### 临时派生副本

复用锁定环境与相同的 pytest 配置，保留两棵测试目录，在最小样本中设置模拟专项开关及根目录 `.env` 哨兵。

- **A03、A04**　无业务目录时，`uv run --offline --locked pytest` 与追加 `-n 2` 均为 4 通过、2 专项跳过。设置模块和子进程都没有读入哨兵。新增带 `__init__.py` 的 `tests/business/` 并加入失败探针后，默认 7 通过、2 跳过，单选 `tests/business` 仅执行 1 项。再加入导入 `app.business`、`app.extensions` 和 `support.runs` 的业务用例，默认 8 通过、2 跳过。
- **A01、A03**　依次给框架、业务、脚本样本注入断言失败，`uv run --offline --locked pytest -q --tb=short` 均返回 1。业务异步用例的 `subTest(stage="business")` 在 `-n 2` 和 `-n 0 tests/business/test_local.py::Business::test_contract` 下都能定位，成功与失败后均写入异步清理标记。模拟导入异常返回 2，`-k nonexist` 无匹配返回 5。
