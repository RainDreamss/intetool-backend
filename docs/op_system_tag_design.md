# 🏷️ OP 资产标签系统设计（op_system_tag_design）

> 状态：设计稿（待评审）
> 关联模块：`app/services/op_system_service.py`、`app/dao/op_system_dao.py`
> 硬约束：旧 OP 库（`device.t_host_info`，192.0.2.142:3307）为**只读**，不允许加列/建表；
> 标签数据必须落在新库（`InteTool` bind），通过业务键与旧库资产做**跨库逻辑关联**。

---

## 一、背景与需求

给资产系统增加用户自定义标签，一条资产记录可挂多个标签键值，例如：

```json
{
    "bill": [
        {"name": "caiji", "ratio": 60},
        {"name": "reading", "ratio": 40}
    ],
    "env": ["prod", "hk"],
    "owner": "zhangsan"
}
```

从该示例可归纳出标签值的三种形态：

| 形态 | 示例 | 特点 |
|------|------|------|
| 标量 scalar | `owner: "zhangsan"` | 单值 |
| 列表 list | `env: ["prod", "hk"]` | 多值、无内部结构 |
| 结构化 structured | `bill: [{name, ratio}]` | 多值、**值内部有原子结构**，有跨值约束（ratio 合计 = 100） |

标签系统必须是**通用**的（分账 bill 只是第一个用例），后续可能出现 `cost_center`、`project`、`backup_policy` 等任意键。

---

## 二、方案比选

### 方案 A：纯 EAV 行级存储（每"键值对"一行）

```
(asset_id, key, value) 行：("SN001", "env", "prod"), ("SN001", "env", "hk") ...
```

- ✅ 检索最强：任意 `key=value` 都可走索引。
- ❌ **bill 无法表达**：`{name: "caiji", ratio: 60}` 的 name 与 ratio 是原子对，拆成两行会破坏一致性，且"ratio 合计=100"的校验需要应用侧聚合。
- ❌ 键无治理：任意人可造任意键，脏键蔓延（拼写错误、同义键）。

### 方案 B：单行 JSON 大字段（每资产一行 tags 文档）

```
(asset_id, tags) 行：tags = {"bill": [...], "env": [...], "owner": "..."}
```

- ✅ 与需求示例结构完全一致，读写直观。
- ❌ 并发写冲突：两人同时改同一资产的不同标签互相覆盖。
- ❌ 单键不可索引、不可加约束；键无治理。

### 方案 C：字典表 + 按 key 拆行的 JSON 值（**推荐**）

```
tag_key 字典表（键治理：键名/值类型/描述/校验规则）
asset_tag 数据表（每资产 × 每 key 一行，值整列存 JSON，唯一约束 (series, key)）
```

- ✅ **bill 原子性**：一个 key 的结构化值整体一行，service 层统一校验 ratio 合计。
- ✅ **并发安全**：不同 key 不同行，UPDATE 粒度天然隔离。
- ✅ **键治理**：先建键（登记值类型）才能打标，杜绝脏键；字典表天然给前端提供标签键选择器。
- ✅ 检索折中：MySQL 下可用 `JSON_CONTAINS(tag_value, ...)`；SQLite 下应用侧过滤（量级 ~8 万行、标签覆盖率初期很低，应用侧过滤可接受，见 §5.4）。
- ✅ 迁移友好：见 §六。

---

## 三、存储设计（新库 InteTool bind）

### 3.1 表结构

```sql
-- ① 标签键字典（键治理 + 元数据）
CREATE TABLE op_asset_tag_key (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    key_name     VARCHAR(64)  NOT NULL UNIQUE,     -- 如 bill / env / owner（小写、下划线）
    display_name VARCHAR(128) NOT NULL,            -- 展示名，如 "分账比例"
    value_type   VARCHAR(16)  NOT NULL,            -- scalar | list | structured
    struct_schema TEXT,                            -- structured 时的结构约定（JSON，见 3.2）
    description  VARCHAR(255),
    is_active    TINYINT(1)   NOT NULL DEFAULT 1,  -- 停用后不可新增打标，存量只读
    created_by   VARCHAR(64),
    updated_by   VARCHAR(64),
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- ② 资产标签数据（每资产 × 每键一行，值整列 JSON）
CREATE TABLE op_asset_tag (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    asset_series VARCHAR(255) NOT NULL,            -- ← 旧库 t_host_info.Fseries（设备编号）
    host_name    VARCHAR(255),                     -- 冗余快照，仅用于排查/迁移核对，不参与关联
    tag_key_id   INT NOT NULL,
    tag_value    JSON NOT NULL,                     -- 标量存 "zhangsan"，列表存 ["prod","hk"]，
                                                   -- 结构化存 [{"name":"caiji","ratio":60}]
    created_by   VARCHAR(64),
    updated_by   VARCHAR(64),
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_series_key (asset_series, tag_key_id),
    KEY idx_series (asset_series),
    CONSTRAINT fk_tag_key FOREIGN KEY (tag_key_id) REFERENCES op_asset_tag_key(id)
);
```

