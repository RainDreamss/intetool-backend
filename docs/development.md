# 开发约定

> 本文是新增模块与日常改动的 SOP，也是开发约定的权威来源；架构背景见 [`architecture.md`](architecture.md)。

---

## 一、新增业务模块（五层 SOP）

按以下顺序创建五层文件（以 `foo` 为例）：

1. `app/models/foo.py` —— 定义 ORM 模型；重启即自动建表（`db.create_all()`）。
2. `app/dao/foo_dao.py` —— 封装 CRUD；只操作 session 不 commit。
3. `app/schemas/foo_schema.py` —— Pydantic 请求/响应模型。
4. `app/services/foo_service.py` —— 业务逻辑；失败时 raise `app/exceptions.py` 中的业务异常。
5. `app/routes/foo.py` —— 定义 `bp = Blueprint(...)`（保存即被自动注册），视图函数内：
   - schemas 校验入参；
   - 鉴权/角色装饰器；
   - 调 service；
   - `api_response*` 组装统一响应；写操作加 `@with_transaction`。
6. 文档收尾：
   - 在 `docs/` 补一份 `foo_api.md`，并把速查表条目更新进 `docs/README.md`；
   - 本次新增作为一次独立 commit 提交，body 写明这个模块对外暴露了什么、与既有模块的差异；
   - 在 `tests/` 补接口冒烟测试（参照 `tests/test_auth.py` 的模式）。

---

## 二、编码红线（违反即需返工）

- 校验逻辑不进 service；权限判断不进 service（都在 routes + schemas）。
- 错误处理走异常体系 + 全局错误处理器，路由层不要手写 try/except 返回错误 JSON。
- 出参必须走统一响应外壳，敏感字段（密码/AK/SK/SSH 密码）绝不回显。
- 多云厂商字段差异在 service 层归一化，对前端保持统一契约（历史教训见 [`cloud_monitor_refactor.md`](cloud_monitor_refactor.md)）。
- DAO 不 commit；事务边界由 `@with_transaction` 或路由层显式控制。
- 时间契约：库内存 naive UTC（列类型等同 MySQL DATETIME，禁用 TIMESTAMP——其会话时区隐转与 SQLite 行为分叉）；对外一律输出带 `+00:00` 偏移的 ISO 8601 或 `null`。序列化收口 `app/utils/time_util.py`：Pydantic 响应模型用 `UTCDatetime` / `OptionalUTCDatetime`（common_schema），DAO 手工序列化用 `to_iso_utc`，禁止裸 `.isoformat()`；用户提交的带时区时间写库前经 `to_naive_utc` 归一化。
- 响应序列化一律 `model_dump(mode="json")`（python 模式泄漏 datetime，被 jsonify 渲染成 RFC 1123）；**入参侧** dump（构造写库数据，如 `request.model_dump()`）保持 python 模式。

---

## 三、改动对外契约时

1. 同步更新 `docs/README.md` 速查表与对应 `*_api.md`。
2. 变更以 commit 承载，subject 一行讲清结论；**破坏性变更**在 subject 加 `[重要]`，body 写明涉及接口、字段前后对照与前端迁移动作。
3. 破坏性变更同步通知前端后再上线，对外公告同步至 [`../CHANGELOG.md`](../CHANGELOG.md)。

---

## 四、测试

- 测试体系与隔离约定见 [`../tests/README.md`](../tests/README.md)。
- 运行（使用工作区共享 venv，系统 python3 无依赖）：

  ```bash
  cd intetool-backend
  ~/workspace/.venv/bin/python -m pytest              # 全部（集成层无凭证自动 skip）
  ~/workspace/.venv/bin/python -m pytest -m "not integration"
  ```

- 红线：测试**严禁**连接生产 MySQL / OP 老库 / 真实云 API；一律走 `conftest.py` 的隔离 fixture（env 注入：临时 SQLite + 临时目录 + 测试密钥，优先级高于 `.env`，本机配置不渗入）。
