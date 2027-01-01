# 🎯 告警扫描 API 文档

> 面向前端的接口文档，对应路由 `app/routes/alarm_scan.py`、服务层 `app/services/alarm_scan_service.py`。
> 本模块回答"**哪些云资源没有配置告警规则**"：以资产清单（[cloud_resource_api.md](./cloud_resource_api.md)）
> 与告警规则（[alarm_rule_api.md](./alarm_rule_api.md)）的最近成功同步为输入，
> 按 profile 过滤后在库内做覆盖判定，产出 `UNCOVERED`（未配规则）与
> `SUSPECTED_COVERED`（仅被标签/分组规则覆盖，疑似已覆盖）两类 finding。
>
> 五组端点：`/api/scans`（扫描任务与结果）、`/api/scan-profiles`（过滤配置）、
> `/api/alarm-ns-type-map`（Namespace↔资源类型映射元数据）、
> `/api/scan-schedules`（每账号一条的定时扫描计划）、
> `/api/scan-shields`（真豁免监控的资源屏蔽，见 §9）。

---

## 0. 通用约定

| 项 | 说明 |
|----|------|
| **认证** | 🔑 全部接口需 Token；发起/取消扫描、定时计划与屏蔽写操作需 `admin`/`oper`；profile 与映射表写操作仅 `admin` |
| **账号引用** | 云账号英文名 `account` |
| **时间字段** | 带 `+00:00` 偏移的 ISO 8601 或 `null`（UTC） |
| **任务模型** | 扫描为后台任务（通常秒级完成，万级资产也不阻塞请求），202 + 轮询，同资产模块 |

### 扫描前置条件

发起扫描前账号必须有：
1. **最近一次可用资产同步**（success/partial）——否则 400，提示先 `POST /api/resources/sync`
2. **最近一次成功规则同步**（success）——否则 400，提示先 `POST /api/alarm-rules/sync`

扫描绑定这两个 sync_id（响应中回显），结果 finding 行**复制**资源字段——即使
资产后续刷新，历史扫描结果依然可复现（但不支持对旧基线重算）。

### 判定语义（scope）

资源被判定为"已覆盖"的层级（依次）：

| 判定 | 依据 | 结果 |
|------|------|------|
| profile 过滤 | 类型黑/白名单、地域、状态、名称前缀、标签子串、ID 排除、全局规则覆盖类型 | 不参与扫描 |
| 白名单 | `resource_ids_treated_as_monitored`（支持 `*`/`?` 通配） | 视为已监控，不进 finding |
| INSTANCE 覆盖 | 关联展开表中 scope=INSTANCE 且 resource_id 精确匹配 | 已覆盖，不进 finding |
| ALL 覆盖 | scope=ALL 规则的 Namespace 经映射表命中资源类型（带地域数组时还需资源地域在数组内） | 已覆盖，不进 finding |
| TAG/GROUP | 同上匹配逻辑命中 | **SUSPECTED_COVERED**（单独分组，附命中规则） |
| GLOBAL_DIMENSION | 不参与判定（火山全局规则，展开行无绑定资源） | 忽略该行，由其余规则决定 |
| 都不命中 | — | **UNCOVERED** |

- `PARSE_ERROR` 关联行不参与覆盖判定（安全侧），数量在 `stats.parse_error_rows` 与任务 `warning` 提示。
- `GLOBAL_DIMENSION`（火山全局规则）行不参与覆盖判定；其覆盖的资源类型应在 profile 的 `types_covered_by_global_rules` 中配置，否则相应资源可能报 UNCOVERED。
- 华为 `ALL_INSTANCE` 规则由同步适配层合成的 `scope=ALL` 行同样走上面的 Namespace 映射判定（种子已含 `SYS.ECS` ↔ `ecs.%` 等五条映射）；`RESOURCE_GROUP` 合成的 `scope=GROUP` 行判 SUSPECTED_COVERED。
- Namespace↔类型映射缺失时保守判 UNCOVERED（宁多报不漏报）；运维经映射表接口补充后重扫即可。
- `require_rule_enabled=true` 时只认**启用状态**规则的覆盖（默认 false，与老脚本行为一致）。

---

## 1. 发起扫描

- **URL**：`/api/scans`
- **Method**：`POST`
- **角色**：`admin` / `oper`
- **成功状态码**：`202 Accepted`

