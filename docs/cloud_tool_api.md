# 🧰 云工具 API 文档

> 对应模块 `app/routes/cloud_tool.py` / `app/services/cloud_tool_service.py`。
> **Base URL**: `http://<host>:5000/api/cloud-tools`
> **认证方式**: 除「阿里云地域列表」外均需携带 `Authorization: Bearer <token>`（详见 [auth_api.md](./auth_api.md)）

提供跨云平台的实用查询工具：地域字典、多账号 RAM/IAM 子用户批量查询、IP（EIP/IPv6）定位与实例详情查询。
云账号凭证来自 [cloud_account](./cloud_account_api.md) 模块（请求中的 `account_id` / `account_ids` 均为云账号记录的 `id`）。

**部分成功模型**: 批量类接口（3/5/6）对多账号并发查询，单账号失败不影响其他账号 ——
HTTP 层始终 200，失败账号在结果条目中以非空 `error` 字段标出（成功条目 `error` 为
`null`）。单账号失败原因为上游云平台 `CIDError` 时，该行 `error` 为英文结构化摘要
（形如 `CIDServerError: cloud=aliyun module=RAM method=... code=Fake.Code request_id=...:
...`，实例字段按实际存在性输出），其余错误仍为原异常文本；审计日志同步记录成功账号数。

---

## 1. 获取阿里云地域列表

- **URL**: `/aliyun/regions`
- **Method**: `GET`
- **权限**: 🔓 无需登录
- **参数**: 无
- **说明**: 优先返回**应用启动时**用第一个阿里云账号拉取并缓存的地域列表；无账号或拉取失败时
  返回**内置静态兜底数据**（随仓库分发的公开地域元数据，永不为空数组）。
  运行期新建阿里云账号后**无需重启**：下次调用本接口自动升级为实时数据（5 分钟冷却，防坏凭证频繁打云 API）

**Response** `data`（阿里云 DescribeRegions 原始结构）:

```json
[
  { "RegionId": "cn-hangzhou", "RegionEndpoint": "ecs.cn-hangzhou.aliyuncs.com", "LocalName": "华东1（杭州）" },
  { "RegionId": "cn-shanghai", "RegionEndpoint": "ecs.cn-shanghai.aliyuncs.com", "LocalName": "华东2（上海）" }
]
```

---

## 2. 获取火山云地域列表

- **URL**: `/volcengine/regions`
- **Method**: `GET`
- **权限**: 🔑 所有已登录角色
- **说明**: 实时调用火山云 DescribeRegions。地域为火山云**全局数据**、与账号无关

**Query 参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `account` | string | ❌ | 云账号英文名（须为火山云账号）；不传则自动使用系统中第一个火山云账号的凭证 |

**Response** `data`:

```json
[ { "region_id": "cn-beijing" }, { "region_id": "cn-shanghai" } ]
```

- 已按 `region_id` 升序排序；火山云不返回地域显示名，前端可直接以 `region_id` 作为选项值与展示文本
- 错误：`account` 不存在或不是火山云账号 → 400 `Validation_Error`；系统中无任何火山云账号 → 404 `Resource_Not_Found`

---

## 3. 多账号批量查询 RAM/IAM 子用户

- **URL**: `/ram/users/batch`
- **Method**: `POST`
- **权限**: 🔑 `admin` / `oper`
- **支持厂商**: aliyun（RAM）、huaweicloud（IAM）、tencentcloud（CAM）、volcengine（IAM），各账号并发查询

**Body**:

```json
{ "account_ids": [1, 2, 5], "user_names": ["zhangsan", "lisi"] }
```

| 参数 | 类型 | 必填 | 限制 |
|------|------|:----:|------|
| `account_ids` | list[int] | ✅ | 1–10 个，不可重复；不存在或不支持的厂商 → 该条目 `error` 标记 |
| `user_names` | list[str] | ✅ | 1–30 个，不可重复，不允许空字符串 |

**Response** `data`（数组，每个账号一条）:

```json
[
  {
    "account_id": 1,
    "en_name": "main",
    "cn_name": "示例主账号",
    "cloud_provider": "aliyun",
    "users": [
      {
        "user_name": "zhangsan",
        "user_id": "28946xxxxxxxxx",
        "description": "运维子账号",
        "display_name": "张三",
        "phone_number": "138xxxxxxxx",
        "email": "zhangsan@example.com",
        "last_login_date": "2026-09-20T08:30:00Z"
      }
    ],
    "error": null
  },
  {
    "account_id": 5,
    "en_name": null,
    "cn_name": null,
    "cloud_provider": null,
    "users": [],
    "error": "Account 5 not found or unsupported cloud provider"
  }
]
```