> SQLAlchemy 侧统一用 `JSON` 类型列：在 MySQL 映射为 `JSON`，在 SQLite 映射为 `TEXT`，
> 与 `config.build_db_uri()` 的 SQLite/MySQL 双模部署保持兼容。

### 3.2 值类型与校验（service 层规则）

| value_type | 合法 JSON 形态 | 写入校验 |
|------------|----------------|----------|
| `scalar`   | 任意标量（str/int/bool） | 非空 |
| `list`     | 字符串数组 | 非空、去重、元素非空 |
| `structured` | 由 `struct_schema` 约定 | 按约定校验 |

`struct_schema` 以 bill 为例：

```json
{
    "item_fields": {"name": "string", "ratio": "number"},
    "required": ["name", "ratio"],
    "constraints": [{"rule": "sum", "field": "ratio", "equals": 100}]
}
```

校验引擎做成通用规则解释器（sum/min/max/unique 等），**分账只是第一个消费者**，
后续新结构化标签只需登记 schema，不需要改校验代码。

### 3.3 关联键论证：为什么用 `Fseries`（设备编号）

| 候选键 | 结论 |
|--------|------|
| `t_host_info.Id`（旧库主键） | ❌ 旧库自增 ID，迁入新库时新表通常重新生成主键，作为长期外键不可靠 |
| `Fhost_name`（主机名） | ⚠️ 主机名会改名（重装/规范调整），作为长期键有漂移风险 |
| `Fseries`（设备编号/序列号） | ✅ 与硬件绑定、跨库稳定，且现有 `by-series` 接口已将其作为查询键，用户直觉一致 |

**风险与对策**（上线前必须执行的数据核查，旧库只读、仅 SELECT）：

```sql
-- ① Fseries 空/重复率（空值和重复会破坏唯一关联语义）
SELECT
    COUNT(*)                                                        AS total,
    SUM(Fseries IS NULL OR Fseries = '')                             AS empty_series,
    COUNT(*) - COUNT(DISTINCT Fseries)                               AS dup_series
FROM t_host_info;

-- ② 重复明细
SELECT Fseries, COUNT(*) c FROM t_host_info
WHERE Fseries IS NOT NULL AND Fseries <> ''
GROUP BY Fseries HAVING c > 1 ORDER BY c DESC;
```

- 空值资产：允许打标，但前端需提示"Fseries 缺失，标签仅本地维护"；或后续推动补录设备编号。
- 重复值资产：以 `(Fseries, Id)` 二元组在 `host_name` 冗余列中辅助定位，打标时如检测到重复需拒绝并提示先治理数据。
- `host_name` 冗余列：**仅作审计快照**，每次写入时刷新，不参与任何 JOIN —— 避免旧库改名后本表快照漂移出错误数据，改名场景以 `Fseries` 反查旧库实时值为准。

---

## 四、数据流设计

### 4.1 读路径（与现有富化模式对齐）

沿用 `_enrich_host_data` 的"批量 IN 查询 + 注入"模式，新增一步标签注入：

```
DAO 返回 raw_results（含 Fseries）
  → 新库 DAO: SELECT tag_value ... FROM op_asset_tag WHERE asset_series IN (:series_list)
  → 组装 {series: {key_name: value}}
  → 注入 item["f_tags"] = {"bill": [...], "env": [...], "owner": "..."}
```

- 单次批量 IN 查询，无 N+1；
- 无标签的资产 `f_tags = {}`，**不改变现有响应契约的既有字段**（新增字段向后兼容）；
- 查询标签失败（新库异常）时降级为 `f_tags = {}`，不阻断旧库资产查询主流程（与现有字典翻译失败即返回空的处理一致）。

