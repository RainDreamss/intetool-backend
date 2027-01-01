# 🖧 远程主机与 /etc/hosts 管理 API 文档

> 对应模块 `app/routes/remote_host.py` / `app/services/remote_host_service.py`。
> **Base URL**: `http://<host>:5000/api/remotehosts`
> **认证方式**: 查询元数据公开；写操作与 hosts 操作需携带 `Authorization: Bearer <token>`（详见 [auth_api.md](./auth_api.md)）

功能分两部分：
1. **主机凭证管理**（CRUD）：登记远程主机的 SSH 连接信息（host/username/password）
2. **远程 `/etc/hosts` 操作**：通过 `host_id` 引用已登记的凭证，SSH 到目标机对 `/etc/hosts` 做读取/搜索/批量增删

> 🔒 **安全约定**: SSH `password` 仅写入不回显；所有 hosts 操作均写审计日志（操作人、目标主机、变更明细）。

---

## 0. 通用约定

### 0.1 主机凭证对象（RemoteHostResponse）

```json
{
  "id": 3,
  "host": "192.0.2.161",
  "username": "root",
  "port": 22,
  "auth_type": "password",
  "remark": "DNS 主节点",
  "created_at": "2026-09-01T10:00:00+00:00",
  "updated_at": "2026-09-20T15:30:00+00:00"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主机记录 ID（hosts 操作接口的 `host_id` 即此值） |
| `host` | string | IPv4 地址或域名 |
| `username` | string | SSH 用户名 |
| `port` | int | SSH 端口，1–65535，默认 `22` |
| `auth_type` | string | 认证方式：`password` / `key`，默认 `password` |
| `remark` | string \| null | 备注 |
| `created_at` / `updated_at` | string \| null | ISO 8601 时间 |

> `password` / `private_key` 仅写入，任何响应均不返回。

### 0.2 字段校验规则（创建/更新）

| 字段 | 规则 |
|------|------|
| `host` | 合法 IPv4 或域名（`^[a-zA-Z0-9]...` 域名正则），≤ 255 字符；`host + username` 组合唯一 |
| `username` | 字母开头，仅字母/数字/`.`/`_`/`-`，≤ 64 字符 |
| `port` | 1–65535 的整数，默认 `22` |
| `auth_type` | `password` 或 `key`，默认 `password` |
| `password` | 1–256 字符（仅写入，任何响应不返回）；`auth_type=password` 时必填 |
| `private_key` | PEM 文本，≤ 20000 字符（仅写入，任何响应不返回）；`auth_type=key` 时必填 |
| `remark` | ≤ 256 字符，可选 |

### 0.3 hosts 记录与分页结构

读取/搜索类 hosts 操作接口（接口 6、9、10）的响应 `data` 统一为（bulk-add / bulk-delete 的 `data.results` 见第 7、8 节）：

```json
{
  "items": [ { "ip": "10.0.0.5", "hostname": "db01.example.com" } ],
  "pagination": { "page": 1, "per_page": 100, "total": 1234, "total_pages": 13 }
}
```

- `items[]`: 每行为一条记录，`hostname` 只取该行**第一个主机名**（忽略别名）
- 分页参数（`page` / `per_page`）：`page` ≥ 1（默认 1），`per_page` 1 ~ **500**（默认 100）；越界或非法值返回 400 `Validation_Error`（Pydantic 结构化 `data.errors`），不再静默截断或回退默认。分页校验语义与通用列表接口一致（凭证列表见 1. 使用通用 `PaginationQuery`，上限 100）
- **500 上限是有意的分档设计，勿当疑点收敛**：远端机器 hosts 文件可达万级条目（用户确认；搜索为 SSH 一次性拉全量后内存过滤，分页只切命中行），大页减少浏览/导出轮次；前端导出按 500 逐页拉全量（早年 `page_size=total` 超 500 被静默截断导致导出漏行，遂改逐页）、批量搜索界面与 OPQuery 均按 500 契约。500 档目前仅 hosts 条目接口族（6/9/10）；其余列表接口（含扫描 findings、资源列表、规则列表）均为 100 档（PaginationQuery）。注意：同步发起接口的 `page_size`（1-500）是后台任务的云 API 拉取页大小，与前端分页无关。降低 hosts 上限会破坏前端导出契约

### 0.4 raw_data 输入格式（bulk-add / bulk-delete）

类 `/etc/hosts` 文件内容的多行文本，每行 `IP 主机名 [别名...]`：

```text
192.168.1.10 web01 api
10.0.0.5 db
# 注释行与空行自动忽略
```

- 一行含多个主机名时，**每个主机名各生成一条记录**（上例 `web01`、`api` 两条）
- 传 `base_domain`（如 `"example.com"`）时，未包含该域名的主机名自动拼接为 FQDN（`web01` → `web01.example.com`）
- 解析不到有效记录 → 400 `Validation_Error`（message 为 `未解析到有效记录` 或 `解析输入数据失败: ...`）
- **IP 校验为严格 IPv4**：采用 `ipaddress.IPv4Address` 严格解析，拒绝前导零（如 `010.1.1.1`，glibc 会按八进制解析而指向错误地址）、正负号、空白、下划线、全角数字等非规范形式（批量增删时该条记录判为 `failed`，reason 为 `IP 格式无效`）
- **边界注记**：历史宽松期写入 `/etc/hosts` 的非规范 IP 行，批量删除时会被判为 `failed`（`IP 格式无效`）而无法按原 IP 匹配删除，需在目标机手工清理

### 0.5 认证方式与 sudo 语义

- **认证方式**：`auth_type=password` 用 `password` 登录；`auth_type=key` 用 `private_key` 登录。
  私钥与密码一样加密存库，任何响应不回显。
- **私钥格式**：支持 RSA / Ed25519 / ECDSA 的 PEM 文本；带口令的私钥暂不支持（创建时不校验格式，首次连接时报 400）。
- **非 root 用户写操作自动 sudo**：写 `/etc/hosts` 的命令（bulk-add、bulk-delete）会自动包裹为 `sudo` 执行。
  - 密码认证：`sudo -S`，密码经 stdin 传入，不出现在进程命令行参数中。
  - 密钥认证：`sudo -n`，要求目标机为该用户配置 NOPASSWD sudo，否则写操作失败。
- **读操作不 sudo**：读取、搜索（`/read`、`/search`、`/batch-search`）直接执行，因为 `/etc/hosts` 世界可读。
- **root 用户**：写命令不包裹 sudo，行为与旧版完全一致。

---

## 一、主机凭证 CRUD

### 1. 分页查询主机凭证列表

- **URL**: ``（完整路径 `/api/remotehosts`）
- **Method**: `GET`
- **权限**: 🔓 公开

**Query 参数**:

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `page` | int | ❌ | 1 | 页码，≥ 1；越界/非法 → 400 `Validation_Error` |
| `per_page` | int | ❌ | 20 | 每页数量，1–100；越界/非法 → 400 `Validation_Error` |
| `host` | string | ❌ | — | 按主机地址过滤 |
| `username` | string | ❌ | — | 按 SSH 用户名过滤 |
| `remark` | string | ❌ | — | 按备注过滤 |

**Response**:

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "items": [ {主机凭证对象}, ... ],
    "pagination": { "page": 1, "per_page": 20, "total": 8, "total_pages": 1 }
  },
  "trace_id": "..."
}
```

