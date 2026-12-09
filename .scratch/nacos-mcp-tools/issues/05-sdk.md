# 官方 SDK 注册适配器

Status: ready-for-agent

Blocked by: 无

负责人：注册发现。按[设计](../design.md)的模块与接口、数据结构、启动与退出、断连回退实现依赖、配置、NacosRegistry 和适配器测试。

与 06、07 共用接口。registry.namespace 为命名空间，watch_service 的 key 为 (namespace, name, version) 元组。watch_bindings、watch_service 接收 async on_change(event="changed")，连接事件为 "disconnected"、"reconnected"。RegistryError.retryable 表示可重试，只有 RegistryError.transient=True 或超时允许沿用可信结果。

- [ ] SDK 依赖锁定，验证双客户端参数、监听、精确查询和取消订阅。
- [ ] 验证认证错误、临时断连、缓存隔离和资源释放。