### 4.2 写路径

```
PUT /tags/{series}/{key}
  → 鉴权（oper/admin）
  → 校验 key 在字典中且 is_active=1
  → 按 value_type + struct_schema 校验值
  → UPSERT（唯一约束 uk_series_key 幂等）
  → log_user_action 审计
```

---

## 五、API 设计（挂 op-system 蓝图）

| Method | URL | 鉴权 | 说明 |
|--------|-----|------|------|
| GET | `/api/op-system/tag-keys` | 🔑（全角色） | 标签键字典列表（前端打标面板的键选择器） |
| POST | `/api/op-system/tag-keys` | 🔑（admin/oper） | 新增标签键（登记值类型/schema） |
| PUT | `/api/op-system/tag-keys/<key_name>` | 🔑（admin） | 修改字典（描述/schema，改 value_type 需确认无存量） |
| DELETE | `/api/op-system/tag-keys/<key_name>` | 🔑（admin） | 删除键（有存量数据时拒绝） |
| GET | `/api/op-system/assets/<series>/tags` | 🔑（全角色） | 查资产全量标签 |
| PUT | `/api/op-system/assets/<series>/tags/<key_name>` | 🔑（user/oper/admin） | UPSERT 单键值 |
| DELETE | `/api/op-system/assets/<series>/tags/<key_name>` | 🔑（user/oper/admin） | 删除单键 |
| POST | `/api/op-system/assets/search-by-tag` | 🔑（全角色） | 按标签反查资产（见 5.4） |

### 5.4 按标签反查资产

请求（支持多条件 AND）：

```json
{"filters": [
    {"key": "env", "op": "contains", "value": "prod"},
    {"key": "owner", "op": "eq", "value": "zhangsan"}
]}
```

执行策略：

- 第一步（新库）：按 `tag_key_id` IN + JSON 条件过滤出 `asset_series` 集合（`eq`/`contains` 均可用 JSON 函数或应用侧过滤）；
- 第二步（旧库）：复用现有 `query_host_info_by_series(series_list)` 反查资产明细 + 富化返回。

> 分层理由：标签库属新库模块，不与旧库 DAO 耦合；series 集合过大时需在 service 层设上限（如 500）并分批。

---

## 六、迁移路径（老库数据迁出到新库环境）

本设计对迁移的关键承诺：**标签表对"资产本体存在哪、主键是什么"零依赖**。

```
【现在】                                  【迁移后】
旧库 t_host_info ──Fseries──┐             新库 t_asset(迁入后)
                            │                └─ series 列（建议加唯一索引）
新库 op_asset_tag ───────────┘             新库 op_asset_tag（无需任何变更）
  (asset_series + host_name 快照)            └─ JOIN t_asset.series 语义不变
```

迁移步骤建议（届时另立方案文档）：

1. 旧库 `t_host_info` 全量导出 → 清洗（GBK 乱码、IPv6 提取等复用现有 DAO 逻辑）→ 写入新库资产表，**保留 Fseries 为唯一业务列**；
2. 标签表无需迁移改写（`asset_series` 语义不变）；用 `host_name` 快照列做一次**核对报表**（标签快照主机名 vs 迁入后主机名），仅报告差异、不自动修正；
3. 切换读路径：DAO 从"跨库逻辑关联"改为"同库 JOIN"，接口与响应契约完全不变；
4. 可选增强：为 `op_asset_tag.asset_series` 建指向新资产表的外键。

---

## 七、风险与开放问题

| # | 风险/问题 | 状态 |
|---|-----------|------|
| 1 | `Fseries` 空/重复率未核查（§3.3 SQL 待执行） | ☐ 上线前必查 |
| 2 | SQLite 部署下 JSON 检索退化为应用侧过滤 | 量级可控，MySQL 环境可平滑升级为 JSON 函数/生成列 |
| 3 | 旧库资产下线后标签成为孤儿数据 | 定期任务核对 series 存在性，报告不删除（迁移核对可能仍需要） |
| 4 | `structured` 的 schema 变更影响存量数据 | 修改 schema 时必须校验存量全部合法，否则拒绝变更 |
| 5 | 标签键权限粒度（谁能造键/谁能打标） | 初版：造键 admin/oper，打标全角色；后续按需细化 |

---

## 八、实施计划

实施顺序与逐项检查清单属本地工作文档，不随仓库发布。