### 2. 查询单个主机凭证

- **URL**: `/<host_id>`
- **Method**: `GET`
- **权限**: 🔓 公开
- **Response**: `data` 为主机凭证对象；不存在 → 404 `Resource_Not_Found`

### 3. 创建主机凭证

- **URL**: ``（完整路径 `/api/remotehosts`）
- **Method**: `POST`
- **权限**: 🔑 `oper` / `admin`
- **Body**:
  ```json
  { "host": "192.0.2.161", "username": "root", "password": "SshPass123", "remark": "DNS 主节点" }
  ```
- **Response**: HTTP **201**，`data` 为主机凭证对象（不含密码）
- **错误**: `host + username` 已存在 → 409 `Conflict`

### 4. 更新主机凭证

- **URL**: `/<host_id>`
- **Method**: `PUT`
- **权限**: 🔑 `oper` / `admin`
- **Body**（均可选，只传需修改字段）:
  ```json
  { "password": "NewSshPass456", "remark": "DNS 主节点（已换密）" }
  ```
- **说明**: 未提供任何有效字段时直接返回当前对象（不算错误）；改动导致 `host + username` 重复 → 409
- 切换 `auth_type` 时目标认证方式必须已有可用凭证（库内已有或本次请求提供）：切到 `key` 无 `private_key` / 切到 `password` 无 `password` → 400 `Validation_Error`
- **Response**: `data` 为更新后的主机凭证对象

### 5. 删除主机凭证

- **URL**: `/<host_id>`
- **Method**: `DELETE`
- **权限**: 🔑 `oper` / `admin`
- **说明**: ⚠️ 硬删除，删除后其 `host_id` 无法再用于 hosts 操作
- **Response**: `data` 为被删除的主机凭证对象；不存在 → 404

