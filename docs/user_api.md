# 👤 用户管理 API 文档

> 对应模块 `app/routes/user.py` / `app/services/user_service.py`。
> **Base URL**: `http://<host>:5000/api`
> **认证方式**: 所有接口需携带 `Authorization: Bearer <token>`（详见 [auth_api.md](./auth_api.md)）

---

## 0. 通用约定

### 0.1 用户对象（UserResponse）

所有接口的 `data` 中用户记录均为以下结构（**任何情况下不返回密码**）：

```json
{
  "id": 3,
  "username": "zhangsan",
  "usernick": "张三",
  "role": "oper",
  "email": "zhangsan@example.com",
  "descript": "网络组运维",
  "is_active": true,
  "created_at": "2026-09-01T10:00:00+00:00",
  "updated_at": "2026-09-20T15:30:00+00:00",
  "last_login_at": "2026-09-24T09:12:33+00:00"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 用户 ID |
| `username` | string | 用户名（登录名，创建后**不可修改**） |
| `usernick` | string | 昵称/显示名 |
| `role` | string | 角色：`admin` / `oper` / `user` / `guest` |
| `email` | string \| null | 邮箱 |
| `descript` | string \| null | 描述备注 |
| `is_active` | bool | 是否激活（停用后无法通过鉴权） |
| `created_at` / `updated_at` / `last_login_at` | string \| null | ISO 8601 时间 |

### 0.2 字段校验规则

| 字段 | 规则 |
|------|------|
| `username` | 3–64 字符，字母开头，仅字母/数字/下划线（`^[a-zA-Z][a-zA-Z0-9_]{2,63}$`） |
| `password` / `new_password` | 8–128 字符，且至少包含**大写、小写、数字、特殊字符**四类中的两类 |
| `usernick` | 非空，≤ 64 字符（自动去首尾空白） |
| `email` | 合法邮箱格式，≤ 256 字符 |
| `descript` | ≤ 256 字符 |
| `role` | `admin` / `oper` / `user` / `guest` 之一 |

---

## 1. 当前用户（/me）

### 1.1 获取当前用户信息
- **URL**: `/me`（完整路径 `/api/me`）
- **Method**: `GET`
- **权限**: 🔑 所有已登录角色
- **Response**: `data` 为用户对象

### 1.2 修改当前用户资料
- **URL**: `/me`
- **Method**: `PUT`
- **权限**: 🔑 所有已登录角色
- **Body**（均为可选，只传需要修改的字段）:
  ```json
  { "usernick": "张三丰", "email": "zsf@example.com", "descript": "调岗至安全组" }
  ```
- **限制**: 不能修改自己的 `username`、`role`、`is_active`
- **Response**: `data` 为更新后的用户对象

### 1.3 修改自己的密码
- **URL**: `/me/password`
- **Method**: `PUT`
- **权限**: 🔑 所有已登录角色
- **Body**:
  ```json
  { "old_password": "OldPass123", "new_password": "NewPass456" }
  ```
- **限制**:
  - `old_password`: 1–128 字符，必须与当前密码一致
  - `new_password`: 满足 0.2 密码强度规则
- **Response**: `data` 为更新后的用户对象；旧密码错误 → 409 `Conflict`（message：`原密码错误`）

---

## 2. 用户查询

### 2.1 按 ID 查询用户
- **URL**: `/users/<user_id>`
- **Method**: `GET`
- **权限**: 🔑 所有已登录角色
- **Response**: `data` 为用户对象；不存在 → 404 `Resource_Not_Found`

### 2.2 分页查询用户列表
- **URL**: `/admin/users`
- **Method**: `GET`
- **权限**: 🔑 `admin` / `oper` / `user`（guest 不可）

**Query 参数**:

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `page` | int | ❌ | 1 | 页码，≥ 1 |
| `per_page` | int | ❌ | 20 | 每页数量，1–100 |
| `username` | string | ❌ | — | 按用户名过滤（模糊） |
| `usernick` | string | ❌ | — | 按昵称过滤（模糊） |
| `role` | string | ❌ | — | 按角色过滤 |
| `is_active` | string | ❌ | — | 按激活状态过滤，仅接受 `true/false/1/0`，其他值 → 400 `Validation_Error`（message：`is_active 必须为 true/false 或 1/0`） |

**Response**（标准分页外壳）:

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "items": [ {用户对象}, ... ],
    "pagination": { "page": 1, "per_page": 20, "total": 57, "total_pages": 3 }
  },
  "trace_id": "..."
}
```

---

## 3. 管理员操作

### 3.1 创建用户
- **URL**: `/admin/users`
- **Method**: `POST`
- **权限**: 🔑 `admin` / `oper`
- **Body**:
  ```json
  {
    "username": "lisi",
    "password": "InitPass123",
    "usernick": "李四",
    "role": "user",
    "email": "lisi@example.com",
    "descript": "新入职运维",
    "notify_email": false
  }
  ```

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `username` | string | ✅ | — | 见 0.2 规则，重复 → 409 `Conflict` |
| `password` | string | ✅ | — | 见 0.2 密码强度规则 |
| `usernick` | string | ❌ | `"User"` | 昵称 |
| `role` | string | ❌ | `"user"` | 角色 |
| `email` | string | ❌ | null | 邮箱 |
| `descript` | string | ❌ | null | 描述 |
| `notify_email` | bool | ❌ | `false` | 是否把账号与初始密码发送到 `email`；前端勾选控制 |

