# 📚 InteTool API 文档索引

> **Base URL**: `http://<host>:5000`（以实际部署为准）
> **Content-Type**: `application/json`
> 本目录为 InteTool 后端全部**已启用** HTTP 接口的官方文档，按 `app/routes/` 蓝图模块组织。
>
> 📖 项目概览与快速开始见 [`../README.md`](../README.md)；架构与机制见 [architecture.md](./architecture.md)，部署运维见 [deployment.md](./deployment.md)，开发约定见 [development.md](./development.md)。

---

## 一、文档目录

| 文档 | 模块（routes） | 接口前缀 | 说明 |
|------|---------------|----------|------|
| [auth_api.md](./auth_api.md) | `auth.py` | `/api/auth` | 登录认证、Token 与全局鉴权约定 ⭐ 必读 |
| [user_api.md](./user_api.md) | `user.py` | `/api` | 用户管理（个人信息、管理员 CRUD、启停用、凭据邮件通知） |
| [smtp_api.md](./smtp_api.md) | `smtp.py` | `/api/smtp-settings` | SMTP 发信配置管理 + 测试发信（仅 admin；凭据邮件触发配置）🆕 |
| [cloud_account_api.md](./cloud_account_api.md) | `cloud_account.py` | `/api/cloud-accounts` | 多云账号（AK/SK）管理 |
| [cloud_tool_api.md](./cloud_tool_api.md) | `cloud_tool.py` | `/api/cloud-tools` | 云工具：地域列表、RAM 用户批量查询、IP 定位与实例查询 |
| [cloud_monitor_api.md](./cloud_monitor_api.md) | `cloud_monitor.py` | `/api/cloud-monitor` | 云监控：共享带宽包与 EIP 带宽排行 |
| [cloud_resource_api.md](./cloud_resource_api.md) | `cloud_resource.py` | `/api/resources` | 云资产清单：后台同步任务、资产分页/概览（当前支持阿里云，四云逐云交付）🆕 |
| [alarm_rule_api.md](./alarm_rule_api.md) | `alarm_rule.py` | `/api/alarm-rules` | 告警规则清单 + 规则×资源关联展开（scope 归一），扫描输入数据（当前支持阿里云）🆕 |
| [alarm_scan_api.md](./alarm_scan_api.md) | `alarm_scan.py` | `/api/scans`、`/api/scan-profiles`、`/api/alarm-ns-type-map`、`/api/scan-schedules`、`/api/scan-shields` | 未配告警规则扫描：扫描任务/结果、profile 过滤配置、Namespace↔类型映射、定时扫描计划、资源屏蔽处置闭环 🆕 |
| [oper_group_api.md](./oper_group_api.md) | `oper_group.py` | `/api/oper-groups` | 运维组管理 |
| [remote_host_api.md](./remote_host_api.md) | `remote_host.py` | `/api/remotehosts` | 远程主机凭证管理 + 远程 `/etc/hosts` 增删查 |
| [email_forwarder_api.md](./email_forwarder_api.md) | `email_forwarder.py` | `/api` | 邮箱、转发/屏蔽规则、通知机器人（2026-11-18 已按代码全文重写实测核对） |
| [scheduler_api.md](./scheduler_api.md) | `scheduler.py` | `/api/scheduler` | 进程内调度器配置：邮件轮询开关/间隔/错误通知机器人（PUT 即时生效；恢复立即重跑/不并发不堆积语义见文档）🆕 |
| [op_system_api.md](./op_system_api.md) | `op_system.py` | `/api/op-system` | 旧 OP 资产系统主机查询、ping/DNS 拨测 |
| [op_system_tag_design.md](./op_system_tag_design.md) | 设计文档 | — | OP 资产标签系统设计（字典 + 按 key JSON，Fseries 关联） 🚧 待实施 |
| [system_api.md](./system_api.md) | `health.py` | `/` | 系统接口：健康检查 |

### 架构与开发文档（非接口）