### 请求参数（JSON body）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account` | string | ✅ | 云账号 en_name |
| `profile_id` | int | ❌ | 显式指定过滤配置；缺省自动解析：账号级 active（按 id 最早）→ 云级默认 → 空配置（无过滤） |
| `scope` | object | ❌ | 扫描范围，缺省 `{mode: "all"}`，见下 |

**scope 三种模式**：

| 模式 | 语义 | 允许携带的字段 | 禁止携带的字段 |
|------|------|----------------|----------------|
| `all` | 全量（profile 过滤后） | 无 | `resource_types` / `regions` / `keyword` / `resource_ids` / `excluded_resource_ids` |
| `filtered` | 条件筛选（万级「全选筛选结果」用这个，存条件不存 id） | `resource_types` / `regions` / `keyword` / `excluded_resource_ids` | `resource_ids` |
| `selected` | 手动勾选（≤1000） | `resource_ids`（必填且非空） / `excluded_resource_ids` | `resource_types` / `regions` / `keyword` |

- 「携带」指字段值非 `null` 且非空（空数组、空串视为未提供）；空值不触发组合校验。
- 违反上表返回 400 `Validation_Error`，`data.errors` 指明违规字段。
- `excluded_resource_ids` 适用于 `filtered` 与 `selected`，作为例外项从候选集中扣减；
  `all` 模式携带返回 400。

```jsonc
{ "mode": "all" }                                    // 全量（profile 过滤后）
{ "mode": "filtered",                                // 条件筛选（万级"全选筛选结果"用这个，存条件不存 id）
  "resource_types": ["ACS::ECS::Instance"],          // 可选
  "regions": ["cn-hangzhou"],                        // 可选
  "keyword": "web",                                  // 可选，id/名称模糊
  "excluded_resource_ids": ["i-bp1fake002"] }        // 可选例外项（跨页全选=filtered+例外）
{ "mode": "selected",                                // 手动勾选（≤1000）
  "resource_ids": ["i-bp1fake001", "i-bp1fake002"],
  "excluded_resource_ids": ["i-bp1fake002"] }        // 可选例外项，从勾选集扣减
```

### 响应 data（任务行）

```json
{
  "id": 3,
  "account_en_name": "aliyun-demo",
  "provider": "aliyun",
  "resource_sync_id": 12,
  "alarm_sync_id": 5,
  "profile_id": 1,
  "scope": { "mode": "all" },
  "status": "pending",
  "phase": null,
  "progress": 0,
  "error": null,
  "warning": null,
  "cancel_requested": false,
  "stats": null,
  "created_by": 1,
  "created_at": "2026-12-06T12:00:00+00:00",
  "started_at": null,
  "finished_at": null
}
```

---

## 2. 扫描任务详情 / 历史 / 取消

- `GET /api/scans?account=&status=&page=&per_page=` —— 历史列表（分页外壳）
- `GET /api/scans/<scan_id>` —— 详情（轮询端点；`phase`: compute/persist）
- `POST /api/scans/<scan_id>/cancel` —— 协作式取消（admin/oper）

`GET /api/scans` 可选参数 `status`：按任务状态过滤，合法值
`pending` / `running` / `success` / `failed`；**空串等价于不传**（不过滤），
非法非空值返回 400 `Validation_Error`。与 `account`、分页参数为 AND 交集。

**任务 `status` 枚举**（扫描任务仅有以下四种取值）：

| status | 含义 |
|--------|------|
| `pending` | 已创建，等待后台线程执行 |
| `running` | 执行中（`phase`: compute/persist） |
| `success` | 正常结束 |
| `failed` | 失败结束 |

- 用户取消与任务线程崩溃都归入 `failed`：分别以
  `error='cancelled by user'`、`error='task thread crashed unexpectedly; see server log'` 区分。
- **不存在 `partial` 状态**：`partial` 只出现在 `/api/resources` 资产同步任务上；
  扫描前置条件接受 `success` 或 `partial` 的资产快照（规则同步仍要求 `success`）。
- 导出口径：仅 `status=success` 的扫描可导出，其余（pending/running/failed）返回 409。

完成后 `stats` 结构（**一律 distinct 资源计数**，口径守恒：
`total_filtered = covered_instance + covered_all + whitelisted + uncovered + suspected_covered`）：

