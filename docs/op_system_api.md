# 🖥️ OP 系统主机资产查询 API 文档

> **Base URL**: `http://<host>:5000/api/op-system`  
> **Content-Type**: `application/json`  
> **认证方式**: 所有接口需携带请求头 `Authorization: Bearer <token>`

数据源为旧 OP 资产管理系统数据库（**只读**）。旧库使用错误字符集存储（GBK 误存为 latin1），
DAO 层读取时已自动还原中文；旧库无 IPv6 字段，IPv6 地址由系统从 `Fwide_ip` / `Fdesc`
文本中自动提取为 `fipv6_address` 列表。

所有接口返回统一 JSON 格式：

```json
{
  "code": "success",
  "message": "成功",
  "data": { ... }
}
```

- `code`: 业务状态码（字符串），`"success"` 表示成功
- `message`: 人类可读提示信息
- `data`: 返回数据（可能为 `null`）

---

## 📦 主机对象（HostInfoResponse）

除 `/nodes` 外，所有接口的 `data` 中主机记录均为以下结构：

```json
{
  "id": 12345,
  "fhost_name": "host001",
  "flan_ip": "192.0.2.100",
  "fwide_ip": "203.0.113.40  203.0.113.10",
  "fdesc": "示例机房A,fe80::5054:ff:fe00:100",
  "fposition": "192.168.1.1 255.255.255.0",
  "ftag": "A08-B07",
  "fhost_alias": "主机描述",
  "flast_name": "zhangsan",
  "fos_type": 32,
  "fstatus": 0,
  "frun_status": 0,
  "fgroup_id": 120,
  "fseries": "SN2023001",
  "fnote_id": 217,
  "f_group_name": "demo",
  "f_workline_name": "B国内中台",
  "f_device_type_name": "AL-ECS",
  "f_resource_type": 6,
  "f_resource_type_name": "虚拟机/云产品",
  "f_os_name": "RHEL5U5_x64",
  "f_node_name": "示例节点B",
  "f_node_type": 7,
  "f_node_type_name": "办公室",
  "fipv6_address": ["fe80::5054:ff:fe00:100"]
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | int | 主机记录 ID（t_host_info 主键） |
| `fhost_name` | str | 主机名（如 host002、host003） |
| `flan_ip` | str \| null | 内网 IP |
| `fwide_ip` | str \| null | 外网 IP（**空格分隔**可含多个；旧数据中也可能混有 IPv6） |
| `fdesc` | str \| null | 主机用途（已做 GBK 乱码还原） |
| `fposition` | str \| null | 网关/掩码 |
| `ftag` | str \| null | 机柜标签 |
| `fhost_alias` | str \| null | 主机描述/别名 |
| `flast_name` | str \| null | 最近更新人员 |
| `fos_type` | int \| null | 操作系统类型编码（见 `f_os_name`） |
| `fstatus` / `frun_status` | int \| null | 状态 / 运行状态编码（旧库无字典表，含义待考） |
| `fgroup_id` | int \| null | 所属组 ID（见 `f_group_name`） |
| `fseries` | str \| null | 设备序列号 |
| `fnote_id` | int \| null | 节点（机房）ID（见 `f_node_name`） |
| `f_group_name` | str \| null | 组名（ccuser.t_group_info 翻译） |
| `f_workline_name` | str \| null | **业务线名**（组 → t_work_line 二级翻译，如 B直播业务） |
| `f_device_type_name` | str \| null | **资源类型 / 设备型号名**（如 AL-ECS、DELL1950、虚拟机），⭐ 前端展示「资源类型」用这个字段 |
| `f_resource_type` | int \| null | 资源大类编码（t_device_type.Ftype，0~7） |
| `f_resource_type_name` | str \| null | 资源大类名称，见下方映射表，适合做筛选分组 |
| `f_os_name` | str \| null | 操作系统名称（t_os_info 翻译，如 RHEL5U5_x64、ESXi4.0） |
| `f_node_name` | str \| null | 节点/机房名称（t_node_info 翻译） |
| `f_node_type` / `f_node_type_name` | int / str \| null | 节点类型编码及名称 |
| `fipv6_address` | list[str] | 从 `fwide_ip` 和 `fdesc` 中提取的 IPv6 地址列表（去重；无则为 `[]`） |

### 资源大类映射（f_resource_type → f_resource_type_name）

| 编码 | 名称 | 编码 | 名称 |
|---|---|---|---|
| 0 | 网络监控安全设备 | 4 | 配件 |
| 1 | 服务器 | 5 | 万兆光模块 |
| 2 | 交换机 | 6 | 虚拟机/云产品 |
| 3 | 光模块/板卡 | 7 | RAID卡 |

### 节点类型映射（f_node_type → f_node_type_name）

| 编码 | 名称 | 编码 | 名称 |
|---|---|---|---|
| 0 | 其他 | 6 | 铁通节点 |
| 1 | 电信节点 | 7 | 办公室 |
| 2 | 网通节点 | 8 | 库存 |
| 3 | 电信网通双路节点 | 9 | 业务节点 |
| 4 | 移动节点 | 10 | 库存节点 |
| 5 | 联通节点 | | |

---

## 🔍 二、主机查询接口

### 1. 按主机名批量查询
- **URL**: `/hosts/by-names`
- **Method**: `POST`
- **Body**:
  ```json
  { "hostnames": ["host002", "host003", "host001"] }
  ```
- **限制**:
  - 非空列表，最多 **100** 个（自动去重、去空白）
  - 仅允许 ASCII 字符：字母、数字、`_`、`.`、`-`（含中文等字符返回 400）
- **Response**: `data` 为主机对象数组，**按输入顺序**返回；未命中的主机名不出现在结果中
  ```json
  { "code": "success", "message": "成功", "data": [ {主机对象}, ... ] }
  ```

---

### 2. 按公网 IP 批量查询
- **URL**: `/hosts/by-public-ips`
- **Method**: `POST`
- **Body**:
  ```json
  { "public_ips": ["203.0.113.40", "203.0.113.10"] }
  ```
- **限制**: 非空列表，最多 **100** 个（自动去重、去空白）
- **匹配规则**: `fwide_ip` 为空格分隔多 IP 字段，按**整词精确匹配**（不会出现
  `3.0.113.40` 误命中 `203.0.113.40` 的子串误报）；一个 IP 可能命中多台主机，
  同一主机命中多个查询 IP 时会出现多次
- **Response**: `data` 为主机对象数组，按输入 IP 顺序分组排列

---

### 3. 按设备序列号批量查询
- **URL**: `/hosts/by-series`
- **Method**: `POST`
- **Body**:
  ```json
  { "series_list": ["SN2023001", "SN2023002"] }
  ```
- **限制**: 非空列表，最多 **100** 个；仅允许 ASCII（字母、数字、`_`、`.`、`-`）
- **Response**: `data` 为主机对象数组，**按输入顺序**返回

---

### 4. 按 IPv6 地址查询
- **URL**: `/hosts/by-ipv6`
- **Method**: `POST`
- **Body**:
  ```json
  { "ipv6_addresses": ["2409:8c20:8ab1:20e::28", "fe80::5054:ff:fe00:100"] }
  ```
- **限制**: 非空列表，最多 **100** 个；必须包含 `:`（自动转小写、去重）
- **匹配规则**: 旧库无 IPv6 字段，在 `Fwide_ip` 和 `Fdesc` 两个字段中做**包含式模糊匹配**
  （LIKE），支持不完整地址片段查询；结果按主机名去重
- **Response**: `data` 为主机对象数组；`fipv6_address` 字段返回从该机文本中提取出的全部 IPv6

---

### 5. 按用途（Fdesc）关键词模糊搜索（分页）
- **URL**: `/hosts/by-desc`
- **Method**: `POST`
- **Body**:
  ```json
  { "keywords": ["移动机房", "cdn"], "page": 1, "per_page": 20 }
  ```
- **限制**:
  - `keywords`: 非空列表，最多 **50** 个，每个关键词至少 **2** 个字符（自动去重）
  - `page`: ≥ 1，默认 1
  - `per_page`: 1 ~ **100**，默认 20
- **匹配规则**: 对 `Fdesc`（主机用途）做 LIKE 模糊匹配，多个关键词取**并集**去重
- **Response**（标准分页外壳：`data.items` + `data.pagination`）:
  ```json
  {
    "code": "success",
    "message": "成功",
    "data": {
      "items": [ {主机对象}, ... ],
      "pagination": { "page": 1, "per_page": 20, "total": 150, "total_pages": 8 }
    },
    "trace_id": "..."
  }
  ```

---

### 6. 按节点（机房）分页查询主机资产
- **URL**: `/hosts/by-node`
- **Method**: `POST`
- **Body**:
  ```json
  { "node_id": 217, "page": 1, "per_page": 100 }
  ```
- **参数**:
  - `node_id` (int, required): 节点 ID，取值来自 `GET /nodes` 接口
  - `page`: ≥ 1，默认 1
  - `per_page`: 1 ~ **100**，默认 20
- **说明**: 返回该节点下所有主机（含服务器、交换机、虚拟机、配件等全部资产），
  按主机 ID 升序稳定分页
- **Response**: 结构同 by-desc（`data.items` + `data.pagination` 标准分页外壳）

---

## 🗂️ 三、节点字典接口

### 7. 获取全部节点（机房）列表
- **URL**: `/nodes`
- **Method**: `GET`
- **参数**: 无
- **说明**: 供前端「节点选择器」使用，选中节点后调用 `/hosts/by-node` 查看资产。
  数据源 t_node_info 仅约 100 行，一次全量返回，按节点类型、ID 排序
- **Response**:
  ```json
  {
    "code": "success",
    "message": "成功",
    "data": [
      {
        "id": 217,
        "fname": "示例节点B",
        "ftype": 7,
        "ftype_name": "办公室",
        "faddr": "北京市海淀区xxx"
      }
    ]
  }
  ```

---

## 📡 四、网络拨测接口

### 8. 批量 ping 拨测
- **URL**: `/hosts/ping`
- **Method**: `POST`
- **Body**:
  ```json
  { "ips": ["203.0.113.40", "8.8.8.8"], "count": 3 }
  ```
- **参数**:
  - `ips` (list[str], required): **仅支持 IPv4**（严格格式校验；IPv6 显式拒绝，服务端暂无 v6 出口）。
    1 ~ **50** 个，自动去重、去空白；单 IP 探测传长度为 1 的列表即可
  - `count` (int, optional): 每个 IP 的探测包数量，1 ~ 5，默认 3
- **执行模型**: 服务端线程池**并发**拨测（单批并发上限 30），整个请求只占 1 个连接；
  ≤30 个 IP 约 `count + 2` 秒内一次性返回，31~50 个分两波、最坏约 `2 × (count + 3)` 秒；
  结果数组与输入顺序一致（去重后）
- **并发限制**: 全服共享 **30** 个拨测额度（按 IP 粒度占用）。某 IP 等待额度
  最多 2 秒，仍拿不到时**仅该条结果**的 `error` 带 `Too_Many_Ping_Tasks` 标记，
  同批其他 IP 正常拨测（部分成功模型，HTTP 层仍返回 200，前端可对受限条目稍后重试）
- **Response**:
  ```json
  {
    "code": "success",
    "message": "成功",
    "data": [
      {
        "ip": "203.0.113.40",
        "reachable": true,
        "packets_sent": 3,
        "packets_received": 3,
        "packet_loss": 0.0,
        "rtt_min_ms": 8.12,
        "rtt_avg_ms": 9.24,
        "rtt_max_ms": 10.51,
        "error": null
      },
      {
        "ip": "8.8.8.8",
        "reachable": false,
        "packets_sent": 3,
        "packets_received": 0,
        "packet_loss": 100.0,
        "rtt_min_ms": null, "rtt_avg_ms": null, "rtt_max_ms": null,
        "error": null
      }
    ]
  }
  ```
- **字段说明**:
  - `reachable`: 至少收到一个回包即为 true
  - `packet_loss`: 丢包率百分比（如 33.3）
  - `rtt_*_ms`: 往返时延统计；不可达时为 `null`
  - `error`: 三类情况非空 —— ① 并发额度等待超时（`Too_Many_Ping_Tasks: ...`）
    ② 服务器无 ping 命令 / 执行超时等执行层错误 ③ 其他未预期异常。
    **普通不可达不算错误**（`reachable=false, packet_loss=100, error=null`）

---

### 9. 批量主机 DNS 解析检查
- **URL**: `/hosts/dns-check`
- **Method**: `POST`
- **用途**: 检查主机（前缀 + 基础域名拼接的 FQDN）是否有 DNS 解析（A 记录）
- **Body**:
  ```json
  {
    "hosts": ["www", "host002", "nonexistent-xyz"],
    "base_domain": ".example.com",
    "dns_server": null
  }
  ```
- **参数**:
  - `hosts` (list[str], required): 主机前缀列表，1 ~ **100** 个（自动去重、去空白、转小写）；
    仅允许 ASCII 字母、数字、`_`、`.`、`-`，且不能以点开头/结尾
  - `base_domain` (str, optional): 基础域名，默认 `".example.com"`（不带前导点会自动补）；
    传空串 `""` 表示 `hosts` 本身就是完整域名；若某主机已以 base_domain 结尾，不会重复拼接
  - `dns_server` (str, optional): DNS 服务器，三种取值：
    - `null`（默认）: 优先使用 **223.5.5.5**，其不可用时自动回退系统解析器
    - `"system"`: 强制使用服务端系统解析器（/etc/resolv.conf）
    - 指定 IP（如 `"223.5.5.5"`）或域名（域名会先经系统解析器换成 IP；解析失败返回 400）
- **执行模型**: 纯 Python 实现（dnspython，无 shell 调用）；线程池并发（≤20），
  结果顺序与输入一致；91 个主机实测约 0.2 秒（正常解析场景），最坏（全部超时）约 10 秒
- **Response**:
  ```json
  {
    "code": "success",
    "message": "成功",
    "data": {
      "dns_server": "223.5.5.5",
      "results": [
        {
          "host": "www",
          "domain": "www.example.com",
          "resolved": true,
          "addresses": ["203.0.113.20"],
          "error": null
        },
        {
          "host": "nonexistent-xyz",
          "domain": "nonexistent-xyz.example.com",
          "resolved": false,
          "addresses": [],
          "error": null
        }
      ]
    }
  }
  ```
- **字段说明**:
  - `dns_server`: 本次实际使用的 DNS 服务器（含回退提示，如
    `"system (223.5.5.5 不可用，已回退系统解析器)"`）
  - `resolved`: 是否存在 A 记录
  - `addresses`: 解析到的全部 A 记录（去重升序）
  - `error`: **正常无解析（NXDOMAIN/无A记录）为 `null`**；仅执行层错误非空
    （查询超时、指定 DNS 服务器不可达等），单条出错不影响同批其他主机

---

## ⚠️ 五、错误响应

| 场景 | HTTP 状态码 | code | 示例 message |
|---|---|---|---|
| 缺少 JSON body | 400 | `Validation_Error` | `请求体必须为 JSON` |
| 参数校验失败（空列表/超长/非法字符等） | 400 | `Validation_Error` | `hostnames: Too many hostnames (max 100)` |
| 未携带 token | 401 | `Missing_Token` | `该操作需要登录授权，请先登录` |
| token 无效或过期 | 401 | `Invalid_Token` | `登录凭证无效或已过期，请重新登录` |
| 旧库查询失败 | 503 | `Service_Unavailable` | `数据库服务暂时不可用，请稍后重试`（DatabaseError 统一渲染，原始错误只进服务端日志） |

错误响应示例：

```json
{ "code": "Validation_Error", "message": "hostnames: hostname '主机1' contains invalid characters. Only ASCII letters, digits, underscores, dots and hyphens are allowed.", "data": { "errors": [{ "field": "hostnames", "message": "hostname '主机1' contains invalid characters. Only ASCII letters, digits, underscores, dots and hyphens are allowed.", "type": "value_error" }] }, "trace_id": "..." }
```

---

## 📝 六、备注（实现约定）

1. **字符集**: 旧库为 GBK 误存 latin1，服务端读取时自动还原，接口一律输出正常 UTF-8 中文
2. **IPv6 提取**: 先做乱码还原，再用 `ipaddress.IPv6Address` 校验提取（含 link-local、
   `%zone` 作用域地址），从 `Fwide_ip` 与 `Fdesc` 两处合并去重
3. **只读**: 本模块对旧库只有 SELECT，无任何写操作
4. **性能**: 所有字典翻译（组/业务线/设备型号/OS/节点）均为主键 IN 批量查询小表；
   by-node 分页为 COUNT + LIMIT 单次扫描（8 万行表实测约 300ms）；
   by-public-ips 为单条 SQL 单次扫描，仅回传命中行
5. `fstatus` / `frun_status` 目前只透出原始编码，旧库无对应字典表，含义确认后再补翻译
6. **ping 拨测**: 服务端以参数列表方式调用系统 `ping`（shell=False），IP 已过严格 IPv4
   校验，无命令注入风险；批量接口内部线程池并发（单批上限 30，≤50 个 IP 分批执行），
   整个请求只占 1 个 HTTP worker；
   并发额度为**进程内**信号量（30，按 IP 粒度占用），若以多 worker 进程部署
   （如 gunicorn -w N），实际全服上限为 30 × N，需要严格全局限流时再引入共享计数
7. **DNS 检查**: 纯 Python 实现，依赖 `dnspython`（当前环境已装 2.8.0，部署新环境时需
   `pip install dnspython`）；每个查询使用独立 Resolver 实例，线程安全；默认 DNS 服务器
   `223.5.5.5` 每次请求解析一次其 IP，不可用时自动回退系统解析器
