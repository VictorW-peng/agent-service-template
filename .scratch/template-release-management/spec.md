# 模板版本与发布

Status: done

模板维护者从远端 main 选择已验证提交发布功能版本。GitHub 默认分支 stable 提供最新正式版，业务团队通过 Use this template 创建独立仓库并保留创建版本与当前基线。业务团队审查并合入模板差异，自行打业务版本标签、交付可部署镜像。

已有能力、规划能力以及每个正式版本的变更说明独立维护。完整操作步骤见[发布指南](../../docs/releases/README.md)，仓库边界见[架构决策](../../docs/adr/0001-independent-template-releases.md)。

## 验收

2026-12-08，用户确认本机验证完成，关闭本规格。

- [x] 在本地独立 Git 仓库核对指定 main 历史提交、标签冲突、发布中断后重试和 stable 指向。GitHub Release 接口由测试替身提供。
- GitHub 实网建仓与发布验收已由用户取消。
- [x] 用独立根提交创建业务应用，验证初始化不可覆盖、三方合并、二进制变更、增删文件、业务定制保留、冲突解决和升级确认。
- [x] 后端离线单测、前端构建与浏览器测试通过，覆盖健康接口、页面回退、API 与资源 404、JSON/SSE、工具调用和追问。
- [x] 在 WSL Docker 上使用最小测试镜像验证业务 tag 构建、重复运行、导出、移除和重新导入，导入前后镜像标识一致。
- [x] 在 WSL CentOS 10 的本机 registry:2 推送、移除并拉取完整业务镜像，再次移除并从压缩包导入；两次取得的镜像标识都与构建产物一致。
- [x] 对拉取和离线导入的镜像分别运行 Linux Docker Compose，检查映射端口、健康信息、页面与静态资源。使用确定性模型端点通过部署 API 验证 JSON、SSE 和真实本地时间工具。

执行命令为后端的 `uv run --locked python -m unittest discover -s tests`（5 项）、前端的 `npm run build` 与 `npm run test:e2e`（5 项），以及根目录的 `python -m unittest discover -s scripts/tests`（开启完整镜像验收后 3 项）。镜像测试使用 `RUN_IMAGE_RELEASE_TEST=1`、`RUN_FULL_IMAGE_RELEASE_TEST=1`、`AGENT_DOCKER_WSL=1` 和 `TEST_IMAGE_REGISTRY=127.0.0.1:18742`。本机容器构建通过可访问的 npm 和 PyPI 镜像安装锁定依赖。
