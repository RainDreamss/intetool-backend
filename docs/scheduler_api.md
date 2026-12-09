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
