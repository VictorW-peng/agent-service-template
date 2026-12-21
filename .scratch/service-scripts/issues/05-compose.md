# 05 镜像发布配套文件与 Compose 部署

Status: done

**负责人**　compose 实施代理

**What to build**　在线和离线现场只凭同版部署文件和目标镜像完成部署。

**Blocked by**　02、03

**接口和验证**　见[设计](../design.md)第 05 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS04–05 镜像导出、仅推送配套文件和版本一致性
- [x] SS06 在线或离线准备、检查失败保护、上线不拉取不构建及持久卷复用

## 验证记录

以下均从 `backend/` 验证。工单覆盖离线接口和编排解析，真实镜像、运行中服务和持久化恢复由 06 单独登记。

- SS04–05 在 Windows、Python 3.13 执行 `python -B -m pytest -p no:cacheprovider -q scripts/tests/test_release.py scripts/tests/test_container.py -k "not real_image_delivery"`，19 项通过，排除真实 Docker 验收 1 项。临时 Git 仓 `equipment-agent` 1.0.0 使用 Docker 替身，核对嵌套与独立仓的标签、构建上下文、镜像标签和部署文件。仅导出、仅推送和两者兼选均验证，隐藏的工作区改动不进入交付物。重跑复用相同文件，冲突拒绝覆盖，错版镜像不生成新部署目录。
- SS06 在 WSL CentOS 10、Python 3.12 执行 `python3 -B -m unittest scripts.tests.test_compose_deploy`，3 项通过。Bash 在独立交付目录中使用 Docker 替身，验证在线拉取、离线导入、错误引用与标签拒绝、预检期间版本变化、配置变化和失败保护，以及上线强制重建、等待就绪和禁拉取禁构建。
- 在同一 Linux 环境以 Docker Compose v5.7.1 对 1.0.0、2.0.0 分别执行 `docker compose --env-file release.env -f compose.yaml config --format json`。项目和卷名保持 `equipment-agent`、`equipment-agent_agent-workspace`，镜像与健康探针匹配各自版本。生产配置只读挂载，文件内同名变量不影响回环端口 15002。未启动真实容器。