**`users[]` 统一字段**（各厂商已归一化；厂商不提供的字段为空字符串）:

| 字段 | 说明 |
|------|------|
| `user_name` | 子用户名 |
| `user_id` | 用户唯一标识（阿里云 UserId / 华为云 id / 腾讯云 Uin / 火山云 id） |
| `description` | 描述备注 |
| `display_name` | 显示名（华为云/腾讯云恒为空） |
| `phone_number` | 手机号 |
| `email` | 邮箱 |
| `last_login_date` | 最后登录时间（华为云恒为空） |

> 某账号下未查到的用户名不会出现在该账号 `users` 中（不报错）。

---

## 4. 查询 IP（EIP/IPv6）实例详情

- **URL**: `/ip/instances`
- **Method**: `POST`
- **权限**: 🔑 所有已登录角色
- **支持厂商**: ⚠️ **仅阿里云**（其他厂商 → 400 `Validation_Error: 仅支持阿里云账号`）

**Body**:

```json
{
  "account_id": 1,
  "ip_version": "ipv4",
  "region_id": "cn-hangzhou",
  "ip_addresses": ["47.98.xxx.xxx"]
}
```

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `account_id` | int | ✅ | 阿里云账号 ID；不存在 → 404 |
| `ip_version` | string | ✅ | `ipv4`（EIP）或 `ipv6` |
| `region_id` | string | ✅ | 地域 ID（可取自接口 1） |
| `instance_ids` | list[str] | 二选一 | 实例 ID 列表（EIP 的 AllocationId / IPv6 的 Ipv6AddressId），1–100 个 |
| `ip_addresses` | list[str] | 二选一 | IP 地址列表，1–100 个 |

> `instance_ids` 与 `ip_addresses` **至少提供一个**，否则 400；两者可同时提供。

**Response** `data`:

```json
{
  "total": 1,
  "items": [
    {
      "eip_id": "eip-bp1xxxxxxxx",
      "eip_address": "47.98.xxx.xxx",
      "eip_name": "web-eip-01",
      "target_instance_id": "i-bp1xxxxxxxx",
      "target_instance_name": "web-server-01",
      "instance_type": "EcsInstance",
      "region_id": "cn-hangzhou",
      "real_bandwidth": 100,
      "bandwidth_package_id": "cbwp-bp1xxxxxxxx",
      "bandwidth_package_bandwidth": 2000,
      "isp": "BGP",
      "...": "（字段按实际查询结果存在性返回）"
    }
  ]
}
```

| 字段 | 说明 |
|------|------|
| `eip_id` | EIP 的 AllocationId / IPv6 的 Ipv6AddressId |
| `eip_address` | IP 地址 |
| `eip_name` | 名称 |
| `target_instance_id` / `target_instance_name` | 绑定的实例 ID / 名称（未绑定为 null；ipv4 由绑定信息补全） |
| `instance_type` | 绑定实例类型（如 EcsInstance / NetworkInterface / SlbInstance） |
| `region_id` | 地域 |
| `real_bandwidth` | 实际带宽（Mbps；IPv6 为 RealBandwidth） |
| `bandwidth_package_id` | 所属带宽包 ID（IPv6 为 IPv6 网关 ID） |
| `bandwidth_package_bandwidth` | 带宽包带宽 |
| `isp` | 线路（BGP / BGP_PRO / 静态单线等） |

> 仅返回本次查询实际存在的列；空值统一为 `null`。未命中任何实例时 `items` 为空数组、`total=0`。

---

## 5. 批量 IP 定位（反查所属账号/地域）

- **URL**: `/ip/location/batch`
- **Method**: `POST`
- **权限**: 🔑 所有已登录角色
- **用途**: 不知道 IP 属于哪个账号/地域时，在多个**阿里云**账号中并发反查（基于阿里云 Anti-DDoS 公共 API，固定 cn-hangzhou 接入，可定位任意地域的 IP）
- **支持厂商**: ⚠️ 仅阿里云账号参与查询；非阿里云账号条目以 `error` 标记

**Body**:

```json
{ "account_ids": [1, 2, 3], "ip_addresses": ["47.98.xxx.xxx", "36.151.xxx.xxx"] }
```

| 参数 | 类型 | 必填 | 限制 |
|------|------|:----:|------|
| `account_ids` | list[int] | ✅ | 1–20 个，不可重复 |
| `ip_addresses` | list[str] | ✅ | 1–**10** 个（阿里云 Anti-DDoS API 限制），不可重复 |

**Response** `data`（数组，每个账号一条）:

```json
[
  {
    "account_id": 1,
    "en_name": "main",
    "cn_name": "示例主账号",
    "cloud_provider": "aliyun",
    "items": [
      {
        "InstanceId": "eip-bp1xxxxxxxx",
        "InstanceType": "eip",
        "InternetIp": "47.98.xxx.xxx",
        "Region": "cn-hangzhou"
      }
    ],
    "error": null
  }
]
```

| 字段 | 说明 |
|------|------|
| `InstanceId` | 实例 ID（EIP/IPv6/ECS） |
| `InstanceType` | 实例类型：`eip` / `ipv6` / `ecs` |
| `InternetIp` | 查询的 IP 地址 |
| `Region` | IP 所在地域 ID |

> IP 不属于某账号时，该账号 `items` 为空数组（`error` 仍为 null）。前端可据此判断 IP 归属账号。

---

## 6. 批量 IP 定位 + 自动获取详情

- **URL**: `/ip/location/batch-with-details`
- **Method**: `POST`
- **权限**: 🔑 所有已登录角色
- **用途**: 在接口 5 的基础上，对定位到的 IP 按地域分组后自动调用接口 4 的逻辑拉取**完整实例详情**，一次请求返回终态结果

**Body**: 与接口 5 完全一致（`account_ids` ≤ 20，`ip_addresses` ≤ 10）。

**Response** `data`: 外层结构与接口 5 相同，但 `items[]` 替换为接口 4 的**详情结构**
（`eip_id` / `eip_address` / `eip_name` / `target_instance_id` / `target_instance_name` / `instance_type` / `region_id` / `real_bandwidth` / `bandwidth_package_id` / `bandwidth_package_bandwidth` / `isp`）。

- IP 版本按地址自动判断（含 `:` 视为 ipv6）
- **非 EIP 兜底**（2026-11-29）：ECS 直挂公网 IP 等在 EIP/IPv6 详情表查不到的地址，用定位条目映射为同一详情结构返回——`instance_type` 为 `ecs`，`target_instance_id` / `target_instance_name` / `region_id` 取自定位结果，`eip_id` / `eip_name` 与带宽、isp 字段为 `null`；条目不再静默丢失
- 某账号详情查询失败时该条目 `error` 标记 `Query details for region xxx failed: ...`，其余账号不受影响
- 耗时比接口 5 长（定位 + 详情两段查询），建议前端加 loading 状态

---

## 7. 示例

```bash
# 火山云地域
curl "http://<host>:5000/api/cloud-tools/volcengine/regions" \
  -H "Authorization: Bearer <token>"

# 批量查询 RAM 子用户
curl -X POST http://<host>:5000/api/cloud-tools/ram/users/batch \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"account_ids":[1,2],"user_names":["zhangsan","lisi"]}'

# IP 定位 + 详情
curl -X POST http://<host>:5000/api/cloud-tools/ip/location/batch-with-details \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"account_ids":[1,2,3],"ip_addresses":["203.0.113.60"]}'
```

---

## 8. 错误响应

| 场景 | HTTP | `code` |
|------|------|--------|
| 写操作缺少 JSON body | 400 | `Validation_Error`（message：`请求体必须为 JSON`） |
| 参数校验失败（列表超长/重复/为空、ip_version 非法等） | 400 | `Validation_Error` |
| 接口 4 传入非阿里云账号 | 400 | `Validation_Error` |
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` |
| 角色权限不足（如 user 调 RAM 批量查询） | 403 | `Insufficient_Permissions` |
| 账号不存在（接口 2 未指定 `account` 且系统无火山云账号 / 接口 4） | 404 | `Resource_Not_Found` |
| 上游云平台接口错误（接口 2 火山地域 / 接口 4 IP 实例查询，CID 客户端 strict 模式） | 502 | `Cloud_Upstream_Error`（`message` 为中文前缀 + 括号细节，如「云平台权限不足（aliyun，Forbidden.RAM）」，语义同 [cloud_monitor_api.md](./cloud_monitor_api.md)） |

> 批量接口（3/5/6）**不因单账号云平台错误整体失败**：HTTP 仍为 200，失败行
> `error` 非空且为该账号的错误摘要（`CIDError` 时含异常类名与 `code` 等结构化字段），
> 其余账号结果正常返回。

---

## 9. 备注（实现约定）

1. 批量接口内部使用 `asyncio` 并发调用云 API，允许部分失败（partial_success），审计日志记录成功账号数。
2. 接口 3 腾讯云查询单次 limit=15；火山云 IAM 固定 cn-beijing 接入、并发 ≤ 10。
3. 接口 5/6 的 `ip_addresses` 上限 10 是阿里云 Anti-DDoS `DescribeEipAddresses` 批量限制，超出返回 400。
4. 每次调用均写审计日志（操作人、查询的账号/IP/用户名、成功状态）。