```json
{
  "total_filtered": 17,
  "covered_instance": 5,
  "covered_all": 2,
  "whitelisted": 0,
  "uncovered": 9,
  "suspected_covered": 1,
  "parse_error_rows": 0,
  "uncovered_by_type": { "ACS::ECS::Instance": 4, "ACS::ECS::Disk": 5 },
  "suspected_by_type": { "ACS::ECS::Instance": 1 }
}
```

`warning` 非空时（如 PARSE_ERROR 行提示）前端应以警示条展示。

**additive**：详情响应另含 `disposition_summary`（finding 派生态三桶，
随当前屏蔽状态与时间实时计算，不写入 `stats_json`）：

```json
{ "disposition_summary": { "new": 7, "shielded": 2, "expired": 1 } }
```

三桶口径与 §3 的 `disposition` 一致：`new` 未被屏蔽或屏蔽已解除；
`shielded` 屏蔽生效中；`expired` 屏蔽已到期（复核提示）。

---

## 3. 扫描结果明细

- **URL**：`/api/scans/<scan_id>/findings`
- **Method**：`GET`
- **角色**：全角色

| 参数 | 类型 | 说明 |
|------|------|------|
| `finding_type` | string | `UNCOVERED` / `SUSPECTED_COVERED`，缺省全部 |
| `resource_type` / `region` | string | 精确过滤（分组视图数据源即 stats.*_by_type） |
| `keyword` | string | resource_id / resource_name 模糊 |
| `disposition` | string | **additive**：逗号分隔多值 `new` / `shielded` / `expired`，缺省 `new,expired`（默认隐藏已屏蔽；需要看屏蔽明细时显式传 `shielded` 或三值全传） |
| `page` / `per_page` | int | 分页 |

finding 行字段：

```json
{
  "id": 101,
  "scan_id": 3,
  "resource_id": "i-bp1fake001",
  "resource_name": "web-server-example",
  "resource_type": "ACS::ECS::Instance",
  "region": "cn-hangzhou",
  "finding_type": "SUSPECTED_COVERED",
  "suspect_reason": [
    { "alarm_id": "alertRuleFake0001", "scope": "TAG",
      "tag_key": "env", "tag_value": "prod", "instance_group_id": null }
  ],
  "disposition": "new"
}
```

`suspect_reason` 仅 SUSPECTED_COVERED 有值（命中的 TAG/GROUP 规则列表）。

**additive**：`disposition` 是读取时派生态，不落 finding 行：

| 值 | 含义 |
|----|------|
| `new` | 无屏蔽记录，或屏蔽已解除（revoked / released） |
| `shielded` | 屏蔽生效中（active 且未到期，或永久） |
| `expired` | 屏蔽已到期（active 且 `expires_at <= now`），重新浮出作为复核提示 |

---

## 3.5 导出扫描结果 Excel

- **URL**：`/api/scans/<scan_id>/export`
- **Method**：`GET`
- **角色**：全角色
- **响应**：文件下载流（`Content-Disposition: attachment`，**不走 JSON 响应外壳**）

| 参数 | 类型 | 说明 |
|------|------|------|
| `finding_type` | string | 可选，`UNCOVERED` / `SUSPECTED_COVERED`，缺省导出全部 |
| `disposition` | string | **additive**：逗号分隔多值 `new` / `shielded` / `expired`，缺省 `new,expired`（与 findings 列表一致，默认不导出已屏蔽资源） |

- 文件名：`{账号}_{日期}_未配告警资源.xlsx`（沿老脚本约定，日期为扫描创建日）。
- 工作表 1「未配告警资源」：判定 / 资源ID / 资源名称 / 资源类型 / 地域 / 疑似覆盖原因
  （TAG/GROUP 命中详情，如 `TAG:alertRuleFake0001(tag env=prod)`）。
- 工作表 2「扫描统计」：stats 全量指标 + 按类型分组计数 + 数据基线
  （scan_id / 两个 sync_id / profile_id），导出文件脱离平台可自解释。
- 未成功结束的扫描（pending/running/failed）导出返回 409；扫描不存在 404。
- 服务端内存直出（BytesIO），**不落盘临时文件**；导出动作记审计日志。

---

## 4. 扫描 profile（过滤配置）

老脚本硬编码业务过滤规则的平台化：per 云 + 账号的 JSON 配置。

