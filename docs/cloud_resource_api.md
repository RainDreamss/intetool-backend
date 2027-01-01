# 📦 云资产清单 API 文档

> 面向前端的接口文档，对应路由 `app/routes/cloud_resource.py`、服务层 `app/services/cloud_resource_service.py`。
> 本模块把各云账号的资源清单**持久化为平台资产数据**（后期资产管理系统的基座）：
> 前端提供各账号的云资源清单页，「刷新资产」触发后台同步任务，资产落库后供浏览、
> 筛选与后续告警规则扫描使用。
>
> **交付节奏**：四云已齐，支持 **阿里云（aliyun）**、**火山引擎（volcengine）**、
> **腾讯云（tencentcloud）** 与 **华为云（huaweicloud）**；未知 provider 发起
> 同步仍返回 400，查询类接口不受影响。

---

## 0. 通用约定

| 项 | 说明 |
|----|------|
| **Base URL** | `http://<host>:5000`（以实际部署为准） |
| **Content-Type** | `application/json` |
| **认证** | 🔑 需 `Authorization: Bearer <token>`；发起/取消同步需 `admin` 或 `oper` 角色 |
| **账号引用** | 一律用云账号英文名 `account`（即 `/api/cloud-accounts` 的 `en_name`） |
| **时间字段** | 一律带 `+00:00` 偏移的 ISO 8601 字符串或 `null`（UTC） |

