# ☁️ 云账号管理 API 文档

> 对应模块 `app/routes/cloud_account.py` / `app/services/cloud_account_service.py`。
> **Base URL**: `http://<host>:5000/api/cloud-accounts`
> **认证方式**: 所有接口需携带 `Authorization: Bearer <token>`（详见 [auth_api.md](./auth_api.md)）

管理多云平台的账号凭证（AK/SK），供 cloud_tool / cloud_monitor 等模块调用云 API 使用。
当前支持厂商：**aliyun**（阿里云）、**huaweicloud**（华为云）、**tencentcloud**（腾讯云）、**volcengine**（火山引擎）。

> 🔒 **安全约定**: `ak` / `sk` 仅在创建/更新时**写入**，任何查询接口的响应中均**不返回**；库内 Fernet 加密存储（2026-12-06 起），明文仅在服务端调云 SDK 时解密使用。

---

## 0. 通用约定

### 0.1 云账号对象（CloudAccountResponse）

```json
{
  "id": 2,
  "cn_name": "示例主账号",
  "en_name": "main",
  "cloud_provider": "aliyun",
  "allowed_roles": ["admin", "oper"],
  "created_at": "2026-09-01T10:00:00+00:00"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 账号 ID（cloud_tool 等接口的 `account_id` 即此值） |
| `cn_name` | string | 中文显示名 |
| `en_name` | string | 英文名（唯一标识，cloud_monitor 等接口的 `account` 参数即此值，创建后**不可修改**） |
| `cloud_provider` | string \| null | 云厂商：`aliyun` / `huaweicloud` / `tencentcloud` / `volcengine` |
| `allowed_roles` | list[str] | 允许使用该账号的角色列表 |
| `created_at` | string \| null | 创建时间（ISO 8601） |

### 0.2 字段校验规则

| 字段 | 规则 |
|------|------|
| `en_name` | 3–64 字符，小写字母开头，仅小写字母/数字/下划线/中划线（`^[a-z][a-z0-9_-]{2,63}$`），全局唯一 |
| `cn_name` | 1–64 字符，非空（自动去首尾空白） |
| `ak` / `sk` | 8–128 字符 |
| `cloud_provider` | `aliyun` / `huaweicloud` / `tencentcloud` / `volcengine` 之一，可为 null |
| `allowed_roles` | 字符串数组，取值须为 `{admin, oper, user, guest, anonymous}` 的子集；创建时缺省为 `["admin"]` |

---

## 1. 分页查询云账号列表

- **URL**: ``（完整路径 `/api/cloud-accounts`）
- **Method**: `GET`
- **权限**: 🔑 所有已登录角色

**Query 参数**:

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `page` | int | ❌ | 1 | 页码，≥ 1 |
| `per_page` | int | ❌ | 20 | 每页数量，1–100 |
| `en_name` | string | ❌ | — | 按英文名过滤 |
| `cloud_provider` | string | ❌ | — | 按云厂商过滤 |

**Response**（标准分页外壳）:

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "items": [ {云账号对象}, ... ],
    "pagination": { "page": 1, "per_page": 20, "total": 6, "total_pages": 1 }
  },
  "trace_id": "..."
}
```

---

## 2. 查询单个云账号

- **URL**: `/<account_id>`
- **Method**: `GET`
- **权限**: 🔑 `admin` / `oper`
- **Response**: `data` 为云账号对象；不存在 → 404 `Resource_Not_Found`

---

## 3. 创建云账号

- **URL**: ``（完整路径 `/api/cloud-accounts`）
- **Method**: `POST`
- **权限**: 🔑 `admin`

**Body**:

```json
{
  "cn_name": "火山引擎主账号",
  "en_name": "volcengine-main",
  "ak": "AKLTxxxxxxxx",
  "sk": "xxxxxxxxxxxxxxxx",
  "cloud_provider": "volcengine",
  "allowed_roles": ["admin", "oper"]
}
```

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `cn_name` | string | ✅ | — | 中文名 |
| `en_name` | string | ✅ | — | 英文名（唯一），重复 → 409 `Conflict` |
| `ak` | string | ✅ | — | Access Key |
| `sk` | string | ✅ | — | Secret Key |
| `cloud_provider` | string | ❌ | null | 云厂商 |
| `allowed_roles` | list[str] | ❌ | `["admin"]` | 允许使用的角色 |

**Response**: HTTP **201**，`data` 为创建的云账号对象（不含 AK/SK）

---

## 4. 更新云账号

- **URL**: `/<account_id>`
- **Method**: `PUT`
- **权限**: 🔑 `admin`

**Body**（均可选，只传需修改字段）:

```json
{ "cn_name": "火山引擎主账号-新", "ak": "AKLTyyyyyyyy", "sk": "yyyyyyyyyyyy", "cloud_provider": "volcengine", "allowed_roles": ["admin"] }
```

- **可更新字段**: `cn_name` / `ak` / `sk` / `cloud_provider` / `allowed_roles`
- **不可更新**: `en_name`（请求中不接受该字段；其他接口的 `account` 参数依赖它保持稳定）
- 请求体为空对象 `{}` 或无 body → 400 `Validation_Error`（message：`请求体必须为 JSON`）；body 非空但所有字段均为 `null`（无有效可更新字段）时直接返回当前对象，不做修改
- **Response**: `data` 为更新后的云账号对象；不存在 → 404；唯一性冲突 → 409 `Conflict`

---

## 5. 删除云账号

- **URL**: `/<account_id>`
- **Method**: `DELETE`
- **权限**: 🔑 `admin`
- **说明**: ⚠️ 硬删除。删除后依赖该账号的功能（cloud_monitor 带宽查询、cloud_tool IP 定位等）将报「账号不存在」
- **Response**:
  ```json
  { "code": "success", "message": "云账号已删除", "data": null, "trace_id": "..." }
  ```

---

## 6. 示例

```bash
# 列表（按厂商过滤）
curl "http://<host>:5000/api/cloud-accounts?cloud_provider=aliyun&per_page=50" \
  -H "Authorization: Bearer <token>"

# 创建
curl -X POST http://<host>:5000/api/cloud-accounts \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"cn_name":"华为云账号","en_name":"huawei","ak":"AKxxxx","sk":"SKxxxx","cloud_provider":"huaweicloud"}'
```

---

## 7. 错误响应

| 场景 | HTTP | `code` |
|------|------|--------|
| 写操作缺少 JSON body | 400 | `Validation_Error`（message：`请求体必须为 JSON`） |
| 参数校验失败（en_name 格式/AK 长度/厂商非法等） | 400 | `Validation_Error` |
| 分页参数非法 | 400 | `Validation_Error` |
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` |
| 角色权限不足 | 403 | `Insufficient_Permissions` |
| 账号不存在 | 404 | `Resource_Not_Found` |
| `en_name` 重复 | 409 | `Conflict` |

---

## 8. 备注（实现约定）

1. 所有写接口带事务（`@with_transaction`），并写审计日志（操作人、变更字段）。
2. 应用启动时会取**第一个阿里云账号**拉取地域列表缓存至
   `Aliyun_Regions`（供 `GET /api/cloud-tools/aliyun/regions` 使用），无账号或拉取失败时用内置静态兜底数据；
   运行期新建账号后无需重启，地域接口会自动升级为实时数据（见 `app/utils/aliyun_regions.py`）。
3. AK/SK 以 Fernet 密文存于业务库（`DATA_ENCRYPTION_KEY` 加密，见文档顶部安全约定），请控制库表访问权限与密钥生命周期；响应层永不回显。