- `GET /api/scan-profiles?provider=&account=&page=&per_page=` —— 列表（全角色）
- `GET /api/scan-profiles/resolve?account=<en_name>` —— 账号当前生效 profile 及来源（全角色）
- `POST /api/scan-profiles` —— 创建（admin，201）
- `PUT /api/scan-profiles/<id>` —— 更新 name/config/is_active（admin；config 整体替换）
- `DELETE /api/scan-profiles/<id>` —— 删除（admin）

### 响应字段（`data.items[]` 每行）

外层为统一分页外壳（`data.items[]` + `data.pagination`），每行结构：

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | profile ID |
| `name` | string | 配置名（同 provider + 账号下唯一） |
| `provider` | string | 云厂商：`aliyun` / `huaweicloud` / `tencentcloud` / `volcengine` |
| `account_en_name` | string \| null | 关联账号；`null` = 云级默认 profile |
| `config` | object | 过滤配置，子字段见下方「config 结构」（即 `ScanProfileConfig`） |
| `is_active` | bool | 是否启用（自动解析只取 active 且未被禁用） |
| `created_by` | int \| null | 创建人用户 ID |
| `created_at` | string \| null | UTC ISO 8601（带 `+00:00` 偏移） |
| `updated_at` | string \| null | UTC ISO 8601（带 `+00:00` 偏移） |

`config` 子字段（`ScanProfileConfig`）：`resource_type_mode`（`exclude` / `include`）、
`resource_types`、`regions_excluded`、`tag_substrings_excluded`、`status_excluded`、
`resource_ids_excluded`、`resource_ids_treated_as_monitored`（支持 `fnmatch` 通配，
如 `ark-auto-*`）、`name_prefixes_excluded`、`types_covered_by_global_rules`、
`require_rule_enabled`（bool）、`show_limit_per_type`（int，1-500）；各字段类型与
默认值见下方 config 结构表。

### 生效解析（`GET /api/scan-profiles/resolve`）

只读端点，显式返回「账号 X 当前实际生效哪个 profile、来自哪一层」，供前端展示。
权限 `@require_auth`（全角色）。

- 入参：`account` 必填（query string，账号 `en_name`）。缺参或空串返回 400；
  账号不存在返回 404（`Resource_Not_Found`）。
- 解析链与扫描同源：手动扫描 / 定时计划在 `profile_id` 为空时走
  `AlarmScanService.resolve_profile` 的自动解析（账号级 active 按 id 最早 →
  云级默认 active 按 id 最早 → 空配置），本端点直接复用该路径，不另立规则。
- 响应 `data`：

| 字段 | 类型 | 说明 |
|------|------|------|
| `account_en_name` | string | 查询的账号 |
| `provider` | string | 账号所属云厂商 |
| `resolved` | object \| null | 生效 profile（结构同上方列表行）；`null` = 解析到空配置 |
| `source` | string | 来源：`account`（账号级）/ `provider_default`（云级默认）/ `none`（无配置） |

`source` 语义：`resolved.account_en_name` 非空 → `account`；为 `null` →
`provider_default`；`resolved` 为 `null` → `none`。

```json
{
  "account_en_name": "aliyun-demo",
  "provider": "aliyun",
  "resolved": { "id": 12, "name": "prod-aliyun-default", "account_en_name": null, "...": "..." },
  "source": "provider_default"
}
```

### 创建请求

```json
{
  "name": "prod-aliyun-default",
  "provider": "aliyun",
  "account_en_name": "aliyun-demo",     // 省略 = 云级默认 profile
  "is_active": true,
  "config": { }
}
```

`provider` 限 `aliyun / huaweicloud / tencentcloud / volcengine`；指定
`account_en_name` 时校验账号存在且 provider 一致。同 (provider, account, name)
重名返回 409。

