# 🩺 系统接口 API 文档（健康检查 / 配置热加载）

> 对应模块 `app/routes/consul.py`（蓝图名 `health`，无 URL 前缀）。
> **Base URL**: `http://<host>:5000`
> **认证方式**: `/health` 公开；`/consul/reloadconf` 需 `Authorization: Bearer <token>` 且角色为 `admin`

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

## 2. Consul 配置热加载（调试日志开关）

- **URL**: `/consul/reloadconf`
- **Method**: `GET`
- **权限**: 🔑 `admin`
- **参数**: 无
- **用途**: 从 Consul KV 读取调试日志开关并热更新到当前进程配置，无需重启服务

**行为**:

1. 读取 Consul KV 键 `config/intetool/log/debug`
2. 值为 `1` / `true` / `yes`（不区分大小写）→ `ENABLE_DEBUG_LOG = true`，其他值 → `false`
3. **降级设计**: Consul 不可达、键不存在或读取异常时，记录 warning 日志并回退默认值 `true`，
   接口**不会**因 Consul 故障而报 5xx

**Response**:

```json
{
  "code": "success",
  "message": "Reload config success",
  "data": { "ENABLE_DEBUG_LOG": true },
  "trace_id": "..."
}
```

**错误**:

| 场景 | HTTP | `code` |
|------|------|--------|
| 未携带 / 无效 Token | 401 | `Missing_Token` / `Invalid_Token` |
| 非 admin 角色 | 403 | `Insufficient_Permissions` |

---

## 3. 示例

```bash
# 探活
curl http://<host>:5000/health

# 热加载调试日志开关（admin）
curl http://<host>:5000/consul/reloadconf \
  -H "Authorization: Bearer <admin_token>"
```

---

## 4. 备注（实现约定）

1. **Consul 连接配置**: 环境变量 `CONSUL_HOST`（默认 `192.0.2.161`）、`CONSUL_PORT`（默认 `8500`）；
   客户端为模块级单例，首次调用时创建。
2. **多进程部署注意**: `ENABLE_DEBUG_LOG` 写在 `current_app.config`（进程内存），
   gunicorn 多 worker 场景下需对每个 worker 都生效 —— 负载均衡会随机分发本请求，
   必要时连续调用多次或改用共享配置中心读取。
3. Consul KV 中键值示例（consul CLI）:
   ```bash
   consul kv put config/intetool/log/debug false
   ```
4. 该模块文件头标注「测试用后续可以删除」，`/consul/reloadconf` 属运维内部接口，不建议暴露给业务前端。
