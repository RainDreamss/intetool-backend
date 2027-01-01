# ✉️ SMTP 发信配置 API 文档

> 对应模块 `app/routes/smtp.py` / `app/services/smtp_service.py`。
> **Base URL**: `http://<host>:5000/api`
> **认证方式**: 全部接口需携带 `Authorization: Bearer <token>`，且仅 `admin` 角色可用（详见 [auth_api.md](./auth_api.md)）。

---

## 0. 模块概览

本模块提供两件事：

1. **SMTP 发信账号管理**（DB 表 `smtp_settings`）：后台维护发信服务器、端口、加密方式、登录账号与密码/授权码，支持启用/停用与测试发信。
2. **触发式凭据邮件**：管理员创建用户或重置密码时，若请求体带 `notify_email=true`，平台通过当前启用的 SMTP 配置把账号与新密码发送到用户邮箱。发信为 best-effort，失败不影响用户操作本身。

> 🔒 **安全约定**：SMTP 密码/授权码使用 Fernet 加密存储；任何接口**均不返回**密码字段；发信日志只记录收件人与主题，绝不记录正文与密码。

---

## 0.1 发信配置对象（SmtpSettingResponse）

```json
{
  "id": 1,
  "name": "默认发信账号",
  "host": "smtp.example.com",
  "port": 465,
  "security_mode": "ssl",
  "username": "smtp_user@example.com",
  "from_name": "InteTool Alerts",
  "is_active": true,
  "created_at": "2026-12-15T10:00:00+00:00",
  "updated_at": "2026-12-15T10:00:00+00:00"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 配置 ID |
| `name` | string | 显示名，≤ 64 字符 |
| `host` | string | SMTP 服务器地址，≤ 256 字符 |
| `port` | int | SMTP 端口，1–65535，默认 `465` |
| `security_mode` | string | `ssl` / `starttls` / `none`，默认 `ssl` |
| `username` | string | 发件地址，同时也是 SMTP 登录用户名（QQ 等邮箱要求 From 与登录账号一致） |
| `from_name` | string \| null | 发件显示名，≤ 128 字符 |
| `is_active` | bool | 是否启用 |
| `created_at` / `updated_at` | string \| null | ISO 8601 时间（UTC，带 `+00:00`） |

> `password` 只写入、永不返回；`created_by` 内部留存，不对外输出。

### 发信配置选取规则

凭据邮件总是使用**第一条 `is_active=true` 的配置（按 `id` 升序）**。
因此多条启用配置时，`id` 最小的那条生效。

### 字段校验规则（创建/更新）

| 字段 | 规则 |
|------|------|
| `name` | 1–64 字符，必填（创建时） |
| `host` | 1–256 字符，必填（创建时） |
| `port` | 1–65535 整数，默认 `465` |
| `security_mode` | `ssl` / `starttls` / `none` 之一 |
| `username` | 1–256 字符，必填（创建时） |
| `password` | 1–256 字符，创建时必填；更新时为空字符串表示不修改 |
| `from_name` | ≤ 128 字符，可空；首尾空白会去除，空串按 `null` 处理；**更新时显式提供 `null` 或空串 = 清空显示名** |
| `is_active` | bool，默认 `true` |

---

## 1. 分页查询发信配置

- **URL**: `/smtp-settings`（完整路径 `/api/smtp-settings`）
- **Method**: `GET`
- **权限**: 🔑 `admin`

**Query 参数**:

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `page` | int | ❌ | 1 | 页码，≥ 1 |
| `per_page` | int | ❌ | 20 | 每页数量，1–100 |
| `is_active` | bool | ❌ | — | 按启用状态过滤（`true` / `false`） |

**Response**（标准分页外壳，按 `id` 升序）:

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "items": [ {发信配置对象}, ... ],
    "pagination": { "page": 1, "per_page": 20, "total": 2, "total_pages": 1 }
  },
  "trace_id": "..."
}
```

---

## 2. 创建发信配置

- **URL**: `/smtp-settings`
- **Method**: `POST`
- **权限**: 🔑 `admin`
- **Body**:
  ```json
  {
    "name": "默认发信账号",
    "host": "smtp.example.com",
    "port": 465,
    "security_mode": "ssl",
    "username": "smtp_user@example.com",
    "password": "fake-auth-code",
    "from_name": "InteTool Alerts",
    "is_active": true
  }
  ```
- **Response**: HTTP **201**，`data` 为创建后的发信配置对象（不含 `password`）
- **错误**: 空 body → 400 `Validation_Error`（`请求体不能为空`）；字段不合法 → 400

---

## 3. 更新发信配置

- **URL**: `/smtp-settings/<setting_id>`
- **Method**: `PUT`
- **权限**: 🔑 `admin`
- **Body**（均可选，只传需要修改的字段）:
  ```json
  { "port": 587, "security_mode": "starttls", "from_name": "InteTool Alerts" }
  ```
- **说明**:
  - 未提供任何字段（`{}`）→ 400，message 为 `至少提供一个要修改的字段`
  - `password` 为空字符串或未提供 → 原密码保持不变
  - `from_name` 显式传 `null` 或空串 → 清空显示名（发件 From 退回纯用户名）
