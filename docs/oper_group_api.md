# 👥 运维组管理 API 文档

> 对应模块 `app/routes/oper_group.py` / `app/services/oper_group_service.py`。
> **Base URL**: `http://<host>:5000/api/oper-groups`
> **认证方式**: 查询接口公开；写操作需携带 `Authorization: Bearer <token>`（详见 [auth_api.md](./auth_api.md)）

维护「运维组 → 负责人 / 备岗」映射关系（如告警派单、值班查询使用）。

---

## 0. 通用约定

### 0.1 运维组对象（OperGroupResponse）

```json
{
  "gid": 1001,
  "op_group": "存储运维组",
  "owner": "张三",
  "backup_oper": "李四",
  "description": "负责存储节点日常运维"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `gid` | int | 组 ID（正整数，业务主键，创建时由调用方指定） |
| `op_group` | string | 运维组名称（唯一） |
| `owner` | string | 负责人 |
| `backup_oper` | string \| null | 备份负责人 |
| `description` | string \| null | 描述 |

### 0.2 字段校验规则

| 字段 | 规则 |
|------|------|
| `gid` | 正整数（创建时必填） |
| `op_group` | 非空，≤ 100 字符（自动去首尾空白），全局唯一 |
| `owner` / `backup_oper` | 非空，≤ 64 字符（允许中文/英文/数字/空格/常见符号；`backup_oper` 可不传） |
| `description` | ≤ 1000 字符 |

> 本模块分页响应已统一为标准外壳（`data.items` + `data.pagination`），与全局分页结构一致。

---

## 1. 分页查询运维组列表

- **URL**: ``（完整路径 `/api/oper-groups`）
- **Method**: `GET`
- **权限**: 🔓 公开（无需登录）

**Query 参数**:

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `page` | int | ❌ | 1 | 页码，≥ 1 |
| `per_page` | int | ❌ | 20 | 每页数量，1–100（历史参数名 `page_size` 已废弃，2026-12-07 起统一为 `per_page`） |
| `op_group` | string | ❌ | — | 按组名过滤 |
| `owner` | string | ❌ | — | 按负责人过滤 |
| `backup_oper` | string | ❌ | — | 按备份负责人过滤 |

> `page` / `per_page` 传非正整数、非数字或超上限 → 400 `Validation_Error`（pydantic 结构化 `data.errors`，与其他分页接口一致）。

**Response**:

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "items": [ {运维组对象}, ... ],
    "pagination": {
      "page": 1,
      "per_page": 20,
      "total": 42,
      "total_pages": 3
    }
  },
  "trace_id": "..."
}
```

---

## 2. 查询单个运维组

- **URL**: `/<gid>`
- **Method**: `GET`
- **权限**: 🔓 公开
- **Response**: `data` 为运维组对象；不存在 → 404 `Resource_Not_Found`

---

## 3. 创建运维组

- **URL**: ``（完整路径 `/api/oper-groups`）
- **Method**: `POST`
- **权限**: 🔑 `user` / `oper` / `admin`

**Body**:

```json
{
  "gid": 1002,
  "op_group": "直播运维组",
  "owner": "王五",
  "backup_oper": "赵六",
  "description": "负责直播业务线"
}
```

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `gid` | int | ✅ | 正整数；已存在 → 409 `Conflict` |
| `op_group` | string | ✅ | 组名；已存在 → 409 `Conflict` |
| `owner` | string | ✅ | 负责人 |
| `backup_oper` | string | ❌ | 备份负责人 |
| `description` | string | ❌ | 描述 |

**Response**: HTTP **201**，`data` 为创建的运维组对象

---

## 4. 更新运维组

- **URL**: `/<gid>`
- **Method**: `PUT`
- **权限**: 🔑 `user` / `oper` / `admin`

**Body**（均可选，只传需修改字段）:

```json
{ "owner": "王五", "backup_oper": "钱七" }
```

- **可更新字段**: `op_group` / `owner` / `backup_oper` / `description`（`gid` 不可改）
- 无 body 或空对象 `{}` → 400 `Validation_Error`（message：`请求体必须为 JSON`）；body 非空但未提供任何可更新字段 → 400 `Validation_Error`（message：`至少提供一个可更新字段`）
- 改名与其他组冲突 → 409 `Conflict`
- **Response**: `data` 为更新后的运维组对象；不存在 → 404

---

## 5. 删除运维组

- **URL**: `/<gid>`
- **Method**: `DELETE`
- **权限**: 🔑 `user` / `oper` / `admin`
- **说明**: 硬删除
- **Response**: `data` 为**被删除的**运维组对象（便于前端撤销提示）；不存在 → 404

---

## 6. 示例

```bash
# 列表（按负责人过滤）
curl "http://<host>:5000/api/oper-groups?owner=张三&page=1&per_page=50"

# 创建
curl -X POST http://<host>:5000/api/oper-groups \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"gid":1002,"op_group":"直播运维组","owner":"王五"}'

# 删除
curl -X DELETE http://<host>:5000/api/oper-groups/1002 \
  -H "Authorization: Bearer <token>"
```

---

## 7. 错误响应

| 场景 | HTTP | `code` |
|------|------|--------|
| 写操作缺少 JSON body / 空对象 | 400 | `Validation_Error`（message：`请求体必须为 JSON`） |
| PUT body 非空但未提供任何可更新字段 | 400 | `Validation_Error`（message：`至少提供一个可更新字段`） |
| 参数校验失败（gid ≤ 0、名称超长等） | 400 | `Validation_Error` |
| 分页参数非法（非数字 / <1 / per_page>100） | 400 | `Validation_Error` |
| 未携带 / 无效 Token（写操作） | 401 | `Missing_Token` / `Invalid_Token` |
| 角色为 guest | 403 | `Insufficient_Permissions` |
| gid / op_group 已存在 | 409 | `Conflict` |
| 运维组不存在 | 404 | `Resource_Not_Found` |

---

## 8. 备注（实现约定）

1. 写接口带事务（`@with_transaction`），并写审计日志（操作人、目标 gid、变更内容）。
2. `gid` 由调用方指定而非自增，便于与外部系统（告警平台等）的组 ID 对齐。
3. 查询接口完全公开，若后续包含敏感值班信息，建议为 GET 接口补充鉴权。