### config 结构（全部可选，默认即"无过滤全量扫"）

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `resource_type_mode` | string | `exclude` | `exclude`=黑名单（新类型自动纳入扫描）/ `include`=白名单 |
| `resource_types` | string[] | [] | 类型黑/白名单（如 `ACS::ECS::Instance`、华为 `vpc.vpcs`） |
| `regions_excluded` | string[] | [] | 排除地域（如华为 `cn-south-4` 不支持云监控） |
| `tag_substrings_excluded` | string[] | [] | 标签子串排除（如容器动态资源 `CCE-Dynamic-Provisioning-Node`） |
| `status_excluded` | string[] | [] | 云原生状态排除（如华为 `Processing`） |
| `resource_ids_excluded` | string[] | [] | ID 黑名单（人工确认无需告警） |
| `resource_ids_treated_as_monitored` | string[] | [] | "视为已监控"白名单，支持 `*`/`?` 通配（如 `ark-auto-*`） |
| `name_prefixes_excluded` | string[] | [] | 名称前缀排除（如弹性伸缩频繁的 `worker-` 前缀） |
| `types_covered_by_global_rules` | string[] | [] | 全局规则覆盖的类型（火山老脚本"临时黑名单"语义），恒排除 |
| `require_rule_enabled` | bool | false | true=只认启用规则的覆盖；false=禁用规则也算（老脚本行为） |
| `show_limit_per_type` | int | 20 | 每类型展示截断（预留推送/汇总用） |

> 标签子串与名称前缀匹配为大小写不敏感的 LIKE 语义（SQLite/MySQL 行为一致）。

---

## 5. Namespace↔资源类型映射元数据

ALL/TAG/GROUP 覆盖判定的依据（如阿里 `acs_ecs_dashboard` ↔ `ACS::ECS::%`、
腾讯 `QCE.CVM` ↔ `qcs::cvm::%`、华为 `SYS.ECS` ↔ `ecs.%`）。启动时自动灌入
内置种子（幂等，不覆盖修改）；新资源类型上线时 admin 可自助补充。

- `GET /api/alarm-ns-type-map?provider=` —— 列表（全角色，不分页；响应走统一外壳，
  数据在 `data.items` 数组中，无 `pagination` 节点）
- `POST /api/alarm-ns-type-map` —— 新增（admin，201；同三元组重复 409）
- `PUT /api/alarm-ns-type-map/<id>` —— 修改（admin）
- `DELETE /api/alarm-ns-type-map/<id>` —— 删除（admin）

```json
{
  "provider": "aliyun",
  "namespace": "acs_ecs_dashboard",
  "resource_type_pattern": "ACS::ECS::%",
  "note": "ECS 命名空间（含实例/磁盘等 ECS:: 前缀类型）"
}
```

`resource_type_pattern` 用 SQL LIKE 通配（`%` 任意串、`_` 单字符）。
**映射宁缺勿错**：缺失只导致多报 UNCOVERED（可补），错误映射会漏报。

### 更新（PUT）

可更新字段仅 `namespace` / `resource_type_pattern` / `note`（均为可选）。
**`provider` 创建后不可修改**：请求体中即使携带 `provider` 也会被忽略
（请求体按 Pydantic 默认的多余字段忽略语义处理，不报错）。

---

## 6. 错误码

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 400 | `Validation_Error` | 缺可用资产/规则同步；profile 与账号不匹配；selected 模式缺 resource_ids；定时计划引用的 `profile_id` 不存在；屏蔽的 `expires_at` 非未来时间、空更新、资源不存在/已释放、修改已解除的屏蔽 |
| 401 / 403 | `Missing_Token` / `Invalid_Token` / `Insufficient_Permissions` | 未登录 / Token 无效 / 角色不足 |
| 404 | `Resource_Not_Found` | 账号 / profile / 扫描 / 映射 / 定时计划 / 屏蔽记录不存在 |
| 409 | `Conflict` | 同账号已有扫描在跑；profile/映射重名；同账号重复创建定时计划；取消已结束任务 |

---

## 7. 前端交互建议

1. 扫描页流程：选账号 → 校验前置（summary 有可用同步）→ 选范围（全部/筛选/勾选）
   与 profile → `POST /scans` → 轮询至终态 → 渲染 stats 概览卡片 +
   `uncovered_by_type` 分组列表（每组默认展示前 N 条，全量走 findings 分页）。
2. SUSPECTED_COVERED 单独 Tab/分组展示，附 suspect_reason（TAG/GROUP 命中详情），
   提示"疑似已覆盖，需人工确认"。
3. `warning` 非空展示警示条；profile 管理页提供 config 表单化编辑
   （各数组字段标签选择器化，通配白名单支持批量粘贴）。
4. 导出按钮指向 `GET /api/scans/<id>/export`（带当前 finding_type 筛选参数），
   浏览器原生下载；扫描未成功时按钮置灰（后端 409 兜底）。

---

## 8. 定时扫描计划（scan_schedules）

