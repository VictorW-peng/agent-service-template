# 01 双端开发入口与进程保护

Status: done

**负责人**　dev 实施代理

**What to build**　仅保留两个平台开发入口，统一启停、测试选择和本地归档。

**Blocked by**　None

**接口和验证**　见[设计](../design.md)第 01 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS01 双端安装、启停、探活、只读状态和日志
- [x] SS02 进程归属、配置、锁与重启保护
- [x] SS03 选例、全量范围和开发入口目录结构

## 验证记录

2026-12-21，模板 0.2.0，隔离服务目录。以下结果仅覆盖开发命令，未执行项待 06 集成验证。

- Windows PowerShell 5.1、Python 3.13。分组选跑 `tests/framework/test_build_artifact.py` 中与本次改动有关的 17 个用例，全部通过。先复现旧行为中无效鉴权配置重启会停掉原进程，修复后再验证。
- SS01 使用本机 HTTP 测试进程验证默认启动、重复启动、按原监听前缀查询、日志、切到 test、停止。未启动态查询不创建运行目录，陈旧记录与日志不被清除。安装已验证异常锁文件拒绝，双端成功安装及真实应用仍待验证。
- SS02 已在 Windows 验证身份不符、陈旧记录、HTTP 503、监听变化、无效端口、前缀、鉴权或锁文件重启时保留原进程，以及拒绝生产启动与非本地调试。WSL CentOS 10 通过 Bash 语法、帮助及参数拒绝检查，另用系统 Python 3.12 和隔离 HTTP 替身验证启动、重复启动、原前缀探活、日志、503、无效端口重启保护和停止。Linux 规定的 Python 3.13、uv 环境仍待复验。
- SS03 Windows 临时虚拟环境使用本机 pytest，验证有进程记录时单节点和名称筛选、无参数拒绝、未匹配退出 5、失败退出 1。停服后 verify 发现框架、业务和脚本三组共六个夹具用例，按预期三成三败。清理保留项通过。Linux 选例、工作区归档、业务挂载升级及模板独立发版边界见 06 集成验证。

集成复验已补齐上述双端安装、实际启停、选例和兼容场景，见[工单 06](06-acceptance.md#验证记录)。

### 2026-12-21 取消独立开发入口后的复验

用户确认尚无业务项目使用模板。移除七对单独命令，服务根和本地工作区归档均仅保留 `dev.sh` 和 `dev.ps1` 两个开发脚本。平台实现放入 `scripts/linux/`、`scripts/windows/`。本地归档统一为 `build`，仅产出 tar.gz。业务标签发布和生产部署接口不变。

- Windows PowerShell 5.1、Python 3.13.9 运行 `tests/framework/test_build_artifact.py` 和 `scripts/tests/test_release.py`，排除真实镜像专项。初次 38 项通过，归档用例未计入夹具预置文件，修正断言后单项复验通过。另在隔离服务副本离线安装 142 项依赖，默认 build 和 clean 通过。
- WSL CentOS Stream 10、Python 3.13.18 运行 `tests/framework/test_build_artifact.py`，21 项通过，跳过 2 项 Windows 专用用例。另用无外部依赖的临时项目执行 install、默认 build 和 clean，核对归档入口及保留的虚拟环境。
- 两端使用临时 HTTP 进程验证启停、重复启动、健康探测和错误重启保护。正式交付的部署模板及运行代码未变，沿用[工单 06 的实机结果](06-acceptance.md#linux-实机验收)。

### 2026-12-21 统一虚拟环境路径

Windows 安装、启动、测试和本地归档改用服务根目录下的 `.venv/`，Linux 路径不变。Windows PowerShell 5.1、Python 3.13.9 在隔离副本离线安装并校验 142 项依赖，实际运行 SQLite 后端，通过 `dev.ps1 status` 和自定义健康接口核对就绪，随后正常停服。运行 `tests/framework/test_build_artifact.py` 和 `scripts/tests/test_lifecycle.py::test_protected_snapshot_limits_git_scan_to_business_and_root_files`，24 项通过。未修改原工作区虚拟环境和配置。

### 2026-12-21 启动日志和服务 PID

- [x] Windows PowerShell 5.1 和 WSL CentOS Stream 10 通过公开入口启动隔离 HTTP 进程。暂停监听期间终端已收到新日志，放行后命令返回，`status` 和重复 `start` 均报告服务自身的 PID，没有重放历史日志。启动失败时能看到退出前的错误信息。
- [x] `tests/framework/test_build_artifact.py` 关联用例 Windows 13 项通过，Linux 11 项通过、跳过 2 项 Windows 专用用例。调整后台提示后，两端分别复验日志与 PID、启动失败两项，均通过。
- [x] Windows 隔离副本启动真实 SQLite 后端，核对 Uvicorn、启动结果、`status` 和系统监听 PID 一致。终端返回后再次访问健康接口成功，随后正常停服。

### 2026-12-22 前台运行与持续跟随后台日志

- [x] `tests/framework/test_build_artifact.py` 关联用例 Windows 10 项、Linux 9 项通过，覆盖前台实时输出和失败退出、环境限制、已有后台进程保护、最近 100 行和新增日志、重复启动及 PID。
- [x] Windows PowerShell 5.1 在隔离副本以 `run` 启动 SQLite 后端，健康接口返回 200，按 Ctrl+C 后 Uvicorn 正常关闭。再用 `start` 启动，`logs` 收到追加的日志，按 Ctrl+C 退出查看后 PID 不变，健康接口仍返回 200。最后用 `stop` 停止测试实例。
- [x] WSL CentOS Stream 10 使用隔离 HTTP 进程，在伪终端分别验证 `run` 和 `logs` 显示新请求。前者按 Ctrl+C 后释放端口，后者按 Ctrl+C 后后台 PID 和健康状态不变，最后正常停服。
