# 🔐 认证 API 文档

> 对应模块 `app/routes/auth.py` / `app/services/auth_service.py`。
> 本文档同时定义**全局认证约定**（Token 格式、角色体系、鉴权错误码），其他模块文档不再重复。

---

## 0. 全局认证约定

### 0.1 Token

| 项 | 说明 |
|----|------|
| 类型 | JWT（HS256 签名，payload 含 `user_id` 与 `exp`） |
| 有效期 | **24 小时**（`expires_in: 86400` 秒），过期需重新登录 |
| 携带方式 | 请求头 `Authorization: Bearer <token>`（实现上也兼容不带 `Bearer ` 前缀的裸 Token） |
| 校验逻辑 | 每次请求验签 + 查库确认用户仍处于**激活**状态（被停用/删除的用户即使 Token 未过期也会被拒绝） |

### 0.2 角色体系

| 角色 | 说明 |
|------|------|
| `admin` | 管理员，全部权限 |
| `oper` | 运维人员，可管理云账号查询、远程主机、运维组等 |
| `user` | 普通用户，只读为主，可管理运维组 |
| `guest` | 访客，仅能访问「当前用户」相关接口 |

接口级角色限制有两种实现（对调用方无感知，效果一致）：
- `@require_role([...])`: 装饰器内写死角色白名单
- `@require_permission()`: 按 endpoint 查 `app/config/permissions.py` 的 `PERMISSION_MAP`

### 0.3 鉴权相关错误码

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 401 | `Missing_Token` | 未携带 `Authorization` 请求头 |
| 401 | `Invalid_Token` | Token 无效、被篡改或已过期 |
| 403 | `Account_Disabled` | Token 合法但账号已被停用或删除 |
| 403 | `Insufficient_Permission` / `Insufficient_Permissions` | 当前角色不在接口白名单内 |
| 403 | `Permission_Not_Configured` | endpoint 未配置权限映射（服务端配置遗漏，请联系管理员） |

---

## 1. 登录

- **URL**: `/api/auth`
- **Method**: `POST`
- **认证**: 🔓 无需登录（本接口就是获取 Token 的入口）

### 请求参数（JSON Body）

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `username` | string | ✅ | 用户名（非空，自动去除首尾空白） |
| `password` | string | ✅ | 密码（非空） |

### 响应 `data`

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "Bearer",
  "expires_in": 86400,
  "user": {
    "id": 1,
    "username": "admin",
    "usernick": "管理员",
    "role": "admin",
    "email": "admin@example.com",
    "descript": null,
    "is_active": true,
    "created_at": "2026-09-01T10:00:00",
    "updated_at": "2026-09-20T15:30:00",
    "last_login_at": "2026-09-24T09:12:33"
  }
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `access_token` | string | JWT Token，后续请求放入 `Authorization: Bearer <token>` |
| `token_type` | string | 固定 `"Bearer"` |
| `expires_in` | int | 有效期（秒），固定 86400 |
| `user` | object | 用户对象（结构见 [user_api.md](./user_api.md) UserResponse） |

### 示例

```bash
curl -X POST http://<host>:5000/api/auth \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "YourPassword123"}'
```

### 错误响应

| 场景 | HTTP | `code` | `message` 示例 |
|------|------|--------|----------------|
| 缺少 JSON body | 400 | `Invalid_Request` | `Request body is required` |
| username/password 缺失或为空 | 400 | `Validation_Error` | Pydantic 校验信息 |
| 用户名或密码错误 | 401 | `Login_Failed` | `Invalid credentials` |
| 账号被停用（登录接口） | 401 | `Login_Failed` | `Invalid credentials`（与密码错误不可区分，反账号枚举设计） |

> 登录接口对停用账号统一返回 401 `Login_Failed`，与密码错误不可区分
> （见 `app/services/user_service.py` 的 `authenticate_user`）。403
> `Account_Disabled` 只出现在**携带合法 Token 的业务接口**上：会话期间账号
> 被停用或删除时，由 `app/services/auth_service.py` 的 `require_auth` 返回
> （见 0.3 节）。

```json
{
  "code": "Login_Failed",
  "message": "Invalid credentials",
  "data": null,
  "trace_id": "a1b2c3d4e5f6"
}
```

---

## 2. 备注（实现约定）

1. **无刷新 Token 机制**: Token 过期后需重新调用登录接口。
2. **无登出接口**: JWT 无状态，客户端丢弃 Token 即可；服务端不维护黑名单。
3. **admin 账号自举**: 应用首次启动时若不存在 `admin` 用户，会自动创建并在启动日志中打印
   12 位临时密码（`TEMP PASSWORD FOR ADMIN: ...`），请首次登录后立即修改。
4. 登录成功后会更新用户的 `last_login_at` 字段。