统一响应外壳与全局错误码约定见 [auth_api.md](./auth_api.md) 与 [README.md](./README.md#四通用约定)。

### 后台任务模型（重要）

资源同步是**分钟级后台任务**（万级资源全量拉取 3-4 分钟起步），接口立即返回任务行，
前端**轮询** `GET /api/resources/syncs/<id>` 获取进度：

| status | 含义 | 前端建议 |
|--------|------|----------|
| `pending` | 已创建，等待线程拾取 | 显示排队中 |
| `running` | 拉取中（`phase`: counts=概览 / details=明细；`progress`: 0-100） | 进度条 |
| `success` | 完成且行数与概览计数一致 | 正常展示 |
| `partial` | 完成但明细行数明显少于概览计数（`error` 有说明） | **黄色警示**，数据可能不全 |
| `failed` | 失败（`error` 为原因摘要） | 红色提示；**不要展示成"0 个资源"** |

> ⚠️ **空结果 ≠ 无资源**：CID strict 模式下云 API 权限/限流/服务端/参数级错误会
> 显式上抛 `CIDError`，任务直接 `failed`（`error` 为英文紧凑摘要，含异常类名与
> `cloud/module/method/code/request_id/region_id` 等非空字段）。后端另用「明细行数
> vs 概览计数」一致性校验作为双保险，兜底云侧成功返回空/偏少结果：全空而概览有数
> → `failed`；明显偏少 → `partial`。前端务必按状态渲染，`failed` 时引导用户检查
> RAM 授权而不是展示空清单。

### 模块错误码

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 400 | `Validation_Error` | 未知 provider（四云已齐，仍是 400）；请求体缺必填或字段校验失败 |
| 401 | `Missing_Token` / `Invalid_Token` | 未携带 / 无效 Token |
| 403 | `Insufficient_Permissions` | 角色不足（发起/取消同步需 admin/oper） |
| 404 | `Resource_Not_Found` | 账号 / 同步任务不存在 |
| 409 | `Conflict` | 该账号已有 pending/running 的同步任务；取消已结束的任务 |

### 阿里云前置条件

- **资源中心（ResourceCenter）需一次性开通**（免费）。前置探测在后台同步任务内执行：
  未开通或初始化中时任务以 `status=failed` 结束，`error` 为引导文案（前缀
  `ValidationError: `，如未开通 / `阿里云资源中心正在初始化（InitialStatus=...）`），
  发起接口本身仍返回 202；开通需主账号操作，或为子用户额外授权 `EnableResourceCenter` +
  `ram:CreateServiceLinkedRole`。
- 子用户建议授权：`AliyunResourceCenterReadOnlyAccess`。注意 SearchResources
  **只返回调用者有权限的资源**：要真全量清单，还需各产品只读权限（如
  `AliyunECSReadOnlyAccess` 等），否则清单天然缺失。

### 火山引擎前置条件

- **资源中心（ResourceCenter）需一次性开通**（免费）。前置探测在后台同步任务内执行：
  未开通时任务以 `status=failed` 结束，`error` 为「火山引擎资源中心未开通，无法拉取
  资源清单。开通为一次性免费操作，需在火山控制台开通（只读密钥无法代开通），开通后
  重试同步。」（前缀 `ValidationError: `），发起接口本身仍返回 202。平台**不代开通**：
  开通是账号级写操作，只读密钥无法执行，平台只做状态检查与引导。
- 开通初期 `init_status=Pending` **不阻塞同步**（实测该阶段清单查询已可用，与阿里
  需等待 `InitialStatus=Finished` 不同）。
- **resource_id 消歧**：火山资源中心存在 resource_id 非全局唯一的附属对象（如
  Kafka.allowlist 每地域一份、id 均为 `default`，iam.project 默认项目的 id 也是
  `default`）。平台资产唯一键是 `(账号, resource_id)`，为防多行合并丢行，同步时对
  **同批出现 ≥2 次**的 id 合成为 `原生id@资源类型@地域` 落库（仅出现 1 次的保持
  原生值）；原生 id 仍可在库内 `raw_json` 查到。附属对象不参与告警规则绑定，扫描
  覆盖判定不受影响。
- 建议授予资源中心只读权限；与阿里同理，清单只包含调用者有权限读取的资源。

### 腾讯云前置条件

- **资源中心（cloudrc）需一次性开通**（免费）。⚠️ CID 没有 cloudrc 开通状态的
  探测 API，平台**不做前置检查**：未开通时同步任务以 `failed` 结束（拉取报错在
  strict 下显式失败，空结果由一致性校验兜底），而不是阿里/火山那样在发起阶段
  返回 400 预检提示。
- cloudrc 为**准实时采集**：新建资源可能短暂不可见，稍后重新同步即可。
- **无服务端计数 API**：概览计数由明细在平台本地聚合，`expected_total` 恒为
  `null`，因此**没有 `partial` 状态**——`fetched=0` 一律判 `failed`（可疑），
  `fetched>0` 判 `success`。校验强度弱于阿里/火山：`failed` 时请重点检查
  cloudrc 开通状态与资源中心只读授权。

### 华为云前置条件

- **无开通前置**：华为 RMS（资源管理服务）是**全局服务**（GlobalCredentials，
  接入地域默认 `cn-north-4`），没有需要一次性开通的资源中心开关，平台不做
  前置探测。
- `fetch_resources_summary` 是**服务端独立概览**（CollectAllResourcesSummary，
  provider→type→region 计数），与明细是两次独立请求，因此 `expected_total`
  校验有效，`partial` 语义与阿里/火山一致。RMS 调用失败在 strict 下显式上抛
  `CIDError`（任务 `failed`）；一致性校验作为双保险兜底云侧成功返回空/偏少
  结果（概览有数而明细为 0 → `failed`，明显偏少 → `partial`）。
- **全局资源 region 为 `global`**：IAM 等全局资源的 `region_id` 为 `global`，
  平台原样入库（不参与告警规则的地域清单，见
  [alarm_rule_api.md](./alarm_rule_api.md)）。
- **cdn.domains 的 id/name 对调适配**：CID 观察到 `cdn.domains` 的 id/name
  返回不统一，沿老脚本语义对调后落库（`resource_id` 取 name 字段）。该方
  向尚无真实华为账号验证，属**残留验证项**，首次真实同步后需复核。
- 建议授予 RMS 只读权限；清单只包含调用者有权限读取的资源（同阿里/火山）。

---

## 1. 发起资产刷新

- **URL**：`/api/resources/sync`
- **Method**：`POST`
- **角色**：`admin` / `oper`
- **成功状态码**：`202 Accepted`（任务已受理，异步执行）

### 请求参数（JSON body）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `page_size` | int | ❌ | 明细分页大小（1-500，缺省用服务端配置，默认 100） |
| `sleep_seconds` | float | ❌ | 页间限流休眠秒数（0-30，缺省用服务端配置，默认 2.0） |

```json
{ "account": "aliyun-demo", "page_size": 100, "sleep_seconds": 2 }
```

### 响应示例

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "id": 12,
    "account_en_name": "aliyun-demo",
    "provider": "aliyun",
    "status": "pending",
    "phase": null,
    "progress": 0,
    "expected_total": null,
    "fetched_total": null,
    "upserted_count": 0,
    "gone_count": 0,
    "summary_by_type": null,
    "summary_by_region": null,
    "error": null,
    "cancel_requested": false,
    "created_by": 1,
    "created_at": "2026-12-06T08:00:00+00:00",
    "started_at": null,
    "finished_at": null
  },
  "trace_id": "5941dff21377"
}
```

---

## 2. 同步历史列表

- **URL**：`/api/resources/syncs`
- **Method**：`GET`（query 参数）
- **角色**：全角色

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ❌ | 按账号过滤 |
| `page` / `per_page` | int | ❌ | 分页（默认 1 / 20，per_page ≤ 100） |

响应为统一分页外壳：`data.items`（元素结构同第 1 节 data）+ `data.pagination`。

---

## 3. 同步任务详情（轮询端点）

- **URL**：`/api/resources/syncs/<sync_id>`
- **Method**：`GET`
- **角色**：全角色

响应 `data` 结构同第 1 节。任务进行中 `status=running`，`phase`/`progress` 更新；
终态为 `success` / `partial` / `failed`。

`summary_by_type` / `summary_by_region` 为云端概览计数（同步成功/部分成功时写入）：

```json
"summary_by_type": [
  { "group_name": "ACS::ECS::Instance", "count": 17 },
  { "group_name": "ACS::OSS::Bucket", "count": 3 }
]
```

阿里与火山的 counts 均为**服务端原生计数**，`expected_total` 有效并参与一致性
校验。火山 `group_name` 是云侧原生类型值，与资产行的归一化 `resource_type`
（`service.resource_type` 拼接）可能存在格式差异，概览仅作展示与总数校验，
不参与逐类型对账。

腾讯的 counts 为**平台本地聚合**（与明细同源），`expected_total` 恒为 `null`，
无 `partial` 态：`fetched=0` 判 `failed`，否则 `success`（无独立计数可交叉校验）。

---

## 4. 取消同步任务

- **URL**：`/api/resources/syncs/<sync_id>/cancel`
- **Method**：`POST`
- **角色**：`admin` / `oper`

**协作式取消**：置取消标记，任务在下一个检查点收尾（云端拉取进行中无法立即中断，
取消生效可能有延迟）。任务结束后 `status=failed`、`error="cancelled by user"`。
已结束的任务取消返回 409。

---

## 5. 资产概览

- **URL**：`/api/resources/summary`
- **Method**：`GET`
- **角色**：全角色

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `resource_type` | string | ❌ | **多值**筛选，语义与写法同第 6 节（IN） |
| `region` | string | ❌ | **多值**筛选，同第 6 节 |
| `keyword` | string | ❌ | resource_id / resource_name 模糊匹配 |
| `status` | string | ❌ | `active`（默认）/ `gone` / `all`，**仅影响 by_type / by_region** |

筛选参数与第 6 节列表**同语义**，供前端筛选器改多选后分布图联动——聚合全部在
服务端 SQL 完成，万级资源量不阻塞。

### 聚合口径

| 字段 | 受哪些筛选影响 | 说明 |
|------|----------------|------|
| `active_count` / `gone_count` | resource_type / region / keyword（**不含 status**） | 筛选结果内按 status 的拆分计数（这两个字段本身就是 status 维度，不随 status 参数归零） |
| `by_type` / `by_region` | 全部筛选（**含 status**） | 满足条件行的分布；status 缺省聚合 active 行 |
| `latest_sync` | 不受任何筛选影响 | 账号级最近一次**可用**（success/partial）同步 |

计数来自**平台资产表本地聚合**，与第 3 节的云端概览计数（summary_by_*）
来源不同，正常应基本一致。

```json
{
  "code": "success",
  "message": "成功",
  "data": {
    "account_en_name": "aliyun-demo",
    "provider": "aliyun",
    "active_count": 20,
    "gone_count": 2,
    "by_type": [ { "group_name": "ACS::ECS::Instance", "count": 17 } ],
    "by_region": [ { "group_name": "cn-hangzhou", "count": 12 } ],
    "latest_sync": { "id": 12, "status": "success", "...": "结构同第 1 节 data" }
  },
  "trace_id": "5941dff21377"
}
```

`latest_sync` 为最近一次**可用**（success/partial）同步；从未成功同步过则为 `null`。

---

## 6. 资产明细分页

- **URL**：`/api/resources`
- **Method**：`GET`（query 参数）
- **角色**：全角色

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `resource_type` | string | ❌ | **多值**（IN 语义，如 `ACS::ECS::Instance`）：重复同名参数 `?resource_type=A&resource_type=B` 或逗号分隔 `?resource_type=A,B`，两种写法可混用；单值传法不变。上限 100 个值，空值视为未筛选 |
| `region` | string | ❌ | **多值**，写法同上（如 `cn-hangzhou`） |
| `keyword` | string | ❌ | resource_id / resource_name 模糊匹配 |
| `status` | string | ❌ | `active`（默认）/ `gone` / `all` |
| `page` / `per_page` | int | ❌ | 分页（默认 1 / 20，per_page ≤ 100） |

### 资产行字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 平台内主键 |
| `account_en_name` / `provider` | string | 归属账号与云厂商 |
| `resource_id` | string | 云资源 ID（跨云统一 str） |
| `resource_name` | string \| null | 资源名（腾讯取 ResourceAlias；华为 cdn.domains 有 id/name 适配） |
| `resource_type` | string \| null | 归一化类型：华为 `provider.type`、火山 `service.resource_type`、阿里 `ACS::ECS::Instance`、腾讯 `qcs::cvm::instance` |
| `region` / `zone` | string \| null | 地域 / 可用区（华为全局资源 region 为 `global`） |
| `status_native` | string \| null | 云原生状态（华为 provisioning_state 等；多数云为 null） |
| `created_at_resource` | string \| null | 资源创建时间（各云格式尽力解析，失败为 null，原文在库内 raw） |
| `tags` | array | `[{"key": "...", "value": "..."}]` 跨云归一 |
| `status` | string | `active`=最近一次同步仍存在；`gone`=云上已消失（软删保留） |
| `first_seen_at` / `last_seen_at` | string | 首次 / 最近一次同步见到的时间 |

> 云原生完整字段存于库内 `raw_json`（含 AccountId/Uin/IP 等），**不经此接口回显**。

响应示例（分页外壳内 items 元素）：

```json
{
  "id": 101,
  "account_en_name": "aliyun-demo",
  "provider": "aliyun",
  "resource_id": "i-bp1fakeexample001",
  "resource_name": "web-server-example",
  "resource_type": "ACS::ECS::Instance",
  "region": "cn-hangzhou",
  "zone": "cn-hangzhou-h",
  "status_native": null,
  "created_at_resource": "2026-05-01T02:00:00+00:00",
  "tags": [ { "key": "env", "value": "demo" } ],
  "status": "active",
  "first_seen_at": "2026-12-01T08:00:00+00:00",
  "last_seen_at": "2026-12-06T08:00:00+00:00"
}
```

---

## 7. 前端交互建议（资产清单页）

1. 页面加载：`GET /summary` + `GET /api/resources`（status=active）并行。
2. 「刷新资产」按钮：`POST /sync` → 202 后按 2-5s 间隔轮询 `GET /syncs/<id>` 至终态；
   `running` 时展示 `phase`/`progress`；按钮置灰防重复提交（后端 409 兜底）。
3. `partial`/`failed` 终态：黄色/红色横幅展示 `error`，不要静默当作空清单。
4. 资产列表服务端分页 + 类型/地域**多选**筛选（IN 语义）；把当前筛选条件原样
   传给 `GET /summary` 实现分布图联动（图表数据源 = 带筛选的 summary）。
   ⚠️ **筛选器候选项**请用**不带筛选**的 summary 生成：带筛选的 by_type/by_region
   只含已选中的类型/地域，拿它当选项源会导致选项越选越少。
5. `gone` 资产默认隐藏，提供开关查看（云上已删除的历史资产）。
