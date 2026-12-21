# 03 业务标签校验与正式源码归档

Status: done

**负责人**　release 实施代理

**What to build**　从同一业务版本独立生成正式源码包，与镜像发布及本地工作区打包分开。

**Blocked by**　None

**接口和验证**　见[设计](../design.md)第 03 节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS04 标签、挂载、版本与冲突验证
- [x] SS05 验证独立源码包、清单、资源及排除项和旧发布接口

## 验证记录

Windows，Python 3.13，临时业务仓 `equipment-agent` 1.0.0。从 `backend/` 运行 `python -B -m pytest -p no:cacheprovider -q scripts/tests/test_release.py tests/framework/test_build_artifact.py::test_build_deployable_archive -k "not real_image_delivery"`，16 项通过，排除 1 项真实 Docker 验收。

- SS04 通过独立仓与嵌套挂载目录、仓级和服务级标签验证。比对同一提交的源码包清单与模拟 Docker 镜像标签。脏工作区、标签与 HEAD 不符、挂载目录或版本不符、基线提交无效均被拒绝。重复导出复用内容相同的包，冲突保留原文件。仅导出不推送。
- SS05 通过真实 Git 和 uv 离线校验，部署素材用夹具。解包核对提示词、迁移、其他业务资源、依赖与清单、脚本权限和 LF，排除开发脚本、私有配置、运行目录、相邻工程及默认校验文件。缺部署模板、示例含凭据或锁失配时拒绝发布。镜像发布参数沿用原调用。工作区构建入口调整见[工单 01](01-dev.md)。

本单只覆盖离线发布接口。真实部署素材和镜像配套文件由 04、05 提供，Linux 实机集成证据由 06 登记。