每个云账号最多一条计划。计划不是扫描任务：到点后由调度器以计划创建人的身份
发起一次普通扫描任务（复用 `POST /api/scans` 的同一套前置校验与后台任务管线）。

- `GET /api/scan-schedules` —— 列表（全角色；可选 `account` 过滤与 `page`/`per_page` 分页，统一 `items`+`pagination` 外壳）
- `GET /api/scan-schedules/<id>` —— 单条（全角色）
- `POST /api/scan-schedules` —— 创建（`admin`/`oper`，201；同账号重复 409）
- `PUT /api/scan-schedules/<id>` —— 更新（`admin`/`oper`）
- `DELETE /api/scan-schedules/<id>` —— 删除（`admin`/`oper`）

### 创建请求

```jsonc
{
  "account": "aliyun-demo",          // 云账号 en_name（必须存在）
  "interval_minutes": 60,            // 5 - 10080（7 天）
  "profile_id": null,                // null = 触发时自动解析
  "scope": null,                     // null = 默认 {mode: "all"}
  "enabled": true
}
```

`PUT` 可更新 `enabled` / `interval_minutes` / `profile_id` / `scope`，至少提供
一个有效字段；`profile_id` 与 `scope` 显式传 `null` 表示恢复「自动解析 / 默认范围」
（可单独提交）；`enabled` / `interval_minutes` 的显式 `null` 视为未提供。
创建或更新时 `profile_id` 非空须指向存在的 profile，否则 400 `Validation_Error`。

### 响应字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 计划 ID |
| `account_en_name` | string | 云账号 en_name（唯一） |
| `enabled` | bool | 是否启用（禁用后 tick 不再触发） |
| `interval_minutes` | int | 扫描间隔（分钟，5-10080） |
| `profile_id` | int \| null | null = 触发时自动解析（账号级 active → 云级默认 → 空配置） |
| `scope` | object \| null | null = 默认 `ScanScope`（`{mode: "all"}`）；结构同发起扫描，模式×字段校验一致 |
| `last_run_at` | string \| null | 最近一次**到期尝试**时间（含冲突跳过/失败），UTC ISO 8601 |
| `last_status` | string \| null | `triggered` / `skipped_in_flight` / `error` |
| `last_error` | string \| null | 错误摘要（≤500 字符）；成功触发或冲突跳过时清空 |
| `created_at` / `updated_at` | string | UTC ISO 8601 |

### 到期语义

- 调度器 tick job **每 60 秒**执行一次（注册见 `app/utils/scheduler.py`，
  业务入口为 `AlarmScanService.run_due_schedules()`）。
- 到期条件：`last_run_at` 为空，或 `last_run_at + interval_minutes*60 秒 <= now`。
- `last_run_at` 记录最近一次到期**尝试**的时间，无论结果为触发、冲突跳过还是
  失败都会更新，避免同一计划在 tick 间反复重试。
- `last_status` 三种取值：
  - `triggered`：已成功创建扫描任务（实际执行走后台任务）；
  - `skipped_in_flight`：该账号已有 pending/running 扫描，本轮正常跳过；
  - `error`：前置校验失败（如缺可用资产/规则同步）或触发过程异常，详情见 `last_error`。
- 定时触发与手动扫描**天然互斥**：运行中触发返回 `skipped_in_flight`，不报错、
  不重复建任务。
- 单条计划失败不影响其余计划；`run_due_schedules()` 整体不向外抛异常。

---

## 9. 扫描屏蔽（处置闭环）

扫描常态每天 1-2 次，"每天提醒未监控资源"是产品目标；屏蔽只服务**真豁免监控**
的资源（如按策略无需告警的机器），不是"稍后再说"的消音器。屏蔽键为
`(account_en_name, resource_id)`：账号英文名全局唯一、一账号一厂商，天然支持
多云/多账号；`resource_name` 只是入库快照，仅展示用，不参与匹配。

- `GET /api/scan-shields` —— 列表（全角色；`account_en_name` / `status` / `resource_id` 筛选 + 分页，统一 `items`+`pagination` 外壳）。`resource_id` 为精确匹配（≤255 字符），供按键定位单行（如行内续期/解除前回查屏蔽行），与其余筛选 AND 叠加；无匹配返回空列表而非 404
- `POST /api/scan-shields` —— 创建/复活（`admin`/`oper`，201）
- `PUT /api/scan-shields/<id>` —— 更新（`admin`/`oper`）
- `DELETE /api/scan-shields/<id>` —— 手动解除（`admin`/`oper`，软删保留行）

