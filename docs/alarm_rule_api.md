# 🔔 告警规则 API 文档

> 面向前端的接口文档，对应路由 `app/routes/alarm_rule.py`、服务层 `app/services/alarm_rule_service.py`。
> 本模块同步各云账号的**告警规则清单**与**规则×资源关联展开**，是告警扫描
> （`/api/scans`，规划中）的输入数据。规则数据 per 账号**整替更新**（每次成功
> 同步覆盖旧数据，不留历史版本；历史计数在同步记录里）。
>
> **交付节奏**：四云已齐，支持 **阿里云（aliyun）**（CMS）、**火山引擎
> （volcengine）**（VolcObserve）、**腾讯云（tencentcloud）**（Monitor）与
> **华为云（huaweicloud）**（CES）；阿里/火山账号级一次拉全、关联展开为本地
> 解析无 N+1，腾讯/华为为同步 N+1 展开。未知 provider 发起同步仍返回 400，
> 查询类接口不受影响。

---

## 0. 通用约定

| 项 | 说明 |
|----|------|
| **Base URL** | `http://<host>:5000`（以实际部署为准） |
| **Content-Type** | `application/json` |
| **认证** | 🔑 需 `Authorization: Bearer <token>`；发起/取消同步需 `admin` 或 `oper` 角色 |
| **账号引用** | 云账号英文名 `account`（即 `/api/cloud-accounts` 的 `en_name`） |
| **时间字段** | 带 `+00:00` 偏移的 ISO 8601 或 `null`（UTC） |