| 文档 | 内容 |
|------|------|
| [architecture.md](./architecture.md) | 分层架构、应用启动流程、横切机制、外部依赖、目录详解 |
| [deployment.md](./deployment.md) | 部署形态、启动模式、数据库初始化、生产注意事项 |
| [development.md](./development.md) | 新增模块五层 SOP、编码红线、契约变更流程、测试 |
| [../CHANGELOG.md](../CHANGELOG.md) | 变更日志与前端对接公告（含破坏性变更） |
| [../tests/README.md](../tests/README.md) | 测试三层策略与隔离约定 |

---

## 二、全量接口速查表（已启用）

> 鉴权列说明：🔓 公开无需登录；🔑 需 `Authorization: Bearer <token>`；括号内为角色限制。

### auth（认证）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/auth` | 🔓 | 登录，获取 Token |

### user（用户管理）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/me` | 🔑（全角色） | 获取当前用户信息 |
| PUT | `/api/me` | 🔑（全角色） | 修改当前用户资料 |
| PUT | `/api/me/password` | 🔑（全角色） | 修改自己的密码 |
| GET | `/api/users/<user_id>` | 🔑（全角色） | 按 ID 查用户 |
| GET | `/api/admin/users` | 🔑（admin/oper/user） | 分页查询用户列表 |
| POST | `/api/admin/users` | 🔑（admin/oper） | 创建用户 |
| PUT | `/api/admin/users/<user_id>` | 🔑（admin） | 管理员修改用户资料 |
| PUT | `/api/admin/users/<user_id>/password` | 🔑（admin） | 管理员重置用户密码 |
| POST | `/api/admin/users/<user_id>/deactivate` | 🔑（admin） | 停用用户 |
| POST | `/api/admin/users/<user_id>/activate` | 🔑（admin） | 启用用户 |
| DELETE | `/api/admin/users/<user_id>` | 🔑（admin） | 永久删除用户 |

### smtp（SMTP 发信配置，详见 smtp_api.md）🆕
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/smtp-settings` | 🔑（admin） | 分页查询发信配置（可按 is_active 过滤） |
| POST | `/api/smtp-settings` | 🔑（admin） | 创建发信配置（密码加密存储、不回显） |
| PUT | `/api/smtp-settings/<setting_id>` | 🔑（admin） | 更新发信配置（空密码 = 未修改） |
| DELETE | `/api/smtp-settings/<setting_id>` | 🔑（admin） | 硬删除发信配置 |
| POST | `/api/smtp-settings/<setting_id>/test` | 🔑（admin） | 同步测试发信 |

### cloud-accounts（云账号管理）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/cloud-accounts` | 🔑（全角色） | 分页查询云账号（不含 AK/SK） |
| GET | `/api/cloud-accounts/<account_id>` | 🔑（admin/oper） | 查询单个云账号 |
| POST | `/api/cloud-accounts` | 🔑（admin） | 创建云账号 |
| PUT | `/api/cloud-accounts/<account_id>` | 🔑（admin） | 更新云账号 |
| DELETE | `/api/cloud-accounts/<account_id>` | 🔑（admin） | 删除云账号 |

### cloud-tools（云工具）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/cloud-tools/aliyun/regions` | 🔓 | 阿里云地域列表（启动时缓存） |
| GET | `/api/cloud-tools/volcengine/regions` | 🔑（全角色） | 火山云地域列表（实时调用） |
| POST | `/api/cloud-tools/ram/users/batch` | 🔑（admin/oper） | 多账号批量查询 RAM/IAM 子用户 |
| POST | `/api/cloud-tools/ip/instances` | 🔑（全角色） | 查询 EIP/IPv6 实例详情（仅阿里云） |
| POST | `/api/cloud-tools/ip/location/batch` | 🔑（全角色） | 批量 IP 定位（反查账号/地域） |
| POST | `/api/cloud-tools/ip/location/batch-with-details` | 🔑（全角色） | 批量 IP 定位 + 自动拉取实例详情 |

### cloud_monitor（云监控，详见 cloud_monitor_api.md）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/cloud-monitor/bandwidth-rank` | 🔑（全角色） | 带宽包内 EIP 带宽排行 |
| POST | `/api/cloud-monitor/packages` | 🔑（全角色） | 共享带宽包列表 |