- **Response**: `data` 为更新后的发信配置对象；不存在 → 404 `Resource_Not_Found`

---

## 4. 删除发信配置

- **URL**: `/smtp-settings/<setting_id>`
- **Method**: `DELETE`
- **权限**: 🔑 `admin`
- **说明**: ⚠️ 硬删除，不可恢复
- **Response**:
  ```json
  { "code": "success", "message": "已删除", "data": null, "trace_id": "..." }
  ```
- **错误**: 不存在 → 404 `Resource_Not_Found`

---

## 5. 测试发信

- **URL**: `/smtp-settings/<setting_id>/test`
- **Method**: `POST`
- **权限**: 🔑 `admin`
- **Body**:
  ```json
  {
    "to": "user@example.com",
    "subject": "SMTP 连通性测试",
    "content": "这是一封测试邮件。"
  }
  ```
  | 参数 | 类型 | 必填 | 说明 |
  |------|------|:----:|------|
  | `to` | string | ✅ | 收件邮箱 |
  | `subject` | string | ❌ | 主题，≤ 200 字符；缺省 `[InteTool] SMTP 测试邮件` |
  | `content` | string | ❌ | 纯文本正文，≤ 2000 字符；缺省固定测试文案 |
- **行为**: 同步连接 SMTP 服务器并发送一封纯文本邮件；审计 action 为 `smtp_setting_test`
- **Response**:
  ```json
  { "code": "success", "message": "成功",
    "data": { "status": "sent", "to": "user@example.com" }, "trace_id": "..." }
  ```
- **错误**:
  - 配置不存在 → 404 `Resource_Not_Found`
  - 空 body → 400 `Validation_Error`，message 为 `请求体不能为空`
  - 认证失败 → 400 `Validation_Error`，message 为 `SMTP 认证失败，请检查用户名与密码/授权码`
  - 收件人被拒 → 400 `Validation_Error`，message 为 `收件人地址被 SMTP 服务器拒绝，请检查用户邮箱是否正确`
  - 发件人被拒 → 400 `Validation_Error`，message 为 `发件地址被 SMTP 服务器拒绝，请检查发信账号配置`
  - 连接超时 → 400 `Validation_Error`，message 为 `SMTP 连接超时`
  - 连接失败 / 服务器断开（拒绝连接、域名解析失败等）→ 400 `Validation_Error`，message 为 `无法连接 SMTP 服务器：<host>:<port>`
  - 服务器侧拒绝（内容/大小/频率等）→ 400 `Validation_Error`，message 为 `SMTP 服务器拒绝发送：<服务器响应>`
  - 其他发信失败 → 400 `Validation_Error`，message 为 `SMTP 发送失败，请检查服务器日志`

---

## 6. 与用户接口的联动（凭据邮件）

`POST /api/admin/users` 与 `PUT /api/admin/users/<id>/password` 新增可选字段：

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `notify_email` | bool | `false` | 是否把账号/新密码发送到目标用户邮箱；前端通过勾选框控制 |

触发条件（三者同时满足才会真正发信）：

1. `notify_email=true`
2. 目标用户已配置 `email`
3. 存在至少一条 `is_active=true` 的 SMTP 配置

响应中新增 **additive** 字段 `email_notification`（仅在 `notify_email=true` 时出现；`false` 时该键不出现）：

```json
{
  "email_notification": {
    "status": "sent"
  }
}
```

| status | 含义 | 附加字段 |
|--------|------|----------|
| `sent` | 已成功交给 SMTP 服务器 | — |
| `skipped` | 未发送 | `reason`: `用户未配置邮箱` / `未配置启用的 SMTP 发信账号` |
| `failed` | 发信失败，但用户创建/密码重置已成功提交 | `reason`: 中文错误说明 |

邮件内容：

- 创建用户：主题 `【InteTool】账号开通通知`，正文包含用户名与初始密码。
- 重置密码：主题 `【InteTool】密码重置通知`，正文包含新密码。

> ⚠️ **安全取舍**: 初始密码/新密码会以明文出现在邮件正文中（SMTP 传输层由 `security_mode` 保护）。
> 这是「管理员代为开号/重置」场景下的可用性取舍；后续可选的加固方向是「首次登录强制改密」，
> 在前端/鉴权层增加 `must_change_password` 标记。当前批次未实现该加固。

---

## 7. 安全说明

- 密码/授权码以 Fernet 密文存入 `smtp_settings.password` 列，加密密钥来自 `DATA_ENCRYPTION_KEY`。
- 所有查询/创建/更新/删除响应均不包含密码或密文列。
- 审计日志只记录配置 ID、名称与变更字段列表；`password` 在写审计前被剔除。
- 发信日志只记录收件人与主题，不记录正文与密码。
- `test` 端点与触发式发信均为同步网络 IO：`test` 有 10 秒超时；触发式发信失败只降级为 `email_notification.status=failed`，绝不影响用户操作的成功响应。