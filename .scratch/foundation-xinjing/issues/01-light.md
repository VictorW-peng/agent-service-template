# 01 · 轻量应用首跳、授权和关联

Status: done

Blocked by: 无。沿用[接口约定](../design.md#挂载与分工)，02 的配置可先用结构化替身。

## 交付与顺序

业务负责人独占 `backend/app/business/light/`（除 `settings.py`）、`backend/tests/business/test_xinjing_light.py`、`backend/tests/business/test_xinjing_database.py`、必要的 `test_light_database.py` 迁移断言和本单。不得修改第四批记录或公共运行层。

1. 按[换人流程](../design.md#先验签再换人)先写首访、管理员开通、再次进入的红测。用临时 RSA 测试密钥、受控时钟、TestClient 和内存事务替身。新增独立首跳处理及两项管理路由，给 02 交付 `build_xinjing_router(settings)` 和 `verify_xinjing_admin(begin, settings)`，原路由按模式挂载。用锁内 PyJWT 验签。
2. 按[成员与关联](../design.md#成员与关联)用 `business_transaction`、异步连接及 `run_sync`，在 `db/versions/` 追加修订，更新运行元数据与授权声明。保留 `light_0001` 原状。部署说明提供首管预关联的受控事务样例和本地首管路径，保持原首管核验和单一数据库账号。
3. 提取共用签发步骤，保留本地错密锁定、验密版本与撤销顺序。限制本地登录和改密，保留管理动作前置授权及写入时复核。复用 [X1–X6](../../../../app-project-templates/.scratch/foundation-xinjing/spec.md) 的行为与模拟数据，不从相邻仓导入代码或样例。

## 验收

- [x] **X1–X3**　韩梅重复及并发首访仅一条待授权，无成员和登录。管理员用 `pending_id + expected_sub` 免密码开通，再次进入后同一成员可访问获授权台账。周琳同名不自动关联。用 `sub + member_id` 预关联，保留原角色与本人数据。验证分页、批量补来源和响应脱敏。
- [x] **X2**　同一摘要下错误主体、重复确认、并发抢占均 409 且无部分写入。拒绝本人、管理身份、停用、越权、混填、额外字段和无效角色。成功审计失败整体回滚，拒绝可追溯且无主体或凭据。
- [x] **X3–X4**　旧次有效时，待授权、拒绝、停用、错误均不撤旧或设置 Cookie。获准后仅撤实际旧次，撤销失败不签发、签发失败不复活。原引用失效，另一设备保持。票据过期不影响已签发会话，验证 72 小时、撤空角色、停用再启用与退出。
- [x] **X5–X6**　验证三种策略、异常基础角色、不回补授权、错签名和声明、明文干扰、重复或超长、预取与跨渠道。核对 303 及响应头。三环境测本地限权、入口关闭、纯芯境不可验密或改密、前缀保留与未接回归。
- [x] 离线验证空库及从 v1 升级的单头、表与序列声明、旧成员保留和两种首管通道。真实 PG 锁、唯一约束并发、DBA 脚本与重启由平台另验。

## 验证记录

2026-12-27，Windows，工作目录 `backend/`。临时 RSA 密钥、模拟声明、受控时钟、TestClient 与内存 SQLite。仅验证本单，未启动服务或接触真实票据。

- **先红后绿**　用 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_xinjing_light.py::test_pending_provision_and_reenter` 首先复现缺少 v2 迁移的 ImportError。加入修订和业务路由后同文件首例通过，覆盖登记、开通、再次进入、应用登录、台账和助手复核。
- **定向**　`.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_xinjing_light.py tests/business/test_xinjing_database.py` 分步通过 6 例、15 例。模拟并发首访在首次查询与登记之间插入竞争记录。锁定待授权行后同摘要错配 409，审计只保留内部编号和状态。验证审计失败回滚、三策略、无效和管理基础角色拒绝、停用、撤权、旧次撤销失败、签发失败及版本变化、固定期限、三环境本地限制和导航异常。
- **组合**　补充预检后另一事务抢占目标、身份和目的两组选项互斥、空列表与未选路由断言后，运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_xinjing_light.py tests/business/test_xinjing_database.py tests/business/test_light_application.py tests/business/test_light_database.py`，48 例通过，1 条既有 Nacos 依赖 Pydantic 弃用警告。覆盖空库顺序迁移、v1 原成员保留、单头、双唯一约束、授权声明和首管通道。未选仍 12 路径 14 操作。
- **交接**　从 `app.business.light` 导出 `build_xinjing_router(settings)` 和异步 `verify_xinjing_admin(begin, settings)`，02 按约定完成装配、预检、导出及代理交接。部署参见 [首管通道](../../../backend/app/business/light/README.md#可选芯境首管通道)。DBA 脚本仅静态核对，真实 PG 锁与并发、部署重启、代理和跨标签浏览器由平台另验。

## 第五批评审修复 L01–L04

2026-12-27，按平台确认的[共同设计](../../../../app-project-templates/.scratch/foundation-xinjing/design.md#从点击到落地)自验，待平台复验。只改本单业务、测试及记录，沿用现有迁移和依赖。

- [x] **L01、L03**　首跳验签后、成员预关联和唯一首管启动核验共用主体校验。DBA 预关联用 UTF8 库的字节长度和首尾空白检查，使用原值插入。1024 字节是应用模板的存储上限。多字节 1024 通过，1025、空值、NUL、首尾空白均被拒绝，无成员、关联、角色或登录写入。`expected_sub` 保留核实原文，超出存储上限的错配或带首尾空白的错配返回 409。选配导出用 `x-max-utf8-bytes`、格式和描述说明规则。
- [x] **L02**　坏票据记 400，签发前成员版本变化记 403，撤销或签发时内部异常记 500。均跳至固定 `#xj-error`，无异常原文、主体、票据或新 Cookie。撤销提交后签发失败仍保持旧次失效。
- [x] **L04**　锁定待授权记录 100 后，目标 987 不存在或创建 101 后成功审计失败回滚，独立拒绝审计均保留 100。直接预关联的相同失败场景无已核实目标时记空。成功记录按成员编号关联内部身份编号。

在 `backend/` 运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_xinjing_light.py tests/business/test_xinjing_database.py -k "subject or rejection_target or committed_revocation or administrator"`。修复前 14 例失败、3 例通过，复现非法预关联成功、首管误过、故障一律记 400 和错误审计目标等问题。第一轮修复后 17 例通过。

对齐选配导出并补成功审计断言后，运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_xinjing_light.py tests/business/test_xinjing_database.py tests/business/test_xinjing_composition.py::test_navigation_bounds tests/business/test_xinjing_composition.py::test_export_scopes`，33 例通过，1 条既有 Nacos 依赖弃用警告。复用非身份字段填充的签名票据，根路径和子路径均按 8192 字符通过、8193 拒绝。DBA 脚本仅静态核对原值写入、字节条件和与 Python 一致的空白字符集合。真实 PostgreSQL 执行、网关与芯境环境留平台另验。