---

## 二、远程 /etc/hosts 操作

以下接口均通过 JSON Body 传 `host_id`（引用第一部分登记的主机凭证），服务端 SSH（连接超时 10s）到目标机执行。

### 6. 分页读取 /etc/hosts

- **URL**: `/read`
- **Method**: `POST`
- **权限**: 🔑 `oper` / `admin`
- **Body**:
  ```json
  { "host_id": 3, "page": 1, "per_page": 100 }
  ```
- **说明**: 过滤注释行与空行后按行分页（`page` 默认 1，`per_page` 默认 100，上限 500；越界/非法 → 400 `Validation_Error`）
- **Response**: `data` 结构见 0.3；`total` 为有效行总数

### 7. 批量添加 hosts 记录

- **URL**: `/bulk-add`
- **Method**: `POST`
- **权限**: 🔑 `oper` / `admin`
- **Body**:
  ```json
  { "host_id": 3, "raw_data": "192.168.1.10 web01 api\n10.0.0.5 db", "base_domain": "example.com" }
  ```

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `host_id` | int | ✅ | 目标主机凭证 ID，缺失 → 400 `Validation_Error`（message：`缺少必填参数 host_id、raw_data`） |
| `raw_data` | string | ✅ | 多行文本，格式见 0.4 |
| `base_domain` | string | ❌ | 自动拼接到主机名（已含该域名的不重复拼接） |

- **执行模型**: 逐条处理，**部分成功** —— 每条记录独立返回状态，HTTP 层始终 200
- **Response**:
  ```json
  {
    "code": "success",
    "message": "批量添加完成",
    "data": {
      "results": [
        { "ip": "192.168.1.10", "hostname": "web01.example.com", "status": "success", "reason": "" },
        { "ip": "192.168.1.10", "hostname": "api.example.com", "status": "skipped", "reason": "记录已存在" },
        { "ip": "999.0.0.5", "hostname": "db.example.com", "status": "failed", "reason": "IP 格式无效" }
      ]
    },
    "trace_id": "..."
  }
  ```

| `status` | 含义 |
|----------|------|
| `success` | 追加写入成功（`echo 'ip hostname' >> /etc/hosts`） |
| `skipped` | 完全相同的 `IP + 主机名` 行已存在，跳过 |
| `failed` | IP 格式无效 / 写入失败（`reason` 带具体原因） |

### 8. 批量删除 hosts 记录

- **URL**: `/bulk-delete`
- **Method**: `POST`
- **权限**: 🔑 `oper` / `admin`
- **Body**: 同 bulk-add（`host_id` + `raw_data` + 可选 `base_domain`）
- **执行模型**: 逐条以 `IP + 主机名` 整行精确匹配后 `sed -i` 删除；部分成功模型同上
- **Response**: `message` 为 `批量删除完成`，`data.results` 结构同上：
  - `skipped`: `记录不存在`
  - `failed`: IP 格式无效 / 删除失败
- **SSH 错误**（与其余 hosts 接口一致）：认证失败 → 400 `SSH_Auth_Failed`；连接/命令执行失败 → 503 `Service_Unavailable`（message 含具体原因）

### 9. 单条件搜索 hosts 记录

- **URL**: `/search`
- **Method**: `POST`
- **权限**: 🔑 所有已登录角色
- **Body**:
  ```json
  { "host_id": 3, "ip": "192.168.1.", "hostname": "web01", "base_domain": "example.com", "fuzzy": true, "page": 1, "per_page": 100 }
  ```

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `host_id` | int | ✅ | 缺失 → 400 `Validation_Error`（message：`缺少必填参数 host_id`） |
| `ip` | string | 二选一 | 与 `hostname` 至少提供一个，否则 400 `Validation_Error`（message：`请至少提供 ip 或 hostname 之一`） |
| `hostname` | string | 二选一 | 主机名；提供 `base_domain` 时按 `hostname.base_domain` 匹配 |
| `base_domain` | string | ❌ | 拼接基础域名 |
| `fuzzy` | bool | ❌ | 默认 false。见下方匹配规则 |
| `page` / `per_page` | int | ❌ | 默认 1 / 100（`page` ≥ 1，`per_page` 1–500；越界/非法 → 400 `Validation_Error`） |

**匹配规则**（服务端拉取全部有效行后内存过滤，IP 与 hostname 条件为 **AND** 关系）:

