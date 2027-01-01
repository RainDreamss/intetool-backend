# 📬 邮件转发套件 API 文档（邮箱 / 通知机器人 / 转发规则 / 屏蔽规则）

> 对应模块 `app/routes/email_forwarder.py` / `app/services/email_forwarder_service.py` / `app/dao/email_forwarder_dao.py`。
> **Base URL**: `http://<host>:5000/api`（蓝图前缀 `/api`，**没有** `/email-forwarder` 二级前缀）
> **认证方式**: 全部接口需携带 `Authorization: Bearer <token>`（JWT，详见 [auth_api.md](./auth_api.md)）
> 🔒 **安全约定**: `imap_password`、bot `url`（webhook 含 access_token）、bot `secret`（加签密钥）库内均 Fernet 加密存储（2026-12-06 起）；`imap_password` 与 `secret` 任何响应不回显，`url` 行为不变仍回显。

本模块管理邮件转发引擎（平台内置轮询 `app/services/email_poll_service.py`；历史独立脚本已退役删除，git 历史可溯）的四类配置资源，关系如下：

```
mailbox（被监控邮箱）
 ├─ forward_rules（转发规则：命中条件 → 发通知到 bot）──→ notification_bot（钉钉/飞书/企微 webhook）
 └─ shield_rules（屏蔽规则：命中条件 + 失效时间，到期自动可清理）
```