- **Response**: HTTP **201**，`data` 为创建的用户对象

#### 3.1.1 凭据邮件通知（email_notification）

仅当 `notify_email=true` 时，响应 `data` 追加 additive 字段 `email_notification`（`notify_email=false` 时**不出现该键**）：

```json
{
  "email_notification": {
    "status": "sent"
  }
}
```

| status | 含义 | 附加字段 |
|--------|------|----------|
| `sent` | 邮件已成功交给 SMTP 服务器 | — |
| `skipped` | 未发送（用户无邮箱 / 无启用的 SMTP 配置） | `reason`（中文） |
| `failed` | 发信失败；**用户创建本身仍然成功** | `reason`（中文） |

发信使用 `docs/smtp_api.md` 中「第一条 is_active=true（id 升序）」的 SMTP 配置。发信失败绝不影响 201 响应。

### 3.2 修改用户资料
- **URL**: `/admin/users/<user_id>`
- **Method**: `PUT`
- **权限**: 🔑 `admin`
- **Body**（均可选，只传需修改字段）:
  ```json
  { "usernick": "李四", "role": "oper", "email": "lisi@example.com", "descript": "转岗", "is_active": true }
  ```
- **限制**: 可修改 `usernick` / `role` / `email` / `descript` / `is_active`；**不能修改 `username` 与密码**（密码走 3.3）
- **Response**: `data` 为更新后的用户对象；不存在 → 404

### 3.3 重置用户密码
- **URL**: `/admin/users/<user_id>/password`
- **Method**: `PUT`
- **权限**: 🔑 `admin`
- **Body**:
  ```json
  { "new_password": "ResetPass789", "notify_email": false }
  ```
- **限制**: `new_password` 必须提供且满足密码强度规则；显式传 `null` / 空串 / 不满足强度 → 400 `Validation_Error`；完全省略该键时由服务层兜底返回 409 `Conflict`（message：`新密码必填`）；无需旧密码
- **说明**: `notify_email=true` 时把新密码发送到该用户邮箱；响应 `data` 追加 `email_notification`（同 3.1.1 的 status 语义），发信失败不影响密码重置成功
- **Response**: `data` 为更新后的用户对象

> 停用/启用用户没有专用端点：经 3.2 的 `PUT /admin/users/<user_id>` 传
> `is_active=false/true` 实现。被停用用户的已有 Token 立即失效（每次鉴权都会查库校验激活状态）。

### 3.4 永久删除用户
- **URL**: `/admin/users/<user_id>`
- **Method**: `DELETE`
- **权限**: 🔑 `admin`
- **说明**: ⚠️ **硬删除**，不可恢复。仅需停用请改用 3.2 的 PUT `is_active=false`
- **Response**:
  ```json
  { "code": "success", "message": "用户已永久删除", "data": null, "trace_id": "..." }
  ```

---

## 4. 示例

```bash
# 查询用户列表（过滤已停用）
curl "http://<host>:5000/api/admin/users?page=1&per_page=50&is_active=false" \
  -H "Authorization: Bearer <token>"

# 创建用户
curl -X POST http://<host>:5000/api/admin/users \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"username":"lisi","password":"InitPass123","usernick":"李四","role":"oper"}'

# 停用用户（PUT is_active 软停用）
curl -X PUT http://<host>:5000/api/admin/users/3 \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"is_active": false}'
```

---

## 5. 错误响应

| 场景 | HTTP | `code` |
|------|------|--------|
| 写操作缺少 JSON body | 400 | `Validation_Error`（message：`请求体必须为 JSON`） |
| 参数校验失败（用户名格式/密码强度/角色非法等） | 400 | `Validation_Error` |
| `is_active` 取值非法 | 400 | `Validation_Error` |
| 修改自己密码时旧密码错误 | 409 | `Conflict` |
| 重置密码请求完全省略 `new_password` 键 | 409 | `Conflict` |
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` |
| 角色权限不足（如 oper 调 admin 专属接口） | 403 | `Insufficient_Permissions` |
| 用户不存在 | 404 | `Resource_Not_Found` |
| 用户名重复 | 409 | `Conflict` |

---

## 6. 备注（实现约定）

1. 写接口均受事务保护：多数路由带 `@with_transaction`；创建用户（3.1）与重置密码（3.3）由 service 显式控制事务边界（先提交用户行/新密码，再 best-effort 发凭据邮件，异常自动回滚）。
2. 所有管理员操作均写审计日志（操作人 ID/用户名、目标用户、变更字段）。
3. `guest` 角色可访问 `/me` 系列与 `GET /api/users/<user_id>`（仅需登录）；用户列表接口 `/api/admin/users` 对其返回 403 `Insufficient_Permission`。