统一响应外壳见 [README.md](./README.md#四通用约定)。后台任务模型与
[cloud_resource_api.md](./cloud_resource_api.md) 相同：接口立即返回任务行，
前端轮询详情端点（`phase`: `fetch`=云端拉取 / `persist`=落库；`progress`: 0-100）。

### scope 语义（关联展开行）

关联展开表把每条规则的作用范围归一为统一 `scope` 枚举（扫描判定的核心依据）：

| scope | 含义 | resource_id |
|-------|------|-------------|
| `INSTANCE` | 显式绑定到具体资源 | 有值 |
| `ALL` | 对全部同类资源生效（阿里 Resources/Dimensions 均空；腾讯 IsBindAll / IsDefault；华为 ALL_INSTANCE 合成行） | null |
| `TAG` | 标签绑定（腾讯，疑似覆盖） | null |
| `GROUP` | 实例分组/资源组绑定（腾讯/华为，疑似覆盖） | null |
| `GLOBAL_DIMENSION` | 火山全局规则展开行（扫描判定忽略） | null |
| `PARSE_ERROR` | 云端数据解析失败（不参与覆盖判定，需人工核查规则） | null |

同步任务的 `scope_counts` 字段给出各 scope 行数分布，前端可用于健康提示
（如 PARSE_ERROR > 0 时提醒人工核查）。

`GLOBAL_DIMENSION` 对应火山全局规则：规则无绑定资源，展开行 `resource_id`
为 null。这类规则**不参与覆盖判定**，其覆盖的资源类型应在扫描 profile 的
`types_covered_by_global_rules` 中显式配置，否则相应资源仍可能报 UNCOVERED。
`scope_counts` 中出现该 scope 时，同步任务 `warning` 会提示配置
`types_covered_by_global_rules`。

### 模块错误码

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 400 | `Validation_Error` | 未知 provider（四云已齐，仍是 400）；华为账号未完成资产同步（无地域清单）；请求体缺必填 |
| 401 | `Missing_Token` / `Invalid_Token` | 未携带 / 无效 Token |
| 403 | `Insufficient_Permissions` | 角色不足（发起/取消需 admin/oper） |
| 404 | `Resource_Not_Found` | 账号 / 同步任务不存在 |
| 409 | `Conflict` | 该账号已有 pending/running 同步；取消已结束的任务 |

### 阿里云前置条件

子用户建议授权 `AliyunCloudMonitorReadOnlyAccess`。⚠️ CMS 对权限类错误
**静默返回空结果**（云 API 行为），后端无法区分"账号真没规则"与"权限不足"：
0 规则时任务仍为 `success` 但带 `warning` 提示，前端应展示并引导排查授权。

### 火山引擎前置条件

建议授予 VolcObserve（可观测平台）规则只读权限。⚠️ 火山 OBServer 客户端对
异常（含 400 参数级错误）**吞掉后返回空/部分结果**，后端同样无法区分"账号真没
规则"与"权限/参数失败"：0 规则时任务仍为 `success` 但带 `warning` 提示。
资源中心未开通不影响告警规则同步。

### 腾讯云前置条件

建议授予云监控（Monitor）告警策略只读权限。⚠️ 关联展开为**同步 N+1**：逐条
策略调用 `DescribeBindingPolicyObjectList`（策略数 × 对象分页），策略量大时同步
耗时明显上升；平台强制展开间隔 **≥0.2 秒**做限流保护（`sleep_seconds` 传更小值
也按 0.2 执行）。参数级错误（MissingParameter / InvalidParameter）会直接失败，
其余错误返回已收集部分，0 规则沿用既有 `warning` 兜底。

绑定形态与 scope 映射（CID v2.1.1）：

| 形态 | scope | 说明 |
|------|-------|------|
| 直接绑定实例 | `INSTANCE` | 每个绑定对象一行，`object_region` 为对象地域 |
| 绑定全部（IsBindAll） | `ALL` | 无法枚举实例，按 Namespace + 策略地域数组（`regions`）判定 |
| 默认策略（IsDefault） | `ALL` | 自动应用于该 Namespace 全部实例，语义等同绑定全部 |
| 标签绑定（TagInstances） | `TAG` | 每个标签一行，附 `tag_key` / `tag_value`，扫描判 SUSPECTED_COVERED |
| 实例分组（InstanceGroupId） | `GROUP` | 附 `instance_group_id`，扫描判 SUSPECTED_COVERED |
| Dimensions 解析失败 | `PARSE_ERROR` | 不参与覆盖判定，进入同步 warning |

> 默认策略（IsDefault）与绑定全部（IsBindAll）统一展开为 `ALL`（CID v2.1.1 已
> 修复默认策略调绑定对象接口报 MissingParameter 的问题）。`ALL` 判定同时受策略
> 覆盖地域数组约束：资源地域不在数组内则不视为已覆盖。

### 华为云前置条件与 scope 合成

- **规则按地域管理，地域清单来自已同步资产**：华为 CES 告警规则逐地域管理，
  平台把该账号 **active 资产的地域清单（剔除 `global`）** 作为抓取地域列表，
  因此**规则同步前必须先完成资产同步**（`POST /api/resources/sync`）。资产未
  同步或地域清单为空时，发起规则同步返回 400（中文提示"请先完成资产同步"），
  不会创建任务行。任务执行时会再取一次地域清单，避免发起与执行之间资产变化。
- 每条规则落库的 `regions` 为 `[规则所在地域]`（逐地域调用时注入）。
- 关联展开为**同步 N+1**（逐规则调 `ListAlarmRuleResources`），平台强制展开
  间隔 **≥0.2 秒**做限流保护（`sleep_seconds` 传更小值也按 0.2 执行）。
- **ALL_INSTANCE / RESOURCE_GROUP 合成行（防海量误报）**：CID 展开表只保留有
  绑定资源的规则，无关联资源的规则整行消失，且华为展开表没有 scope 列。
  平台回读规则清单合成 scope 行：
  - `type=ALL_INSTANCE` → 合成 `scope=ALL` 行（`resource_id=null`），扫描按
    Namespace 经映射表判定（如 `SYS.ECS` ↔ `ecs.%`），否则该类全部资源会被
    误报为未配置告警；
  - `type=RESOURCE_GROUP` 且该规则在展开表中没有任何行 → 合成 `scope=GROUP`
    行（扫描判 SUSPECTED_COVERED）。GROUP 判定只依赖 Namespace 类型映射，
    `instance_group_id` 仅展示用，华为规则记录无资源组 id 时为 null。
  - 其余规则类型不合成；有展开行的 RESOURCE_GROUP 规则不做 GROUP 合成。
- ⚠️ **残留验证项**：华为测试账号当前无存量告警规则，CID 侧"规则×资源展开"
  仅有构造数据验证（RMS 概览与明细、CES 规则清单为真实实测）。有存量规则的
  账号首次同步后需核对展开行与合成行是否与云控制台一致。
- 参数级错误（400）会直接失败；其余错误返回已收集部分，0 规则沿用既有
  `warning` 兜底。

---

## 1. 发起规则同步

- **URL**：`/api/alarm-rules/sync`
- **Method**：`POST`
- **角色**：`admin` / `oper`
- **成功状态码**：`202 Accepted`

### 请求参数（JSON body）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `page_size` | int | ❌ | 规则分页大小（1-500，缺省用服务端配置） |
| `sleep_seconds` | float | ❌ | 分页/展开限流休眠秒数（0-30，缺省 0） |

### 响应示例（data，任务行）

```json
{
  "id": 5,
  "account_en_name": "aliyun-demo",
  "provider": "aliyun",
  "status": "pending",
  "phase": null,
  "progress": 0,
  "rule_count": 0,
  "assoc_count": 0,
  "scope_counts": null,
  "error": null,
  "warning": null,
  "cancel_requested": false,
  "created_by": 1,
  "created_at": "2026-12-06T10:00:00+00:00",
  "started_at": null,
  "finished_at": null
}
```

---

## 2. 同步历史列表

- **URL**：`/api/alarm-rules/syncs`
- **Method**：`GET`
- **角色**：全角色

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ❌ | 按账号过滤 |
| `status` | string | ❌ | 按任务状态过滤：`pending` / `running` / `success` / `failed`；**空串等价于不传**（不过滤），非法值返回 400 `Validation_Error` |
| `page` / `per_page` | int | ❌ | 分页（默认 1 / 20，per_page ≤ 100） |

多个过滤参数为 AND 交集。响应为统一分页外壳，`data.items` 元素结构同第 1 节。

---

## 3. 同步任务详情（轮询端点）

- **URL**：`/api/alarm-rules/syncs/<sync_id>`
- **Method**：`GET`
- **角色**：全角色

终态 `success` / `failed`。完成后的关键字段：

```json
{
  "status": "success",
  "rule_count": 12,
  "assoc_count": 48,
  "scope_counts": { "INSTANCE": 45, "ALL": 2, "PARSE_ERROR": 1 },
  "warning": "1 association row(s) failed to parse (scope=PARSE_ERROR); ...",
  "error": null
}
```

> `warning` 在 `status=success` 时也可能有值（0 规则权限提示、PARSE_ERROR 行
> 提示），前端应以非阻断性警示条展示。

---

## 4. 取消同步任务

- **URL**：`/api/alarm-rules/syncs/<sync_id>/cancel`
- **Method**：`POST`
- **角色**：`admin` / `oper`

协作式取消（同资产模块）：任务在下一个检查点收尾，结束后 `status=failed`、
`error="cancelled by user"`。已结束的任务返回 409。

---

## 5. 规则列表

- **URL**：`/api/alarm-rules`
- **Method**：`GET`（query 参数）
- **角色**：全角色

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `namespace` | string | ❌ | 精确匹配（阿里如 `acs_ecs_dashboard`） |
| `keyword` | string | ❌ | alarm_id / alarm_name 模糊匹配 |
| `enabled` | bool | ❌ | `true` / `false`，按启停过滤 |
| `page` / `per_page` | int | ❌ | 分页 |

### 规则行字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 平台内主键 |
| `account_en_name` / `provider` | string | 归属 |
| `sync_id` | int | 写入本行的同步运行 |
| `alarm_id` | string | 云原生规则 ID（跨云统一 str） |
| `alarm_name` | string \| null | 规则名 |
| `namespace` | string \| null | 产品命名空间（扫描 ALL 覆盖判定键） |
| `product_category` | string \| null | 阿里特有（如 `ecs`），其余云 null |
| `enabled` | bool \| null | 启停状态归一（null=云侧无此概念或无法识别） |
| `rule_type_raw` | string \| null | 云原生类型（华为 `ALL_INSTANCE` 等，Phase 5 起有值） |
| `regions` | array | 规则覆盖地域（华为/腾讯有值；阿里/火山为空数组） |

> 云原生完整字段存于库内 `raw_json`，不经此接口回显。

响应示例（分页外壳内 items 元素）：

```json
{
  "id": 31,
  "account_en_name": "aliyun-demo",
  "provider": "aliyun",
  "sync_id": 5,
  "alarm_id": "alertRuleFake0001",
  "alarm_name": "cpu-utilization-alert",
  "namespace": "acs_ecs_dashboard",
  "product_category": "ecs",
  "enabled": true,
  "rule_type_raw": "METRIC",
  "regions": []
}
```

---

## 6. 前端交互建议

1. 规则页加载：`GET /api/alarm-rules`（分页 + namespace/keyword/enabled 筛选，
   筛选项可从最近同步的 scope_counts 与规则聚合生成）。
2. 「同步规则」按钮：`POST /sync` → 202 后轮询 `GET /syncs/<id>` 至终态；
   按钮置灰防重复（后端 409 兜底）。
3. `warning` 非空时展示警示条（尤其 0 规则场景，引导检查 CloudMonitor 只读授权）。
4. 关联展开数据（scope 明细）本期未开放查询接口——扫描结果
   （`/api/scans`，下一期）会以 finding 形式呈现覆盖关系。
