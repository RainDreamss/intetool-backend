# 📊 云监控 - 共享带宽包 API 文档

> 面向前端的接口文档，对应服务层 `app/services/cloud_monitor_service.py`。
> 本模块用于查询**多云共享带宽包**及其内部 **EIP 带宽排行**，当前支持三家云厂商：
> **阿里云（aliyun）**、**华为云（huaweicloud）**、**火山引擎（volcengine）**。

---

## 0. 通用约定

| 项 | 说明 |
|----|------|
| **Base URL** | `http://<host>:5000`（以实际部署为准） |
| **Content-Type** | `application/json` |
| **请求方式** | 全部为 `POST`，参数放在 JSON body |
| **认证** | 🔑 需 `Authorization: Bearer <token>`（全角色；2026-11-28 起强制，未带 token 返回 401 `Missing_Token`） |
| **云厂商** | 前端**无需指定厂商**，后端根据 `account`（云账号英文名）自动判断并分发 |

### 统一响应外壳

所有接口返回统一 JSON 结构：

```json
{
  "code": "success",
  "message": "成功",
  "data": { },
  "trace_id": "5941dff21377"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `code` | string | 业务状态码。成功为 `"success"`；失败为错误码（见下表） |
| `message` | string | 人类可读提示 |
| `data` | object \| null | 业务数据，出错时为 `null` |
| `trace_id` | string | 链路追踪 ID，排查问题时请提供 |

> ⚠️ HTTP 状态码与业务 `code` 并存：成功为 `200 / code=success`；失败时 HTTP 状态码与 `code` 一并返回。

### 错误码表

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 401 | `Missing_Token` / `Invalid_Token` | 未携带 Authorization 头 / Token 无效或过期（2026-11-28 起强制鉴权） |
| 400 | `Validation_Error` | 账号不存在；阿里云/火山云缺少 `region_id`；`direction`/`statistics_approach`/`datetime` 取值非法；请求体缺必填字段；不支持的云厂商 |
| 404 | `Resource_Not_Found` | 带宽包不存在（ID 或地域错误）；带宽包内无 EIP；查询时段无监控数据 |
| 502 | `Cloud_Upstream_Error` | 上游云平台接口错误（CID 客户端 strict 模式）：权限不足 / 服务未开通 / 请求限流 / 网络异常 / 服务异常 / 业务错误 / 参数错误 / 其他接口异常；`message` 为中文前缀 + 括号细节（如「云平台权限不足（aliyun，Forbidden.RAM）」），`cloud`/`code` 缺失时省略对应细节 |
| 500 | `Internal_Error` | 未预期的服务内部异常（全局异常处理器，`data` 含 `error_id`） |

> ⚠️ 上游云平台错误会令**整次查询失败**（不再返回部分结果）：CID 客户端强制
> `strict=True`，任一云 API 调用抛出 `CIDError` 即翻译为 502 `Cloud_Upstream_Error`。
> 底层错误上下文（`cloud/module/method/code/request_id/region_id`）只记服务端日志，不回显。

出错响应示例：

```json
{
  "code": "Resource_Not_Found",
  "message": "共享带宽包（ID：bwp-xxx）不存在",
  "data": null,
  "trace_id": "c68c77082209"
}
```

---

## 1. 获取带宽包列表

一次性返回某账号下的**全部共享带宽包**，供前端渲染下拉/列表让用户选择，**无需用户手动输入带宽包 ID**。选中的 `id` 即作为「带宽排行查询」接口的 `id` 请求参数。

- **URL**：`/api/cloud-monitor/packages`
- **Method**：`POST`

### 请求参数

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `account` | string | ✅ | 云账号英文名（如 `volcengine-main` / `main` / `huawei`） |
| `region_id` | string | 视厂商 | 地域 ID。**阿里云、火山云必填**；**华为云忽略**（全球带宽包不区分地域，一次性返回全部） |

### 各厂商行为

| 厂商 | `region_id` | 返回范围 |
|------|:-----------:|----------|
| 阿里云 | 必填 | 该地域下全部共享带宽包（CBWP） |
| 火山云 | 必填 | 该地域下全部共享带宽包（BandwidthPackage） |
| 华为云 | 忽略 | 全部全球带宽包（GBWP，固定 `cn-north-4` 接入） |

### 响应 `data`

```json
{
  "items": [
    {
      "bandwidth_spec": 2000,
      "id": "bwp-7v9hi2ag1f5s72200rqzf8q8",
      "name": "demo-download-sh-mob-001",
      "isp": "ChinaMobile_Value",
      "region": "cn-shanghai"
    }
  ]
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `bandwidth_spec` | int | 带宽包规格（Mbps） |
| `id` | string | 带宽包 ID（→ 排行查询接口的 `id` 请求参数） |
| `name` | string | 带宽包名称 |
| `isp` | string \| null | 运营商/线路 |
| `region` | string \| null | 地域（阿里云 RegionId / 火山云 region_id / 华为云 access_site） |

> 三家厂商的列表结构**完全一致**（均用 `id`）。无数据时 `items` 为空数组。

### 示例

```bash
# 火山云（需地域）
curl -X POST http://<host>:5000/api/cloud-monitor/packages \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"account": "volcengine-main", "region_id": "cn-shanghai"}'

# 华为云（无需地域）
curl -X POST http://<host>:5000/api/cloud-monitor/packages \
  -H "Content-Type: application/json" \
  -d '{"account": "huawei"}'
```

---

## 2. 查询带宽包内 EIP 带宽排行

查询指定共享带宽包内各 EIP 在**某个时间点**的带宽，并按带宽降序排行，含**昨日同时段同比**。

- **URL**：`/api/cloud-monitor/bandwidth-rank`
- **Method**：`POST`

### 请求参数

| 参数 | 类型 | 必填 | 默认 | 说明 |
|------|------|:----:|------|------|
| `account` | string | ✅ | — | 云账号英文名 |
| `id` | string | ✅ | — | 带宽包 ID（取自「带宽包列表」接口的 `id`） |
| `direction` | string | ✅ | — | 流量方向：`out`（出/上行）或 `in`（入/下行） |
| `region_id` | string | 视厂商 | — | 地域 ID。**阿里云、火山云必填**；华为云不需要 |
| `datetime` | string | ❌ | 当前时间 | 查询时间点，格式 `YYYY-MM-DDTHH:MM`（如 `2026-09-21T14:30`）。不可晚于当前时间，且不超过 30 天前 |
| `display_size` | int | ❌ | 100 | 返回条数上限，范围 1–1000 |
| `statistics_approach` | string | ❌ | `max` | 时间窗内二次统计方式：`last`/`max`/`min`/`avg`/`max_95`/`sum` |

> **查询时间窗**：以 `datetime` 为终点的 **5 分钟** 窗口（`[datetime-5min, datetime]`）。
> `previous_day_bandwidth` 为**前一天同一 5 分钟窗口**的值，用于同比。

### 响应 `data`

```json
{
  "bandwidth_package_attrs": {
    "bandwidth_spec": 89500,
    "name": "示例业务-上海-下载合并-移动",
    "id": "bwp-22jjcbq0nzhfk7r2qr2ck9h2o",
    "queried_bandwidth_sum": 18409.18,
    "queried_bandwidth_proportion": 20.57
  },
  "items": [
    {
      "eip_id": "eip-bp1xxxxxxxx",
      "eip_address": "203.0.113.50",
      "eip_name": "eip-bp1xxxxxxxx",
      "instance_type": "NetworkInterface",
      "target_instance_id": "i-bp1xxxxxxxx",
      "target_instance_name": "demo-download-0169",
      "query_bandwidth": 3285.27,
      "previous_day_bandwidth": 2959.87,
      "bandwidth_delta": 325.4,
      "proportion": 3.67
    }
  ]
}
```

#### `bandwidth_package_attrs`（带宽包汇总）

| 字段 | 类型 | 说明 |
|------|------|------|
| `bandwidth_spec` | int | 带宽包规格（Mbps） |
| `name` | string | 带宽包名称 |
| `id` | string | 带宽包 ID（三家厂商已统一为 `id`） |
| `queried_bandwidth_sum` | float | 本次返回 items 的带宽合计（Mbps） |
| `queried_bandwidth_proportion` | float | `queried_bandwidth_sum` 占 `bandwidth_spec` 的百分比（%） |

#### `items[]`（单条 EIP，按带宽降序）

| 字段 | 类型 | 单位 | 说明 |
|------|------|------|------|
| `eip_id` | string | — | EIP/GEIP ID |
| `eip_address` | string | — | IP 地址 |
| `eip_name` | string \| null | — | EIP 名称（火山云未设名时默认等于 `eip_id`） |
| `instance_type` | string \| null | — | 绑定实例类型（如 `EcsInstance`/`NetworkInterface`/`ClbInstance`/`Nat`/`SlbInstance`） |
| `target_instance_id` | string \| null | — | 最终绑定实例 ID（网卡会回溯到其挂载的 ECS） |
| `target_instance_name` | string \| null | — | 最终绑定实例名称 |
| `query_bandwidth` | float | Mbps | 查询时段带宽 |
| `previous_day_bandwidth` | float | Mbps | 昨日同时段带宽 |
| `bandwidth_delta` | float | Mbps | 差值 = `query_bandwidth − previous_day_bandwidth` |
| `proportion` | float | % | `query_bandwidth` 占 `bandwidth_spec` 的百分比 |

> `items` 已按带宽降序排列，条数受 `display_size` 限制。字段值为空时返回 `null`。

### 示例

```bash
# 火山云
curl -X POST http://<host>:5000/api/cloud-monitor/bandwidth-rank \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{
        "account": "volcengine-main",
        "id": "bwp-22jjcbq0nzhfk7r2qr2ck9h2o",
        "direction": "out",
        "region_id": "cn-shanghai",
        "display_size": 10,
        "statistics_approach": "max"
      }'

# 阿里云（需地域）
curl -X POST http://<host>:5000/api/cloud-monitor/bandwidth-rank \
  -H "Content-Type: application/json" \
  -d '{"account":"main","id":"cbwp-xxx","direction":"out","region_id":"cn-hangzhou"}'

# 华为云（无需地域）
curl -X POST http://<host>:5000/api/cloud-monitor/bandwidth-rank \
  -H "Content-Type: application/json" \
  -d '{"account":"huawei","id":"<gbwp_id>","direction":"out"}'
```

---

## 3. 枚举参考

### `direction`（流量方向）
| 值 | 含义 | 阿里云指标 | 华为云指标 | 火山云指标 |
|----|------|-----------|-----------|-----------|
| `out` | 出方向 / 上行 | net_tx.rate | upstream_bandwidth | OutBPS |
| `in` | 入方向 / 下行 | net_rx.rate | downstream_bandwidth | InBPS |

### `statistics_approach`（时间窗内二次统计）
`last`（最新值）、`max`（最大值）、`min`（最小值）、`avg`（平均值）、`max_95`（95 分位值）、`sum`（求和）

---

## 4. 已知问题 / 前端注意事项

1. **带宽包 ID 已全面统一为 `id`**：`/api/cloud-monitor/bandwidth-rank` 的**请求参数**与**响应** `bandwidth_package_attrs` 均使用 `id`（此前请求参数为 `cbwp_id`，响应中华为云为 `id`、阿里云/火山云为 `cbwp_id`，现已全部统一）。前端若曾按旧结构对接：请求体改用 `id`、响应改读 `attrs.id`。
2. **关键字过滤由前端本地完成，后端不做服务端过滤**：后端无缓存，加条件即重查云 API，成本高，前端 SharedBandwidth.vue 的 applyFilter 对已返回结果按 EIP 名/实例名本地匹配（表格/图表/导出同源跟随）。原预留字段 `keyword` / `match_type` 已于 2027-01-01 从请求 schema 移除（从未被消费、无调用方）；请求体携带这两个遗留字段会按未知字段静默忽略，不再校验报错。
3. **`eip_name`**：火山云若未给 EIP 设自定义名，会默认等于 `eip_id`，属正常现象。
4. **列表接口与排行接口的 `region_id` 要求一致**：阿里云、火山云必须传；华为云可不传。
5. 「带宽包列表」返回的 `id` 直接作为「排行查询」的 `id` 请求参数使用，两者地域需一致。

---

## 5. 配套接口：火山云地域列表（cloud_tool 模块）

火山云的「带宽包列表 / 排行查询」都必须提供 `region_id`，前端可通过此接口获取可用地域渲染下拉框。

- **URL**：`/api/cloud-tools/volcengine/regions`
- **Method**：`GET`
- **认证**：🔑 需 `Authorization: Bearer <token>`（它会实时调用火山云 API）

### 请求参数（Query）

| 参数 | 类型 | 必填 | 说明 |
|------|------|:----:|------|
| `account` | string | ❌ | 云账号英文名。地域为火山云**全局数据**、与账号无关；不传则自动使用系统中第一个火山云账号 |

### 响应 `data`

```json
[
  { "region_id": "ap-southeast-1" },
  { "region_id": "cn-beijing" },
  { "region_id": "cn-shanghai" }
]
```

- 已按 `region_id` 升序排序；火山云接口**不返回地域显示名**，前端可直接以 `region_id` 同时作为选项值和展示文本。
- 错误：`account` 不存在或不是火山云账号 → 400 `Validation_Error`；未带 token → 401 `Missing_Token`。

> 阿里云地域请继续用既有的 `GET /api/cloud-tools/aliyun/regions`（读启动时缓存的静态配置，返回含 `RegionId`/`LocalName` 等字段的列表，无需鉴权）；华为云全球带宽包不区分地域，无需地域接口。
