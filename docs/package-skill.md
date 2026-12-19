# 制作 Skill 离线包

在准备机的应用仓库根目录运行 [package_skill.py](../scripts/package_skill.py)。准备 Python 3.11 或更高版本、Docker CLI、可访问的本机 Docker 引擎，以及与现场一致的本地 Linux 后端镜像。下文以 `agent-service-template-backend:local` 为例，替换为实际镜像名。Windows 上使用 WSL Docker 时，在同一个 WSL 环境运行命令。

## 准备源目录

每次只处理一个已审核的 Skill。源目录根部的 `SKILL.md` 用 UTF-8 保存，文件头声明名称和单行用途，正文写操作步骤。名称不带路径、空白或设备名。例如 `src/diagnosis/SKILL.md` 可写成

```markdown
---
name: diagnosis
description: 核对报警原因
---
先确认报警代码，再对照 references/limits.md 查阅阈值。
```

需要时另放 `references/` 下的资料、`assets/` 下的二进制模板和 `scripts/` 下的受信 Python 脚本。带参脚本如 `scripts/offset.py` 应配套 `scripts/offset.schema.json`，根类型为 `object`，设 `additionalProperties: false`，引用限本地。无参数声明时只允许空对象。制包检查语法和参数声明，不执行业务脚本。

源目录只放交付文件，不要放凭据、虚拟环境、工作区、链接或套接字。命令会排除旧 `vendor/`、旧清单、隐藏文件、常见凭据文件及缓存，不能识别任意文件中的密钥。脚本和依赖按后端代码发布权限审核。

## 选择依赖来源

仅有说明或脚本只用后端已有库时，无需 `requirements.txt`。制作时禁用容器网络。

```sh
python scripts/package_skill.py ./src/diagnosis --image agent-service-template-backend:local --output ./delivery/diagnosis
```

额外依赖写在该 Skill 的 `requirements.txt`，每行一个普通 Python 依赖声明，建议固定版本，如 `openpyxl==3.1.5`。禁止额外源选项、直接 URL、外部文件、可编辑安装和本机路径。

- 断网准备时，用 `--wheelhouse` 指向只放目标 wheel 的目录，包含直接和传递依赖。该目录以只读方式挂载，容器无网络，pip 不查询索引。
- 联网准备时省略 `--wheelhouse`。沿用镜像构建的批准源，依次读取环境变量 `PIP_INDEX_URL`、应用根目录的 `build.env`、[backend/uv.toml](../backend/uv.toml) 默认源。源地址禁止包含凭据。

```sh
python scripts/package_skill.py ./src/metrology --image agent-service-template-backend:local --wheelhouse ./wheels --output ./delivery/metrology/r2
```

输出必须是新的目录，与源目录互不包含。命令不拉取镜像。使用镜像基础 Python 的 pip 安装 wheel 到空 `vendor/`，由后端 `.venv/bin/python` 校验目标系统、架构、Python 主次版本、ABI 和依赖集合。所有检查通过后才发布完整目录，生成 `skill-package.json`。整包搬运，保留旧版供回退。不要复制准备机虚拟环境或修改现场虚拟环境。每个包各自保存依赖，不同包和版本中的相同库会重复占用磁盘。

## 失败和复验

- 缺 wheel 或版本冲突时，在匹配的 Linux 环境补齐兼容 wheel，另选新目录重做。缺失随包文件时重新交付完整包。现场不联网修补。
- 基础 Python 缺 pip、解释器或 ABI 不匹配时，检查准备机目标镜像。更换解释器或缺少原生扩展所需系统库时，先更新运行镜像，再重新制包验证。当前后端使用 Python 3.13。
- 发布前在目标环境单独运行经审核、无副作用的测试入口，核对模板、原生扩展和传递依赖。可在准备机运行下列专项。仅在允许访问批准源时另设 `SKILL_TEST_INDEX=1`，以实际下载并验证工作簿依赖。

```sh
SKILL_TEST_IMAGE=agent-service-template-backend:local python -B -m unittest discover -s scripts/tests -p skill_delivery.py -v
```
