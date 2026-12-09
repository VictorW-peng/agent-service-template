# 官方 SDK 注册适配器

Status: done

Blocked by: 无

负责人：注册发现。按[设计](../design.md)的模块与接口、数据结构、启动与退出、断连回退实现依赖、配置、NacosRegistry 和适配器测试。

与 06、07 共用接口。registry.namespace 为命名空间，watch_service 的 key 为 (namespace, name, version) 元组。watch_bindings、watch_service 接收 async on_change(event="changed")，连接事件为 "disconnected"、"reconnected"。RegistryError.retryable 表示可重试，只有 RegistryError.transient=True 或超时允许沿用可信结果。

- [x] SDK 依赖锁定，验证双客户端参数、监听、精确查询和取消订阅。
- [x] 验证认证错误、临时断连、缓存隔离和资源释放。

2026-12-09 在 `backend/` 离线验收。`uv lock --check` 通过，锁定 `nacos-sdk-python==3.2.0`。`uv run --locked python -B -m unittest discover -s tests -p test_nacos.py` 的 13 项测试通过。测试使用 SDK 客户端替身检查参数和监听身份，并在网络边界模拟登录和 gRPC，运行真实 SDK 的配置读取、精确版本订阅、取消与回滚。覆盖登录缺少令牌、明确拒绝、临时断连、失败与取消、独立空缓存、旧回调失效、后台任务和日志处理器回收。

合入目录和调用工单后，`uv run --locked python -B -m unittest discover -s tests` 的 60 项测试通过。部署与现场验收见 [08](08-validation.md)。