### cloud_resource（云资产清单，详见 cloud_resource_api.md）🆕
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/resources/sync` | 🔑（admin/oper） | 发起资产刷新（后台任务，202 返回任务行） |
| GET | `/api/resources/syncs` | 🔑（全角色） | 同步历史列表 |
| GET | `/api/resources/syncs/<sync_id>` | 🔑（全角色） | 同步任务详情（轮询端点） |
| POST | `/api/resources/syncs/<sync_id>/cancel` | 🔑（admin/oper） | 协作式取消同步 |
| GET | `/api/resources/summary` | 🔑（全角色） | 资产概览（类型/地域计数 + 最近可用同步；支持列表同语义筛选，分布图联动） |
| GET | `/api/resources` | 🔑（全角色） | 资产明细分页（类型/地域多值 IN 筛选、关键字/active-gone 筛选） |

### alarm_rule（告警规则，详见 alarm_rule_api.md）🆕
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/alarm-rules/sync` | 🔑（admin/oper） | 发起规则+关联展开同步（后台任务，202 返回任务行） |
| GET | `/api/alarm-rules/syncs` | 🔑（全角色） | 同步历史列表 |
| GET | `/api/alarm-rules/syncs/<sync_id>` | 🔑（全角色） | 同步任务详情（轮询端点，含 scope_counts/warning） |
| POST | `/api/alarm-rules/syncs/<sync_id>/cancel` | 🔑（admin/oper） | 协作式取消同步 |
| GET | `/api/alarm-rules` | 🔑（全角色） | 规则分页（namespace/keyword/enabled 筛选） |

### alarm_scan（告警扫描，详见 alarm_scan_api.md）🆕
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/scans` | 🔑（admin/oper） | 发起扫描（后台任务，202；前置：账号已有可用资产+规则同步） |
| GET | `/api/scans` | 🔑（全角色） | 扫描历史列表 |
| GET | `/api/scans/<scan_id>` | 🔑（全角色） | 扫描详情（轮询端点，含 stats 统计与 disposition_summary 三桶） |
| POST | `/api/scans/<scan_id>/cancel` | 🔑（admin/oper） | 协作式取消 |
| GET | `/api/scans/<scan_id>/findings` | 🔑（全角色） | 结果明细分页（finding_type/type/region/keyword/disposition 筛选；默认隐藏已屏蔽） |
| GET | `/api/scans/<scan_id>/export` | 🔑（全角色） | 导出结果 Excel（文件流，两个工作表：明细+统计） |
| GET | `/api/scan-profiles` | 🔑（全角色） | profile 列表 |
| POST | `/api/scan-profiles` | 🔑（admin） | 创建 profile |
| PUT | `/api/scan-profiles/<id>` | 🔑（admin） | 更新 profile |
| DELETE | `/api/scan-profiles/<id>` | 🔑（admin） | 删除 profile |
| GET | `/api/alarm-ns-type-map` | 🔑（全角色） | Namespace↔类型映射列表 |
| POST | `/api/alarm-ns-type-map` | 🔑（admin） | 新增映射 |
| PUT | `/api/alarm-ns-type-map/<id>` | 🔑（admin） | 修改映射 |
| DELETE | `/api/alarm-ns-type-map/<id>` | 🔑（admin） | 删除映射 |
| GET | `/api/scan-shields` | 🔑（全角色） | 资源屏蔽列表（账号/status 筛选；status 支持派生 expired） |
| POST | `/api/scan-shields` | 🔑（admin/oper） | 创建屏蔽（upsert 复活语义，201） |
| PUT | `/api/scan-shields/<id>` | 🔑（admin/oper） | 更新屏蔽（expires_at 显式 null = 永久） |
| DELETE | `/api/scan-shields/<id>` | 🔑（admin/oper） | 手动解除（软删置 revoked，幂等） |

### oper-groups（运维组）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/oper-groups` | 🔓 | 分页查询运维组 |
| GET | `/api/oper-groups/<gid>` | 🔓 | 查询单个运维组 |
| POST | `/api/oper-groups` | 🔑（user/oper/admin） | 创建运维组 |
| PUT | `/api/oper-groups/<gid>` | 🔑（user/oper/admin） | 更新运维组 |
| DELETE | `/api/oper-groups/<gid>` | 🔑（user/oper/admin） | 删除运维组 |

