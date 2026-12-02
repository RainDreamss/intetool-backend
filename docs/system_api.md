# 🩺 系统接口 API 文档（健康检查）

> 对应模块 `app/routes/health.py`（蓝图名 `health`，无 URL 前缀）。
> **Base URL**: `http://<host>:5000`
> **认证方式**: `/health` 公开，无需鉴权

---

## 1. 健康检查

- **URL**: `/health`
- **Method**: `GET`
- **权限**: 🔓 公开
- **参数**: 无
- **用途**: 负载均衡 / 容器编排（如 systemd、k8s liveness）探活；该路径**不记录访问日志**（避免探活刷屏）

**Response**:

```json
{
  "code": "success",
  "message": "Check health success",
  "data": null,
  "trace_id": "..."
}
```

HTTP 200 即视为服务存活（进程可响应请求）。

---

## 2. 示例

```bash
curl http://<host>:5000/health
```

---

## 3. 备注

- 原 `GET /consul/reloadconf`（从 Consul 热加载调试日志开关）已随 Consul 下线删除：配置统一由 `.env` / 环境变量承载（配置项清单见 [`.env.example`](../.env.example)，声明处 `settings.py`），`ENABLE_DEBUG_LOG` 改动需重启服务生效。