本文档于 2026-11-18 依据当前代码全文重写并实测核对；与 [docs/README.md 速查表](./README.md#email_forwarder邮箱--转发--屏蔽--通知机器人) 一致。

---

## 0. 通用约定

### 0.1 统一响应外壳

成功（[docs/README.md 4.1](./README.md#四通用约定)）：

```json
{ "code": "success", "message": "成功", "data": { }, "trace_id": "5941dff21377" }
```

- 成功业务码是字符串 `"success"`（早期文档中的 `"200"` 为历史版本，已废弃）
- 创建成功 HTTP 状态码为 **201**，其余成功为 **200**；失败以 HTTP 状态码 + `code` 错误码表达（见第 5 节）
- 列表接口使用标准分页外壳：`data.items` + `data.pagination{page, per_page, total, total_pages}`

### 0.2 权限矩阵

| 接口组 | 查询 GET | 写操作 POST/PUT/DELETE |
|--------|----------|------------------------|
| `/api/mailboxes` | 🔑 任意登录角色 | 🔑 `oper` / `admin` |
| `/api/notification-bots` | 🔑 任意登录角色 | 🔑 `oper` / `admin` |
| `/api/forward-rules` | 🔑 任意登录角色 | 🔑 `oper` / `admin` |
| `/api/shield-rules` | 🔑 任意登录角色 | ⚠️ 任意登录角色（`@require_role(['oper','admin'])` 当前在代码中被注释，恢复后将收紧） |
| `DELETE /api/shield-rules/cleanup-expired` | — | 🔑 `oper` / `admin` |

角色不足 → 403 `Insufficient_Permissions`；未带/无效 Token → 401 `Missing_Token` / `Invalid_Token`。

### 0.3 分页与布尔查询参数

| 参数 | 说明 |
|------|------|
| `page` | 默认 1，≥ 1 |
| `per_page` | 默认 20，范围 1–100；越界 → 400 `Validation_Error`（`data.errors` 结构化返回，见 5.1） |
| `is_active`（mailboxes / forward-rules / shield-rules 列表） | 仅 `true` / `1` / `yes`（忽略大小写）视为真，**其余任何值都视为假**；不传 = 不过滤 |

列表默认排序：forward-rules 按 `exec_order` 升序；shield-rules 按 `created_at` 降序；mailboxes / notification-bots 无显式排序（不要依赖返回顺序）。

### 0.4 ⚠️ 时间字段格式（契约 vs 现状）

- **契约**：所有时间字段应为 ISO 8601 字符串或 `null`（[docs/README.md 4.5](./README.md#四通用约定)）；**请求入参**请按 ISO 8601 发送（如 `2026-12-31T23:59:59+08:00` 或 `2026-12-31T15:59:59Z`）。
- **现状实测**：本模块响应中的 `created_at` / `updated_at` / `last_check_at` / `end_time` 当前输出 **RFC 1123（GMT）** 字符串，如 `Wed, 18 Nov 2026 08:07:44 GMT`。根因是路由层 `model_dump()`（python 模式）泄漏 datetime 对象、由 Flask 默认 JSON provider 序列化，属全仓待统一修复的序列化技术债（`model_dump(mode="json")` 统一改造时同步落地）。
- 前端处理建议：用 `new Date(...)` / `dayjs(...)` 宽松解析（两种格式均可识别），勿按固定格式截断字符串。

### 0.5 资源对象

**邮箱对象（MailboxResponse）**

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主键 |
| `email_address` | string | 邮箱地址（唯一） |
| `description` | string \| null | 描述，≤ 256 字符 |
| `imap_server` | string | IMAP 服务器地址，如 `imap.example.com` |
| `imap_username` | string | IMAP 登录用户名 |
| `is_active` | bool | 是否启用监控 |
| `last_check_at` | string \| null | 上次检查时间（引擎写入；认证退避跳过期间不更新，属预期，见第 8 节） |
| `last_error` | string \| null | 最近一轮轮询失败摘要（≤ 500 字符，引擎写入；成功轮询后清空） |
| `auth_fail_count` | int | 连续 IMAP 认证失败次数（退避计数，默认 0；仅登录/认证阶段被服务器拒绝时累加，成功登录清零） |
| `next_retry_at` | string \| null | 认证失败退避的下一可重试时间（UTC，带 `+00:00` 或 `null`；非退避期为 `null`，当前时间早于该值时轮询跳过该邮箱） |
| `created_at` / `updated_at` | string | 见 0.4 |

> `imap_password` 仅入不出，任何响应不回显。

**通知机器人对象（NotificationBotResponse）**

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主键 |
| `name` | string | 机器人名称（≤ 100，允许中文/字母/数字/下划线/空格/连字符） |
| `bot_type` | string | `dingtalk` \| `feishu` \| `wecom` |
| `url` | string | Webhook URL（全局唯一） |
| `has_secret` | bool | 是否已配置加签密钥 |
| `secret` | null | 恒为 `null`（密钥值不回显，清空方式见 2.4） |
| `max_message_bytes` | int | 单条消息最大字节数，默认 2500 |
| `created_at` | string | 见 0.4 |

**转发规则对象（ForwardRuleResponse）**

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主键 |
| `rule_name` | string | 规则名（≤ 100，字符集同 bot name） |
| `mailbox_id` | int | 所属邮箱（外键） |
| `exec_order` | int | 执行顺序，越小越先执行；`(mailbox_id, exec_order)` 联合唯一 |
| `from_contain` / `from_not_contain` | string \| null | 发件人包含/排除关键字（≤ 500，大小写不敏感子串匹配） |
| `to_contain` / `to_not_contain` | string \| null | 收件人 |
| `cc_contain` / `cc_not_contain` | string \| null | 抄送 |
| `subject_contain` / `subject_not_contain` | string \| null | 主题 |
| `body_contain` / `body_not_contain` | string \| null | 正文 |
| `at_mobiles` | string[] \| null | 通知时 @ 的手机号列表（≤ 20 个） |
| `enable_translator` | bool | 通知前是否翻译邮件正文，默认 `false` |
| `is_break` | bool | 命中后是否终止后续规则匹配，默认 `false` |
| `is_active` | bool | 启用开关，默认 `true` |
| `bot_id` | int | 通知目标机器人（外键） |
| `created_at` / `updated_at` | string | 见 0.4 |

**屏蔽规则对象（ShieldRuleResponse）**

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主键 |
| `mailbox_id` | int | 所属邮箱（外键） |
| `end_time` | string | 规则失效时间（到期后可被 cleanup 清理） |
| `is_active` | bool | 启用开关，默认 `true` |
| `from_contain` / `from_not_contain` / `to_contain` / `to_not_contain` / `cc_contain` / `cc_not_contain` / `subject_contain` / `subject_not_contain` / `body_contain` / `body_not_contain` | string \| null | 匹配条件，同转发规则（≤ 500） |
| `created_at` / `updated_at` | string | 见 0.4 |

### 0.6 入参校验规则汇总

| 字段 | 规则 |
|------|------|
| 匹配条件类（`*_contain` / `*_not_contain`） | 可选，≤ 500 字符，自动去首尾空白；空串按 `null` 处理 |
| `rule_name` / bot `name` | 必填（创建），≤ 100，正则 `^[\w一-龥\s-]{1,100}$` |
| `bot_type` | 仅 `dingtalk` / `feishu` / `wecom` |
| `url` | 合法 http/https URL（Pydantic `HttpUrl`），≤ 500 字符，全局唯一（加密存储，查重为解密比对） |
| bot `secret` | 可选，≤ 256 字符；加密存储，不回显 |
| `max_message_bytes` | 100–65536，默认 2500 |
| `email_address` | 合法邮箱地址（Pydantic `EmailStr`），全局唯一 |
| `imap_server` / `imap_username` / `imap_password` | 创建时必填非空（自动去首尾空白），各 ≤ 256 字符；`imap_password` 加密存储、不回显 |
| `description` | ≤ 256 字符 |
| `end_time` | 必填，ISO 8601 时间字符串 |
| `at_mobiles` | 字符串数组，每项非空，≤ 20 项 |

校验失败统一返回 400 `Validation_Error` + 结构化 `data.errors`（见 5.1）。

### 0.7 PUT 局部更新中的 `null`（实测通则，适用各组更新接口）

- 更新入参 schema 对显式 `null` **一律放行**（各字段均为 `Optional`）；
- 对**可空字段**显式传 `null` = 清空该字段，正常生效：转发/屏蔽规则的 10 个匹配条件、`description`、`at_mobiles`、bot `secret`（传 `null` 即清密钥，`has_secret` 转 `false`，实测有效）；
- 对**必填列**（`imap_server` / `imap_username` / `imap_password` / `email_address` / `url` / `name` / `rule_name` / `bot_id` / `exec_order` / `end_time` / `is_*` 等）传 `null` 属非法操作，会失败且失败形态随字段不统一：多数在响应模型校验阶段即 400 `Validation_Error`（`type` 为 `string_type` / `integer_type` / `datetime_type` 等），少数（如 `imap_password`、`enable_translator`）到事务提交时才暴露为 500 `Internal_Error`（已知缺陷，修复挂技术债）；
- 两种失败事务均回滚，原数据不被破坏（实测验证）；前端应保证必填字段不传 `null`。

---

## 1. 邮箱（Mailboxes）

### 1.1 分页查询邮箱列表

- **URL**: ``（完整路径 `/api/mailboxes`）
- **Method**: `GET` ｜ **权限**: 🔑 任意登录角色

**Query 参数**: `page`、`per_page`（0.3）、`email_address`（模糊匹配，忽略大小写）、`is_active`（0.3）

**Response**: `data.items` 为邮箱对象数组 + 标准 `pagination`。

### 1.2 查询单个邮箱

- **URL**: `/<mailbox_id>` ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色
- `mailbox_id` 须为正整数路径参数；不存在 → 404 `Resource_Not_Found`

### 1.3 创建邮箱

- **URL**: ``（完整路径 `/api/mailboxes`） ｜ **Method**: `POST` ｜ **权限**: 🔑 `oper` / `admin`

**Body**:

```json
{
  "email_address": "ops@example.com",
  "description": "监控邮箱",
  "imap_server": "imap.example.com",
  "imap_username": "ops@example.com",
  "imap_password": "<IMAP 授权密码>",
  "is_active": true
}
```

| 参数 | 必填 | 说明 |
|------|:----:|------|
| `email_address` | ✅ | 唯一；重复 → 409 `Conflict` |
| `imap_server` / `imap_username` / `imap_password` | ✅ | 非空 |
| `description` | ❌ | ≤ 256 |
| `is_active` | ❌ | 默认 `true` |

**Response**: HTTP **201**，`data` 为邮箱对象（不含密码）。

### 1.4 更新邮箱

- **URL**: `/<mailbox_id>` ｜ **Method**: `PUT` ｜ **权限**: 🔑 `oper` / `admin`

**Body**（均可选，只传需修改字段）:

```json
{ "imap_server": "imap2.example.com", "is_active": false }
```

- **可更新字段**: `email_address` / `description` / `imap_server` / `imap_username` / `imap_password` / `is_active`
- **局部更新语义**（Pydantic `exclude_unset`）：未传的字段不动；显式传 `null` 会把可空字段清空，通则见 0.7
- 请求体为空 JSON `{}` → 400 `Validation_Error`（`请求体必须为 JSON`）；只传未知字段 → 200 返回原对象不变
- ⚠️ 已知缺陷：`email_address` 改成与别的邮箱重复时，冲突在事务提交时触发，实测返回 **500 `Internal_Error`**（而非 409），修复挂技术债
- **Response**: `data` 为更新后的邮箱对象；不存在 → 404

### 1.5 删除邮箱

- **URL**: `/<mailbox_id>` ｜ **Method**: `DELETE` ｜ **权限**: 🔑 `oper` / `admin`
- **说明**: 硬删除，`data` 返回**被删除的**邮箱对象（便于撤销提示）；不存在 → 404
- ⚠️ 被规则引用的邮箱请先删除相关 forward-rules / shield-rules：MySQL（启用外键）下直接删除会被拒绝（实测经 500 透出）；SQLite 开发库不强制外键，删除会成功但留下悬空引用

---

## 2. 通知机器人（Notification Bots）

### 2.1 分页查询机器人列表

- **URL**: ``（完整路径 `/api/notification-bots`） ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色

**Query 参数**: `page`、`per_page`、`bot_type`（精确匹配）、`name`（模糊匹配）

### 2.2 查询单个机器人

- **URL**: `/<bot_id>` ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色；不存在 → 404

### 2.3 创建机器人

- **URL**: ``（完整路径 `/api/notification-bots`） ｜ **Method**: `POST` ｜ **权限**: 🔑 `oper` / `admin`

**Body**:

```json
{
  "name": "告警群机器人",
  "bot_type": "dingtalk",
  "url": "https://oapi.dingtalk.com/robot/send?access_token=<你的token>",
  "secret": "SEC<你的加签密钥>",
  "max_message_bytes": 2500
}
```

| 参数 | 必填 | 说明 |
|------|:----:|------|
| `name` | ✅ | 见 0.6 |
| `bot_type` | ✅ | `dingtalk` / `feishu` / `wecom`，其余 → 400 |
| `url` | ✅ | ≤ 500 字符，加密存储；全局唯一（解密比对查重），重复 → 409 `Conflict` |
| `secret` | ❌ | ≤ 256 字符，加密存储；写入后不回显（仅 `has_secret`） |
| `max_message_bytes` | ❌ | 默认 2500，范围 100–65536 |

**Response**: HTTP **201**，`data` 为机器人对象。

### 2.4 更新机器人

- **URL**: `/<bot_id>` ｜ **Method**: `PUT` ｜ **权限**: 🔑 `oper` / `admin`
- **可更新字段**: `name` / `bot_type` / `url` / `secret` / `max_message_bytes`，局部更新语义见 0.7
- **密钥管理**：`secret` 不回显，判断是否已配置看 `has_secret`；传 `"secret": null` 即**清空**密钥（实测 `has_secret` 变为 `false`）
- `url` 改成与别的机器人重复 → 409 `Conflict`（2026-12-06 加密改造时由显式查重修复，此前实测为 500）
- **Response**: `data` 为更新后的机器人对象；不存在 → 404

### 2.5 删除机器人

- **URL**: `/<bot_id>` ｜ **Method**: `DELETE` ｜ **权限**: 🔑 `oper` / `admin`
- **说明**: 硬删除，`data` 为被删除对象；不存在 → 404
- ⚠️ 被 forward-rules 引用的机器人删除约束同 1.5，先删或改绑规则

---

## 3. 转发规则（Forward Rules）

规则由邮件转发引擎按 `exec_order` 从小到大依序匹配：所有传入的 `*_contain` / `*_not_contain` 条件须同时满足（AND 语义）才命中；命中后向 `bot_id` 对应机器人发送通知，`is_break=true` 时终止后续规则匹配。

### 3.1 分页查询某邮箱的转发规则

- **URL**: ``（完整路径 `/api/forward-rules`） ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色

**Query 参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `mailbox_id` | int | ✅ | **缺失 → 400 `Validation_Error`（`缺少必填参数 mailbox_id`）；非整数 → 400（`mailbox_id 必须为整数`）** |
| `rule_name`（本版新增） | string | ❌ | 按规则名做子串模糊匹配（大小写不敏感）；用户输入中的 `%` / `_` 按字面量匹配；≤ 200 字符，超长 → 400 `Validation_Error`。示例：`rule_name=fake-alert-rule` |
| `is_active` | bool | ❌ | 0.3 |
| `page` / `per_page` | int | ❌ | 0.3 |

**Response**: `data.items` 按 `exec_order` 升序。

### 3.2 查询单个转发规则

- **URL**: `/<rule_id>` ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色；不存在 → 404

### 3.3 创建转发规则

- **URL**: ``（完整路径 `/api/forward-rules`） ｜ **Method**: `POST` ｜ **权限**: 🔑 `oper` / `admin`

**Body**:

```json
{
  "mailbox_id": 1,
  "rule_name": "紧急告警转发",
  "exec_order": 10,
  "bot_id": 1,
  "subject_contain": "[ALERT]",
  "from_not_contain": "noreply@",
  "at_mobiles": ["13800000000"],
  "enable_translator": true,
  "is_break": false,
  "is_active": true
}
```

| 参数 | 必填 | 说明 |
|------|:----:|------|
| `mailbox_id` | ✅ | 所属邮箱 |
| `rule_name` | ✅ | 见 0.6 |
| `exec_order` | ✅ | 不传 → 400（`Field required`）；与同邮箱已有规则重复 → 409 `Conflict` |
| `bot_id` | ✅ | 机器人须已存在，否则 400 `Validation_Error`（`通知机器人不存在（ID：<n>）`） |
| 匹配条件 10 字段 | ❌ | 见 0.6 |
| `at_mobiles` | ❌ | 非空字符串数组，≤ 20 |
| `enable_translator` | ❌ | 默认 `false` |
| `is_break` / `is_active` | ❌ | 默认 `false` / `true` |

**Response**: HTTP **201**，`data` 为转发规则对象。

### 3.4 更新转发规则

- **URL**: `/<rule_id>` ｜ **Method**: `PUT` ｜ **权限**: 🔑 `oper` / `admin`

**Body**（均可选）: 除 `mailbox_id` 外全部字段可更新（规则不可换绑邮箱）。

- 局部更新语义见 0.7：显式传 `"subject_contain": null` 等可清空对应匹配条件（实测生效）
- ⚠️ 已知缺陷：`exec_order` 改成与同邮箱其他规则重复时实测返回 500（同 1.4）
- **Response**: `data` 为更新后的规则对象；不存在 → 404

### 3.5 删除转发规则

- **URL**: `/<rule_id>` ｜ **Method**: `DELETE` ｜ **权限**: 🔑 `oper` / `admin`
- **说明**: 硬删除，`data` 为被删除对象；不存在 → 404

---

## 4. 屏蔽规则（Shield Rules）

命中屏蔽规则（条件 AND 语义，同转发规则）的邮件不再转发通知。规则带 `end_time` 失效时间：过期后引擎不再应用，可通过 cleanup 接口批量物理删除。

> **注意**：本组写操作当前仅需登录（角色限制在 `app/routes/email_forwarder.py` 中被注释），任何角色可增改删；恢复限制后需 `oper` / `admin`。

### 4.1 分页查询某邮箱的屏蔽规则

- **URL**: ``（完整路径 `/api/shield-rules`） ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色

**Query 参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `mailbox_id` | int | ✅ | 规则同 3.1（缺失/非整数 → 400 `Validation_Error`） |
| `search`（本版新增） | string | ❌ | 对 10 个匹配条件字段（`from_contain` / `from_not_contain` / `to_contain` / `to_not_contain` / `cc_contain` / `cc_not_contain` / `subject_contain` / `subject_not_contain` / `body_contain` / `body_not_contain`）做 OR 子串模糊匹配（大小写不敏感）；用户输入中的 `%` / `_` 按字面量匹配；≤ 200 字符，超长 → 400 `Validation_Error`。示例：`search=fake-spam-keyword` |
| `is_active` | bool | ❌ | 0.3 |
| `page` / `per_page` | int | ❌ | 0.3 |

**Response**: `data.items` 按 `created_at` 降序。

### 4.2 查询单个屏蔽规则

- **URL**: `/<rule_id>` ｜ **Method**: `GET` ｜ **权限**: 🔑 任意登录角色；不存在 → 404

### 4.3 创建屏蔽规则

- **URL**: ``（完整路径 `/api/shield-rules`） ｜ **Method**: `POST` ｜ **权限**: 🔑 任意登录角色（见上）

**Body**:

```json
{
  "mailbox_id": 1,
  "end_time": "2026-12-31T23:59:59+08:00",
  "from_contain": "spam@",
  "subject_not_contain": "验证码",
  "is_active": true
}
```

| 参数 | 必填 | 说明 |
|------|:----:|------|
| `mailbox_id` | ✅ | 所属邮箱 |
| `end_time` | ✅ | ISO 8601；非法格式 → 400 `Validation_Error` |
| 匹配条件 10 字段 | ❌ | 见 0.6 |
| `is_active` | ❌ | 默认 `true` |

**Response**: HTTP **201**，`data` 为屏蔽规则对象。

### 4.4 更新屏蔽规则

- **URL**: `/<rule_id>` ｜ **Method**: `PUT` ｜ **权限**: 🔑 任意登录角色（见上）
- **可更新字段**: `end_time` / 匹配条件 10 字段 / `is_active`（`mailbox_id` 不可改）；局部更新语义见 0.7
- **临时停用**一条规则传 `{"is_active": false}` 即可（无独立的 toggle 接口）
- **Response**: `data` 为更新后的对象；不存在 → 404

### 4.5 删除屏蔽规则

- **URL**: `/<rule_id>` ｜ **Method**: `DELETE` ｜ **权限**: 🔑 任意登录角色（见上）
- **说明**: 硬删除，`data` 为被删除对象；不存在 → 404

### 4.6 批量清理过期屏蔽规则

- **URL**: `/cleanup-expired`（完整路径 `/api/shield-rules/cleanup-expired`） ｜ **Method**: `DELETE` ｜ **权限**: 🔑 `oper` / `admin`
- **说明**: 物理删除所有 `end_time <= 当前时间(UTC)` 的屏蔽规则，跨全部邮箱
- **Response**:

```json
{ "code": "success", "data": { "deleted_count": 3 }, "message": "成功", "trace_id": "..." }
```

> ⚠️ 路由 `/api/shield-rules/active`（查询生效中规则）与 `PUT /api/shield-rules/{id}/toggle` **不存在**（早期文档虚构）。判断规则是否生效：`is_active == true` 且 `end_time` 未过期。

---

## 5. 错误码

### 5.1 Pydantic 校验错误的结构化返回

字段校验失败（缺字段、类型/格式/长度不符、分页越界等）统一 400，`data.errors` 逐项定位：

```json
{
  "code": "Validation_Error",
  "message": "per_page: Input should be greater than or equal to 1",
  "data": { "errors": [ { "field": "per_page", "message": "...", "type": "greater_than_equal" } ] },
  "trace_id": "..."
}
```

`type` 常见值：`missing`（必填缺失）、`value_error`（自定义 validator 拒绝）、`int_parsing` / `greater_than_equal` / `less_than_equal`（数值约束）、`url_parsing`（HttpUrl）。

### 5.2 本模块错误码一览

| 场景 | HTTP | `code` |
|------|------|--------|
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` |
| 角色不足（标注 oper/admin 的写接口） | 403 | `Insufficient_Permissions` |
| 请求体缺失或为空 `{}` | 400 | `Validation_Error`（`请求体必须为 JSON`） |
| 字段校验失败（含分页参数） | 400 | `Validation_Error` + `data.errors` |
| forward-rules / shield-rules 列表缺 `mailbox_id` 或非法 | 400 | `Validation_Error` |
| 转发规则引用不存在的 `bot_id` | 400 | `Validation_Error` |
| 创建唯一性冲突（email_address / bot url / `(mailbox_id, exec_order)`） | 409 | `Conflict` |
| **更新**唯一性冲突 | 500 | `Internal_Error`（已知缺陷，修复挂技术债） |
| PUT 对必填列显式传 `null` | 400 或 500 | `Validation_Error` / `Internal_Error`（形态随字段不统一，事务回滚数据不损，见 0.7） |
| 资源不存在（路径 ID 存在但记录无） | 404 | `Resource_Not_Found` |
| 路径 ID 非整数 / URL 拼错（如使用 `/api/email-forwarder/...`） | 404 | `HTTP_404` |
| Method 不允许 | 405 | `HTTP_405` |
| 数据库故障 | 503 | `Service_Unavailable` |
| 其他未预期异常 | 500 | `Internal_Error`（`data.error_id` 供报障） |

---

## 6. 示例

```bash
BASE="http://<host>:5000"

# 登录取 token（详见 auth_api.md）
TOKEN=$(curl -s -X POST $BASE/api/auth -H "Content-Type: application/json" \
  -d '{"username":"<用户名>","password":"<密码>"}' | jq -r .data.access_token)
AUTH="Authorization: Bearer $TOKEN"

# 建机器人 → 建邮箱 → 建转发规则（依赖顺序：bot 与 mailbox 须先于规则）
BOT=$(curl -s -X POST $BASE/api/notification-bots -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name":"告警群机器人","bot_type":"dingtalk","url":"https://oapi.dingtalk.com/robot/send?access_token=<token>","secret":"SEC<密钥>"}' | jq -r .data.id)
MB=$(curl -s -X POST $BASE/api/mailboxes -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"email_address":"ops@example.com","imap_server":"imap.example.com","imap_username":"ops@example.com","imap_password":"<授权密码>"}' | jq -r .data.id)
curl -s -X POST $BASE/api/forward-rules -H "$AUTH" -H "Content-Type: application/json" \
  -d "{\"mailbox_id\":$MB,\"rule_name\":\"紧急告警转发\",\"exec_order\":10,\"bot_id\":$BOT,\"subject_contain\":\"[ALERT]\",\"enable_translator\":true}" | jq

# 某邮箱的转发规则（按执行顺序）
curl -s "$BASE/api/forward-rules?mailbox_id=$MB" -H "$AUTH" | jq '.data.items[].rule_name'

# 临时停用 + 建一条到期自动失效的屏蔽规则
RULE=1
curl -s -X PUT $BASE/api/forward-rules/$RULE -H "$AUTH" -H "Content-Type: application/json" -d '{"is_active": false}' | jq .code
curl -s -X POST $BASE/api/shield-rules -H "$AUTH" -H "Content-Type: application/json" \
  -d "{\"mailbox_id\":$MB,\"end_time\":\"2026-12-31T23:59:59+08:00\",\"from_contain\":\"spam@\"}" | jq .code

# 清理过期屏蔽规则 / 删除规则
curl -s -X DELETE $BASE/api/shield-rules/cleanup-expired -H "$AUTH" | jq .data
curl -s -X DELETE $BASE/api/forward-rules/$RULE -H "$AUTH" | jq .code
```

---

## 7. 实现说明

1. **事务与审计**：写接口均带 `@with_transaction`（异常自动回滚），并经 `log_user_action` 记录操作人、目标与结果。
2. **敏感字段不回显**：`imap_password` 不在响应字段中；bot `secret` 响应中恒为 `null`，是否已配置看 `has_secret`。
3. **删除顺序建议**：转发规则 → 邮箱/机器人；屏蔽规则 → 邮箱。外键在 MySQL 生效、SQLite 不生效（见 1.5）。
4. **PUT 局部更新**：基于 `exclude_unset`，未传字段保持原值，显式 `null` 清空可空字段；空 `{}` 请求体被拒（400）。
5. **已知缺陷（待修复）**：① 时间字段响应格式 RFC 1123（0.4）；② 更新触发唯一冲突返回 500 而非 409（5.2）；③ PUT 对必填列传 `null` 的失败形态不统一（0.7）。均挂技术债清单。
6. **与早期文档的主要差异**（历史前端/脚本对接时注意）：
   - 前缀：`/api/email-forwarder/*` → `/api/*`
   - 成功码：`"200"` → `"success"`；创建 HTTP 201
   - 鉴权：由「无」改为全接口 JWT
   - 字段更名：`translator` → `enable_translator`；`ding_webhook` / `ding_secret` / `char_limit` → 迁至通知机器人对象（`url` / `secret` / `max_message_bytes`）；`forward-rules` 新增必填 `mailbox_id` / `exec_order` / `bot_id`；新增 `to_*` / `cc_*` 匹配条件与 `at_mobiles`
   - 旧文档中的 `GET /shield-rules/active`、`PUT /shield-rules/{id}/toggle` 不存在（见 4.6 注）；新增 `DELETE /api/shield-rules/cleanup-expired`
   - 创建/更新/删除成功响应 `data` 返回完整对象（旧文档为 `null`）

---

## 8. 邮件轮询（平台内置调度）

邮件轮询由平台进程内调度器执行（APScheduler，`app/utils/scheduler.py`），不再依赖外部 crontab 脚本。开关、间隔与错误通知机器人经 `PUT /api/scheduler/settings` 配置，调度运行语义（单进程、恢复立即重跑、不并发不堆积）见 [scheduler_api.md](./scheduler_api.md)。配置行尚未创建时按出厂默认运行（开启、60 秒、无错误通知机器人），与 GET 接口返回的默认值一致。

- **增量水位**：引擎对每封成功拉取的邮件立即标记 `\Seen`，未读标记本身就是增量水位；平台不额外保存邮件游标，停机不丢邮件。
- **网络类错误重试**：`socket.timeout` / `ConnectionResetError` / `TimeoutError` 不标记已读，下一轮自动重试；其余处理异常按既有语义标记已读并告警，避免毒邮件死循环。
- **`last_error`**：邮箱对象新增该字段（仅引擎写入，最近一轮失败摘要，≤ 500 字符）；成功一轮后自动清空，可用它判断邮箱健康状态。
- **认证失败退避**：仅 IMAP 登录/认证阶段被服务器拒绝的失败（授权码错误、QQ「login frequency limited」等 `imaplib.IMAP4.error`）计入每邮箱指数退避；连接超时、网络错误（`OSError` 族 / `IMAP4.abort` / 建连失败）及登录后的 `select`/`search`/`fetch` 等阶段错误不计入。第 n 次连续认证失败后退避 `min(base × 2^(n-1), cap)` 秒（默认 `EMAIL_BACKOFF_BASE_SECONDS=60`、`EMAIL_BACKOFF_CAP_SECONDS=1800`，即 1/2/4/8/16/30/30… 分钟），持久化在 `auth_fail_count` / `next_retry_at` 两列，跨重启保留。轮询对 `now < next_retry_at` 的邮箱直接跳过且不建 IMAP 连接：跳过不算错误、不更新 `last_check_at` / `last_error`、不触发错误通知（退避期 `last_check_at` 停滞属预期）。成功登录即清零（`auth_fail_count=0`、`next_retry_at=null`）。修改 IMAP 凭据（用户名/密码/服务器，须实际变更；提交相同值或仅改描述等 no-op 不清零）成功后立即清零退避，下一轮即重试。当前代码没有基于 `last_check_at` 落后判「不健康」的逻辑，前端可用 `next_retry_at != null` 区分退避中邮箱。
- **错误通知防刷屏**：仅当 `last_error` 由空变为有值，或错误文本发生变化时，向 `scheduler_settings.error_notify_bot_id` 指定的机器人发送一次通知；同一错误持续存在不重复发送；退避跳过期间不重复通知。未配置错误通知机器人时只记日志。
- **发送限制**：单条消息同时受 `bot.max_message_bytes`（按业务字节预算截断正文）与钉钉 14000 字节协议硬顶两道独立限制。
- **正文清洗与匹配**：规则匹配使用邮件清洗前的 HTML 原文文本（正则、大小写不敏感），转发正文使用清洗后的纯文本；屏蔽规则先于转发规则生效。