### remotehosts（远程主机 & /etc/hosts）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/remotehosts` | 🔓 | 分页查询主机凭证列表 |
| GET | `/api/remotehosts/<host_id>` | 🔓 | 查询单个主机凭证 |
| POST | `/api/remotehosts` | 🔑（oper/admin） | 创建主机凭证 |
| PUT | `/api/remotehosts/<host_id>` | 🔑（oper/admin） | 更新主机凭证 |
| DELETE | `/api/remotehosts/<host_id>` | 🔑（oper/admin） | 删除主机凭证 |
| POST | `/api/remotehosts/read` | 🔑（oper/admin） | 分页读取远程 `/etc/hosts` |
| POST | `/api/remotehosts/bulk-add` | 🔑（oper/admin） | 批量添加 hosts 记录 |
| POST | `/api/remotehosts/bulk-delete` | 🔑（oper/admin） | 批量删除 hosts 记录 |
| POST | `/api/remotehosts/search` | 🔑（全角色） | 单条件搜索 hosts 记录 |
| POST | `/api/remotehosts/batch-search` | 🔑（oper/admin） | 批量 IP/主机名搜索 hosts 记录 |

### email_forwarder（邮箱 / 转发 / 屏蔽 / 通知机器人）
> 本表与 `email_forwarder_api.md`（2026-11-18 全文重写）一致；字段结构、错误码与实现缺陷详见该文档。

| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/mailboxes`、`/api/mailboxes/<id>` | 🔑（全角色） | 邮箱查询 |
| POST/PUT/DELETE | `/api/mailboxes[/<id>]` | 🔑（oper/admin） | 邮箱增改删 |
| GET | `/api/notification-bots[/<id>]` | 🔑（全角色） | 通知机器人查询 |
| POST/PUT/DELETE | `/api/notification-bots[/<id>]` | 🔑（oper/admin） | 通知机器人增改删 |
| GET | `/api/forward-rules[/<id>]` | 🔑（全角色） | 转发规则查询 |
| POST/PUT/DELETE | `/api/forward-rules[/<id>]` | 🔑（oper/admin） | 转发规则增改删 |
| GET | `/api/shield-rules[/<id>]` | 🔑（全角色） | 屏蔽规则查询 |
| POST/PUT/DELETE | `/api/shield-rules[/<id>]` | 🔑（仅需登录，角色限制当前被注释） | 屏蔽规则增改删 |
| DELETE | `/api/shield-rules/cleanup-expired` | 🔑（oper/admin） | 清理过期屏蔽规则 |

### op-system（OP 资产查询，详见 op_system_api.md）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| POST | `/api/op-system/hosts/by-names` 等 | 🔑 | 主机名/公网 IP/序列号/IPv6/用途/节点查询 |
| GET | `/api/op-system/nodes` | 🔑 | 节点（机房）字典 |
| POST | `/api/op-system/hosts/ping` | 🔑 | 批量 ping 拨测 |
| POST | `/api/op-system/hosts/dns-check` | 🔑 | 批量 DNS 解析检查 |

### system（系统接口）
| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/health` | 🔓 | 健康检查 |

> cloud-monitor 两接口自 2026-11-28 起强制鉴权（🔑 全角色；原 🔓 公开，⚠️ 破坏性变更，前端需携带 Token）。
> 历史路径 `/api/bwp/v2`、`/api/bwp/packages` 已于 2026-11-21 更名为上述路径（⚠️ 破坏性变更，字段结构不变，前端仅需改 URL）。
> 2026-11-28：排行端点 `/api/cloud-monitor` 子路径化为 `/api/cloud-monitor/bandwidth-rank`（模块根不再映射功能；⚠️ 破坏性变更，仅 URL 变）；同日起两接口强制鉴权（🔑 全角色）。

---

