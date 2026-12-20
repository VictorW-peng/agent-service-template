# 02: Skill 离线制包

Status: done

Blocked by: None (can start immediately)

## 交付目标

Skill 维护者在准备机用统一命令制作一份可搬到离线现场的完整包。只使用后端自带库的包也能走同一入口，额外依赖随包交付。

## 分工与接口

本单实施者负责制包入口、依赖源、目标环境核验、产物及失败清理。以设计第 5.1、8.1 节为交接约定，向 07 提供完整包和制作说明。05、06 可依据相同布局构造测试包，不需要等待本单完成。

复用现有目标后端镜像和依赖源解析。制包只在准备机进行，不修改现场虚拟环境，不另加运行服务。使用无副作用的测试入口验证包，制包过程不自动运行实际业务脚本。

**规格依据**　[用户故事 34、35、36、38](../spec.md#user-stories) · [决策 7](../spec.md#7-额外依赖随-skill-离线交付) · [验收清单](../spec.md#验收清单)

**设计依据**　[5.1 现场布局](../design.md#51-现场布局) · [8.1 准备机上的统一命令](../design.md#81-准备机上的统一命令) · [9 按用户可观察结果验收](../design.md#9-按用户可观察结果验收)

## 验收

本单负责 E01 的最终验收记录。另提供 E05 准备机失败和 I06 模板交付的证据，07 负责合并现场结果。

- [x] **E01 无额外依赖。** 用统一命令制作纯说明包和只用后端已有库的脚本包。移走源目录后仍可在目标环境读取主说明、使用资源和执行测试脚本。
- [x] **E01 额外依赖。** 分别验证批准的依赖源和断网的本地 wheel 仓库。按目标 Linux 架构、Python 版本及 ABI 制作依赖目录，核对直接与传递依赖，在目标解释器中实际调用传递依赖。不得借用准备机虚拟环境。
- [x] **交付内容。** 核对说明、参考资料、二进制模板、脚本、参数声明、依赖声明和生成清单成套交付。拒绝越界链接、源与目标重叠或覆盖已有成品，排除旧依赖目录、缓存、凭据和虚拟环境。
- [x] **制包失败。** 模拟缺目标 wheel、无效声明和环境不匹配。命令非零退出，指出失败环节，不联网绕过离线设置，不留下可误用的半成品，已有包和启用清单不变。
- [x] **模板可交付。** 新生成的业务应用含制包命令与使用说明。注明准备机工具、目标镜像、依赖重复占用磁盘以及需补系统库时的处理方式。

## 验证记录

实现版本 `333a810`，执行者 `codex/cls02`。制作说明见[制作 Skill 离线包](../../../docs/package-skill.md)。通过 [package.py](../../../backend/app/framework/agentscope/skills/package.py) 向 05、06 提供 `skill_metadata(text)`、`script_validator(path)` 和 `verify_package(root, name)`。后者按快照中的声明、目标环境、发行元数据和 RECORD 校验，仅查询本包 `vendor/`。不匹配时抛出 `ValueError`。清单字段为 `format=1`、`name`、`target`（system、machine、python、abi）、`requirements` 和 `distributions`（规范化分发名到版本）。

- **E01、交付内容。** WSL CentOS10，使用 `cls07-backend:local` 目标镜像并仅用本版 `backend/app` 更新源码，生成 `cls02-backend:check`。目标 Linux x86_64，Python 3.13，ABI `cpython-313-x86_64-linux-gnu`。在仓库根目录运行 `SKILL_TEST_INDEX=1 SKILL_TEST_IMAGE=cls02-backend:check python3 -B -m unittest discover -s scripts/tests -p skill_delivery.py -v`，6 项全通过。四类输入均由实际命令制包，删除源目录后，在无网络容器中只读挂载并复核清单。纯说明可读，已有 PyYAML 的脚本能使用二进制模板。批准源按 `backend/uv.toml` 从清华镜像取得 openpyxl 3.1.5 和 et-xmlfile，成功在内存中生成工作簿。断网 wheel 仓库的 meter 1.0 调用 units 1.0，结果为 42。
- **E05 准备机。** 上述专项拒绝越界链接，缺轮子和外部文件声明均非零退出，暂存已清理，旧包和启用清单不变。另在上述镜像派生的 `cls02-mismatch:check` 将 PATH 首项改为无 pip 的后端 `.venv/bin`，以临时样本运行 `python3 -B scripts/package_skill.py <skill> --output <delivery>/r1 --image cls02-mismatch:check --wheelhouse <wheels>`。退出码 1，提示基础 Python、ABI 或 pip 不匹配，输出父目录为空。离线用例另模拟不同架构、Python 和 ABI，验证安装前停止。
- **I06 模板、交付内容与回归。** Windows Python 3.13，在 `backend/` 设置 `PYTHONDONTWRITEBYTECODE=1`，执行 `uv run --locked pytest -p no:cacheprovider -q ../scripts/tests tests/framework/fast/test_imports.py tests/framework/test_mcp_transport.py`。41 项及 41 个子测试通过，2 项条件跳过。Windows 无符号链接创建权限，已由 WSL 专项实测。未设置旧的镜像发布专项开关，本单不发布镜像。覆盖新建业务应用的命令和说明、制包筛选与重叠保护、错误声明、依赖源解析、导入边界与原有工具回归。Compose 现场、缺少系统库和整包回退由 07 验证。