| 条件 | `fuzzy=false` | `fuzzy=true` |
|------|---------------|--------------|
| `ip` | 行 IP 字段完全相等 | 行 IP 以 `ip` 为前缀 |
| `hostname` | 行内**任一**主机名/别名字段与目标完全相等 | 行内任一主机名/别名字段**包含**目标子串 |

- **Response**: `data` 结构见 0.3（`total` 为命中行数）

### 10. 批量搜索 hosts 记录

- **URL**: `/batch-search`
- **Method**: `POST`
- **权限**: 🔑 `oper` / `admin`
- **Body**:
  ```json
  { "host_id": 3, "ip_list": ["192.168.1.10", "10.0.0.5"], "hostname_list": ["web01", "db"], "base_domain": "example.com", "fuzzy": false, "page": 1, "per_page": 100 }
  ```

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `host_id` | int | ✅ | 缺失 → 400 `Validation_Error`（message：`缺少必填参数 host_id`） |
| `ip_list` | list[str] | 二选一 | 与 `hostname_list` 至少提供一个，否则 400 `Validation_Error` |
| `hostname_list` | list[str] | 二选一 | 同上；`base_domain` 对列表内每个主机名生效 |
| `base_domain` / `fuzzy` / `page` / `per_page` | — | ❌ | 语义同接口 9（分页越界/非法 → 400 `Validation_Error`） |

- **匹配规则**: 行命中 `ip_list` 中**任一** IP，且命中 `hostname_list` 中**任一**主机名（AND 关系；单侧未提供时该侧视为全命中）；精确/模糊语义同接口 9
- **Response**: `data` 结构见 0.3，合并所有命中结果统一分页

---

## 3. 示例

```bash
# 读取某主机 /etc/hosts 第一页
curl -X POST http://<host>:5000/api/remotehosts/read \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"host_id": 3, "page": 1, "per_page": 200}'

# 批量添加（自动拼接域名）
curl -X POST http://<host>:5000/api/remotehosts/bulk-add \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"host_id": 3, "raw_data": "192.168.1.10 web01 api", "base_domain": "example.com"}'

# 批量搜索
curl -X POST http://<host>:5000/api/remotehosts/batch-search \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"host_id": 3, "hostname_list": ["web01","db"], "base_domain": "example.com"}'
```

---

## 4. 错误响应

| 场景 | HTTP | `code` | 适用接口 |
|------|------|--------|----------|
| Body 缺少 `host_id`（或 `raw_data`） | 400 | `Validation_Error` | 6–10 |
| search 未提供 ip/hostname 条件 | 400 | `Validation_Error` | 9 |
| batch-search 两个列表均未提供 | 400 | `Validation_Error` | 10 |
| raw_data 解析失败 / 无有效记录 | 400 | `Validation_Error` | 7、8 |
| 分页参数越界/非法（`page` < 1、`per_page` 超上限或非整数） | 400 | `Validation_Error` | 1、6、9、10 |
| SSH 认证失败（存储的凭证过期） | 400 | `SSH_Auth_Failed` | 6–10 |
| 参数校验失败（host 格式等） | 400 | `Validation_Error` | 3、4 |
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` | 写操作 |
| 角色权限不足 | 403 | `Insufficient_Permissions` | 写操作 |
| `host_id` 对应凭证不存在 | 404 | `Resource_Not_Found` | 2、4–10 |
| `host + username` 重复 | 409 | `Conflict` | 3、4 |
| SSH 连接失败 / 超时 | 503 | `Service_Unavailable` | 6–10 |

---

## 5. 备注（实现约定）

1. **SSH 执行方式**: 读取用 `grep`/`sed` 过滤分页；添加用 `echo >> /etc/hosts`（参数经 `shlex.quote` 转义）；
   删除用 `sed -i -E` 按转义后的正则整行删除。目标机需为 Linux；root 用户需有 `/etc/hosts` 写权限，
   非 root 用户需具备 sudo 权限（语义见 0.5）。
2. **搜索为拉全量后内存过滤**: 超大 hosts 文件（数万行）时 9/10 接口耗时随文件行数增长。
3. **部分成功模型**: bulk-add / bulk-delete 单条失败不回滚已成功条目，前端应按 `results[].status` 逐条展示。
4. **审计**: 增删操作会记录成功变更的完整记录明细（ip/hostname 列表）；读与搜索记录查询条件。
5. **已知小问题**: 路由层读取操作人用户名的属性（`request.current_user_name`）当前未被鉴权装饰器注入，
   审计日志中 `operator_username` 可能为空（`operator_id` 正常），待修复。
6. 创建接口要求 `Authorization` 合法，否则在参数校验前即返回 401；凭证密码与私钥均加密入库，请控制库表访问权限。