## 三、未启用模块

当前无未启用模块。（原 `routes/main.py` 首页模板渲染、`routes/log_viewer.py` 日志查看占位已分别于 2026-11-18 / 2026-11-21 删除。）

> 应用启动时自动扫描 `app/routes/*.py`，凡定义 `bp = Blueprint(...)` 的模块均被注册；
> 新增模块放入该目录并定义 `bp` 即自动生效，无需手工注册。

---

## 四、通用约定

### 4.1 统一响应外壳

除文件下载等特殊接口外，所有接口返回统一 JSON 结构：

```json
{
  "code": "success",
  "message": "Success",
  "data": { },
  "trace_id": "5941dff21377"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `code` | string | 业务状态码。成功为 `"success"`；失败为错误码（见 4.4） |
| `message` | string | 人类可读提示 |
| `data` | object \| null | 业务数据，出错时为 `null` |
| `trace_id` | string | 链路追踪 ID（可由请求头 `X-Trace-ID` 透传），排查问题时请提供 |

> 早期文档（email_forwarder / op_system）中 `code: "200"` 的写法为历史版本，
> 当前实现成功时统一返回 `code: "success"`，HTTP 状态码为 200。

### 4.2 分页响应

使用 `api_response_pagination` 的接口（user 列表、cloud-accounts 列表）返回：

```json
{
  "code": "success",
  "message": "Success",
  "data": {
    "items": [ ],
    "pagination": { "page": 1, "per_page": 20, "total": 135, "total_pages": 7 }
  },
  "trace_id": "..."
}
```

个别模块（oper_group、remote_host）分页结构略有差异，以各自文档为准。

### 4.3 认证与角色

- 登录后获得 JWT Token（HS256，有效期 **24 小时**），请求头携带：`Authorization: Bearer <token>`
- 角色体系：`admin`（管理员）> `oper`（运维）> `user`（普通用户）> `guest`（访客）
- 详细约定见 [auth_api.md](./auth_api.md)

### 4.4 全局错误码表

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 400 | `Invalid_Request` | 缺少 JSON body |
| 400 | `Validation_Error` | Pydantic/业务参数校验失败 |
| 400 | `Invalid_Params` / `Missing_Params` / `Missing_Query` / `Invalid_Input` | 路由层参数错误（个别模块） |
| 400 | `SSH_Auth_Failed` | SSH 认证失败（凭证过期等） |
| 401 | `Missing_Token` | 未携带 Authorization 头 |
| 401 | `Invalid_Token` | Token 无效或已过期 |
| 401 | `Login_Failed` | 用户名或密码错误 |
| 403 | `Account_Disabled` | 账号已停用或删除 |
| 403 | `Insufficient_Permission` / `Insufficient_Permissions` | 角色权限不足 |
| 403 | `Forbidden` | 其他禁止访问 |
| 404 | `Resource_Not_Found` | 资源不存在 |
| 404 | `HTTP_404` | URL 不存在（Werkzeug 层） |
| 405 | `HTTP_405` | Method 不允许 |
| 409 | `Conflict` | 唯一性冲突（重复创建等） |
| 503 | `Service_Unavailable` | 数据库/SSH 等基础设施故障 |
| 500 | `Internal_Error` | 未预期的服务内部异常 |

错误响应示例：

```json
{
  "code": "Resource_Not_Found",
  "message": "CloudAccount with ID 99 not found",
  "data": null,
  "trace_id": "c68c77082209"
}
```

### 4.5 其他通用约定

1. **审计日志**: 写操作（创建/更新/删除/批量变更）及敏感查询均通过 `log_user_action` 记录操作人、目标资源与结果。
2. **事务**: 标注 `@with_transaction` 的写接口在异常时自动回滚。
3. **敏感字段不回显**: 用户密码、云账号 AK/SK、远程主机 SSH 密码在任何响应中均**不返回**。
4. **时间格式**: 所有时间字段为带 UTC 偏移的 ISO 8601 字符串（如 `2026-09-24T10:00:00+00:00`，值为 UTC，前端 `new Date()` 自动转本地时区显示）或 `null`。
