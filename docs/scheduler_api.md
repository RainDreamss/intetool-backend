# ⏱️ 调度器配置 API 文档

> 面向前端的接口文档，对应路由 `app/routes/scheduler.py`、服务层 `app/services/scheduler_service.py`。
> 平台内置**进程内调度器**（APScheduler，`app/utils/scheduler.py` 唯一收口），承载常驻周期任务：
> 邮件轮询（EmailForwarder 平台化）与定时扫描触发。本文档覆盖调度器全局配置接口。

---

## 0. 通用约定

| 项 | 说明 |
|----|------|
| **Base URL** | `http://<host>:5000`（以实际部署为准） |
| **Content-Type** | `application/json` |
| **认证** | 🔑 需 `Authorization: Bearer <token>`；读写均需 `admin` 或 `oper` 角色 |
| **时间字段** | 带 `+00:00` 偏移的 ISO 8601 字符串或 `null`（UTC） |

统一响应外壳与全局错误码约定见 [auth_api.md](./auth_api.md) 与 [README.md](./README.md#四通用约定)。

### 调度器运行语义（重要）

| 语义 | 说明 | 前端含义 |
|------|------|----------|
| **单进程调度** | 调度器随平台进程启停（gunicorn 单 worker 前提）；`SCHEDULER_ENABLED=false` 一律不启动；test profile 默认不启动，显式设 `SCHEDULER_ENABLED=true` 可 opt-in（本地真实轮询测试用） | 无独立部署组件 |
| **恢复立即重跑** | 进程启动即立刻执行一轮轮询；停机期间错过的触发点**不逐个回放**，合并为恢复时一次补跑 | 停机不丢邮件（未读标记在邮件服务器上），恢复后首轮全部拉走 |
| **不并发、不堆积** | 同一任务同一时刻最多一个实例（`max_instances=1`）：上一轮未结束时到点的触发**直接跳过** | 配置的间隔是下限；邮件量大/服务器慢时实际间隔会自动拉长，不会雪崩 |

当前常驻 job 两类：**邮件轮询**（间隔即本文档配置项）与**定时扫描 tick**（固定 60 秒检查粒度，不可配；扫描计划与其周期经 `/api/scan-schedules` 配置，见 [alarm_scan_api.md](./alarm_scan_api.md)）。

### 模块错误码

| HTTP 状态 | `code` | 触发场景 |
|-----------|--------|----------|
| 400 | `Validation_Error` | 间隔超出 5-3600 秒范围；请求体未提供有效字段；`error_notify_bot_id` 指向的机器人不存在 |
| 401 | `Missing_Token` / `Invalid_Token` | 未携带 / 无效 Token |
| 403 | `Insufficient_Permissions` | 角色不足（需 admin/oper） |

---

## 1. 查询调度器配置

- **URL**：`/api/scheduler/settings`
- **Method**：`GET`
- **角色**：`admin` / `oper`

无参数。返回当前生效配置：

| 字段 | 类型 | 说明 |
|------|------|------|
| `email_poll_enabled` | bool | 邮件轮询总开关 |
| `email_poll_interval_seconds` | int | 邮件轮询间隔（秒） |
| `error_notify_bot_id` | int \| null | 邮件轮询错误通知（邮箱连接失败、处理异常等）发送到的机器人，引用 `notification_bots.id`（候选项见 `GET /api/notification-bots`，email_forwarder_api.md）；`null` = 仅记日志不外发 |
| `updated_at` | string \| null | 最近修改时间；**从未修改过（配置行尚不存在）时为 `null`**，此时前两个字段为出厂默认值（`true` / 60，默认间隔可由服务端配置调整） |

GET 无副作用：配置行不存在时返回默认值但**不落库**。

```json
{
  "code": "success",
  "message": "Success",
  "data": {
    "email_poll_enabled": true,
    "email_poll_interval_seconds": 60,
    "error_notify_bot_id": null,
    "updated_at": "2026-12-09T08:00:00+00:00"
  },
  "trace_id": "5941dff21377"
}
```

---

## 2. 修改调度器配置

- **URL**：`/api/scheduler/settings`
- **Method**：`PUT`
- **角色**：`admin` / `oper`（写入记审计日志）

### 请求参数（JSON body）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `email_poll_enabled` | bool | ❌* | 邮件轮询总开关 |
| `email_poll_interval_seconds` | int | ❌* | 轮询间隔秒数，**范围 5-3600** |
| `error_notify_bot_id` | int \| null | ❌* | 错误通知机器人 ID，必须存在（否则 400）；**显式传 `null` = 清除**（恢复为仅记日志） |

\* 至少提供一个有效字段，否则 400：`email_poll_enabled` / `email_poll_interval_seconds` 的非 null 值，或显式出现的 `error_notify_bot_id`（含传 null 清除）。未提供的字段保持原值。

```json
{ "email_poll_interval_seconds": 30 }
```

### 生效语义

- **即时生效，无需重启进程**：调度器在运行中对轮询任务改期/暂停/恢复
- `email_poll_enabled=false`：轮询暂停（已有配置保留）；`true`：按当前间隔恢复
- 配置持久化在库内，进程重启后保持

> ⚠️ **低间隔风险**：每轮轮询会对**每个启用邮箱**各建立一次 IMAP 连接（登录→拉取→登出）。
> 间隔压到很低（如下限 5s）时：① 可能触发邮件服务器的连接频率限制甚至临时封禁；
> ② 单轮耗时超过间隔时后续触发会被持续跳过，**实际间隔退化为单轮耗时**，配置值形同虚设。
> 日常建议 30-60s；确需更低的实时性请评估 IMAP IDLE 推送方案（未实施）。

### 响应

200，`data` 为更新后的完整配置（结构同第 1 节）。

---

## 3. 调度系统链路总览

覆盖五条链路：进程启动装配、邮件轮询 job、定时扫描 tick job、task_runner 后台执行、
配置热更新。故障隔离为三层：轮级兜底（调度线程永不死于异常）→ 邮箱级独立
try/except + 独立事务（单邮箱失败不影响后续邮箱）→ 单邮件级 except（网络类异常
保留未读下轮重试）。所有外呼点均有超时护栏：IMAP 30s、钉钉 10s、翻译 15s
（translate 库自身零超时，由 service 注入），单轮耗时因此有界；超过间隔时
`max_instances=1` 跳过后续触发，邮件不丢（未读标记在邮件服务器上），只延迟。

```mermaid
flowchart TD
    subgraph BOOT["① 进程启动 create_app"]
        A["gunicorn 单 worker"] --> B["create_app 尾部"]
        B --> C{"门禁<br/>SCHEDULER_ENABLED=false 恒关<br/>APP_PROFILE=test 需显式 true 才开"}
        C -->|关| C0["无调度器<br/>pytest 恒走此支 conftest 锁死"]
        C -->|开| D["BackgroundScheduler<br/>coalesce=True misfire=None<br/>max_instances=1 全局默认"]
        D --> E["register_email_poll_job<br/>读 scheduler_settings 无行=默认开<br/>next_run_time=now 恢复立即重跑"]
        D --> F["register_scan_tick_job<br/>固定 60s 检查粒度"]
    end

    subgraph POLL["② 邮件轮询 job 全局间隔 默认60s"]
        E --> G["run_email_poll_cycle<br/>独立 app context 轮级兜底 except"]
        G --> H{"scheduler_settings<br/>enabled?"}
        H -->|否| H0["本轮结束"]
        H -->|是| I["ORM 读 4 张配置表<br/>mailbox / forward_rules<br/>shield_rules / bots+Fernet解密"]
        I --> J["for 每个启用邮箱<br/>★邮箱级 try/except + 独立事务"]
        J --> K["IMAP timeout=30<br/>login→select→search UNSEEN<br/>finally logout"]
        K --> L["for 每封未读 ★单邮件级 except<br/>fetch→立即标Seen→解码→清洗"]
        L --> M{"屏蔽规则命中?<br/>正则 用清洗前原文"}
        M -->|是| N["丢弃该邮件"]
        M -->|否| O["转发规则按 exec_order<br/>命中→bot缺失跳过→is_break终止"]
        O --> P["翻译 15s 护栏→字节预算截断<br/>→钉钉加签发送 timeout=10"]
        J -->|单邮箱成功| Q["last_check_at=now<br/>last_error=NULL commit"]
        J -->|单邮箱失败| R["last_error=摘要 commit<br/>防刷屏通知 仅错误变化时发<br/>→继续下一邮箱"]
    end

    subgraph TICK["③ 定时扫描 tick job 固定60s"]
        F --> S["run_due_schedules 绝不外抛"]
        S --> T["scan_schedules enabled 行<br/>Python 算到期<br/>last_run_at+interval≤now"]
        T -->|到期| U["start_scan 与手动 POST /api/scans 同入口<br/>前置校验→建 scans 行 pending→提前 commit"]
        U --> V["submit_task<br/>kind=alarm_scan dedup=账号"]
        U -->|ConflictError 在飞| W2["last_status=skipped_in_flight"]
        U -->|前置缺失等| W3["last_status=error+last_error"]
        U -->|成功| W1["last_status=triggered"]
        T --> W["无论结果 last_run_at=now<br/>防 tick 重试风暴"]
    end

    subgraph WORKER["④ task_runner 后台线程 分钟级"]
        V --> X["_run_scan 纯本地 SQL 不调云API<br/>cloud_resources active 行<br/>NOT EXISTS 规则关联 + profile 过滤"]
        X --> Y["写 scan_findings 固化结果<br/>scans.status=success + 统计列"]
    end

    subgraph HOT["⑤ 配置热更 请求线程"]
        P1["PUT /api/scheduler/settings"] --> P2["service commit 后<br/>apply_email_poll_settings<br/>reschedule/pause/补注册 即时生效"]
        P3["POST-PUT /api/scan-schedules"] --> P4["只写库行<br/>下一拍 tick 自然生效"]
    end
```