### 请求（POST）

```json
{
  "account_en_name": "aliyun-demo",
  "resource_id": "i-bp1fake0001",
  "resource_name": "web-server-example",
  "reason": "该机器由专用巡检告警覆盖，无需云监控规则",
  "expires_at": "2099-12-31T00:00:00+00:00"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `account_en_name` | string | ✅ | 云账号 en_name，必须存在 |
| `resource_id` | string | ✅ | 资源 ID，必须是该账号当前（active）资产，否则 400「资源不存在或已释放」 |
| `resource_name` | string | ❌ | 展示快照；缺省取当前资产名称 |
| `reason` | string | ✅ | 豁免理由，非空 |
| `expires_at` | string \| null | ❌ | `null` = 永久屏蔽；非空必须晚于当前时间（UTC ISO 8601） |

**POST = upsert**：同 `(account_en_name, resource_id)` 已有行时，无论原 status 是
`active` / `released` / `revoked`，都复用该行并复活：覆盖 `reason`、`expires_at`、
`resource_name`，`status` 置 `active`，`created_by` 更新为当前操作人，返回 201
与原 `id`。

### 更新（PUT）

只更新显式提供的字段；至少提供一个有效字段，否则 400「至少提供一个要修改的字段」。

```jsonc
{ "reason": "更新后的豁免理由" }                       // 部分更新
{ "expires_at": "2100-01-01T00:00:00+00:00" }         // 续期
{ "expires_at": null }                                 // 显式 null = 转为永久屏蔽
{ "resource_name": null }                              // 显式 null = 清空名称快照
```

`reason` 为 NOT NULL 列，显式 `null` 视为未提供。仅 `active` 行可修改；
`released` / `revoked` 行返回 400，提示重新创建屏蔽（POST 复活）。

### 删除（DELETE）

软删：`status` 置 `revoked`，行保留在表中用于审计与 UPSERT 复活；重复 DELETE
幂等成功（返回 200）。删除后的资源重新归入 findings 的 `new` 态。

### 响应字段

```json
{
  "id": 12,
  "account_en_name": "aliyun-demo",
  "resource_id": "i-bp1fake0001",
  "resource_name": "web-server-example",
  "reason": "该机器由专用巡检告警覆盖，无需云监控规则",
  "expires_at": "2099-12-31T00:00:00+00:00",
  "status": "active",
  "effective_status": "active",
  "created_by": 1,
  "created_at": "2026-12-12T08:00:00+00:00",
  "updated_at": "2026-12-12T08:00:00+00:00"
}
```

| 字段 | 说明 |
|------|------|
| `status` | 库内状态：`active` / `released` / `revoked` |
| `effective_status` | 读取时派生态：`active` / `expired` / `released` / `revoked`；「已到期」不落库 |
| `expires_at` | `null` = 永久；UTC ISO 8601 |
| `created_at` / `updated_at` | UTC ISO 8601 |

### 失效三通道

1. **资源释放自动失效**：每次扫描 worker 在判定前，把该账号 `active` 屏蔽中资源
   已不在当前资产清单（含 `gone`）的行置 `released`。系统动作，只记 `logger.info`，
   不写用户审计。
2. **到期重新浮出**：`status=active` 且 `expires_at <= now` 派生为 `expired`，
   findings 默认筛选（`new,expired`）会重新展示该资源，作为到期复核提示；
   用户 PUT 续期即可恢复 `shielded`。
3. **手动解除**：DELETE 置 `revoked`，立即回到 `new`。

### 列表筛选

- `account_en_name`：精确过滤。
- `status`：`active`（未到期）/ `expired`（已到期派生）/ `released` / `revoked` / `all`（默认）。

### 与 findings / 报表的关系

- findings 列表每行带 `disposition`（新增字段），默认筛选 `new,expired`，
  即**默认隐藏 shielded**；显式传 `disposition=new,shielded,expired` 可查看全部。
- 扫描详情 `disposition_summary` 给三桶计数；Excel 导出同样默认 `new,expired`。
- 屏蔽作用于读取侧：历史扫描的 finding 会按**当前**屏蔽状态与时间重新派生
  disposition，不改写 finding 行，也不影响扫描 `stats` 的原始计数口径。
