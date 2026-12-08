# 架构说明

> 本文自顶层 [`README.md`](../README.md) 拆分而来，覆盖分层架构、应用启动流程、横切机制、外部依赖与目录结构。
> 接口级文档见 [`docs/README.md`](README.md) 索引下的各 `*_api.md`，本文不重复接口级内容；部署运维见 [`deployment.md`](deployment.md)，开发约定见 [`development.md`](development.md)。

---

## 一、分层架构（核心）

项目严格遵循五层结构，**一个业务模块在每一层都有对应文件**（如 `user` 模块对应 `user.py` × 5）：

```
HTTP 请求
   │
   ▼
routes（app/routes/*.py）        路由层：蓝图 + 视图函数
   │  · 调 schemas 做 Pydantic 请求校验
   │  · 做 JWT 鉴权 / 角色判断（@require_auth / @require_role 等装饰器）
   │  · 组装统一响应（api_response*）
   ▼
schemas（app/schemas/*.py）      校验层：Pydantic 模型，定义请求/响应数据契约
   │
   ▼
services（app/services/*.py）    业务层：核心业务逻辑、编排 DAO 与外部调用、
   │                              抛业务异常（app/exceptions.py）
   ▼
dao（app/dao/*.py）              数据访问层：只做 CRUD 封装，不含业务判断；
   │                              约定「只加 session 不 commit，由上层提交」
   ▼
models（app/models/*.py）        模型层：flask_sqlalchemy Model 定义（ORM 表）
```

**关键分层约定：**

- 校验逻辑（Pydantic）在 schemas 层，路由层调用校验；**不要把校验写在 service 里**（这是 `cloud_monitor_service.py` 旧版被重构的原因，见 [`cloud_monitor_refactor.md`](cloud_monitor_refactor.md)）。
- 权限校验统一放**路由层**（装饰器），service 层不再重复判权限。
- DAO 层方法只操作 session，事务提交/回滚交由上层：写接口用 `@with_transaction` 装饰器（`app/utils/transaction.py`）自动 commit / rollback。
- 多云差异（阿里云/华为云字段名不同等）在 service 层**归一化**后再出参，对外契约保持统一（参考 [`cloud_monitor_refactor.md`](cloud_monitor_refactor.md) 的字段映射表）。

---

## 二、应用启动流程（app factory）

`app/__init__.py` 的 `create_app()` 按以下顺序完成初始化，理解它对排查"为什么某个模块没生效"很重要：

1. 加载配置（配置项统一声明于 `settings.py`，pydantic-settings 按 进程 env > `.env` > 默认值取值；`APP_PROFILE` 选择 test / standalone / container 形态；密钥缺失时自动生成并持久化到 `database/.secret_keys`，见 `app/utils/keys.py`）。
2. 自动创建 `LOG_DIR` / `DATA_DIR` / `DOWNLOAD_DIR` 三个目录。
3. 初始化日志（`app/utils/logger.py`）并注册**全局错误处理器**（`app/utils/error_handler.py`）。
4. 注册 `before_request` / `after_request` 钩子：为每个请求生成 `g.trace_id`（可由请求头 `X-Trace-ID` 透传）并记录访问日志（method/url/status/ip/耗时）。
5. `db.init_app(app)` 后：
   - **自动 import `app/models/` 下所有模块**（保证模型注册到 metadata）；
   - `db.create_all()` 自动建表；
   - 检查并初始化 `admin` 用户（不存在则生成 12 位随机临时密码打印到控制台，需立即修改）。
6. **自动注册蓝图**：扫描 `app/routes/*.py`，凡模块内定义了 `bp = Blueprint(...)` 即自动注册；以 `_` 开头或名为 `base.py` 的文件跳过。
   → **新增业务模块只需放好文件并定义 `bp`，无需手工注册。** 反之，模块整体停用 = 删掉/注释 `bp` 定义。
7. 阿里云地域缓存：启动时用第一个 aliyun 账号实时拉取，无账号/失败用内置静态兜底（`app/data/aliyun_regions_fallback.json`）；运行期新建账号后接口读取时自动升级为实时数据，无需重启（`app/utils/aliyun_regions.py`）。

---

## 三、横切机制（所有模块共用）

### 3.1 统一响应外壳（`app/utils/api_response.py`）

```json
{ "code": "success", "message": "Success", "data": {}, "trace_id": "5941dff21377" }
```

- 分页接口统一为 `data` 内 `{ items, pagination{page, per_page, total, total_pages} }`（2026-12-07 起全模块一致，含 remotehosts 的 hosts 条目接口；查询/请求体分页参数统一命名 `page` / `per_page`）。
- 完整错误码表见 [`docs/README.md`](README.md#四通用约定)。

### 3.2 异常体系（`app/exceptions.py` + 全局错误处理器）

两大基类，**业务异常带 HTTP 状态码与错误码，service 层直接 raise，路由层不写 try/except**：

- `BusinessLogicError`（基类）→ `ValidationError`(400) / `ConflictError`(409) / `ForbiddenError`(403) / `ResourceNotFoundError`(404) / `AuthenticationError`(401) / `AuthorizationError`(403) / `SSHAuthError`(400)
- `InfrastructureError`（外部依赖故障）→ `SSHConnectionError` / `DatabaseError`（渲染为 503，原始 cause 只进日志不回显，防止泄漏连接串/SQL）

> 错误码统一收敛为 `Validation_Error` 等少数几个，不使用 `Invalid_Request` / `Missing_Params` 这类碎片化命名。

### 3.3 鉴权与角色（`app/services/auth_service.py` + 路由装饰器）

- 登录 `POST /api/auth` 换取 JWT（HS256，有效期 24h）；角色从高到低：`admin > oper > user > guest`。
- 各接口的角色限制以 [`docs/README.md`](README.md#二全量接口速查表已启用) 速查表为准。

### 3.4 审计日志与事务

- 写操作与敏感查询经 `log_user_action`（`app/utils/audit_logger.py`）记录操作人、目标资源与结果。
- `@with_transaction`（`app/utils/transaction.py`）：包裹写接口，异常自动 rollback 并重新抛出给全局错误处理器。

### 3.5 敏感字段不回显

用户密码、云账号 AK/SK、远程主机 SSH 密码在任何响应中**都不返回**。

---

## 四、外部依赖

### 4.1 CloudInstanceHandler（多云 SDK 集成包，自研）

- 仓库：<https://github.com/RainDreamss/CloudInstanceHandler>（本地路径 `../CloudInstanceHandler`，经共享 venv editable 安装；曾以 git submodule 形式挂在本仓库内，现已移除）。
- 覆盖厂商：阿里云（aliyun）、华为云（hwyun）、火山云（volcengine）、腾讯云（tencentcloud），另有 `common` 公共层。
- 在 InteTool 中的典型用法：service 层读取 `cloud_account` 表中的 AK/SK，构造对应厂商客户端（如 `cloudinstancehandler.aliyun.ECS.ECS(access_key=..., secret_key=...)`），多为 **async** 接口（`asyncio.run(...)` 调用）。
- **新增云能力时的工作流**：先在 CloudInstanceHandler 中封装 SDK → InteTool 的 service 层调用 → schemas 层定义统一出参契约。

### 4.2 旧 OP 资产系统 MySQL

- `op_system` 模块通过 `OP_SYSTEM_DB_*` 配置项（`.env`/环境变量，声明于 `settings.py`）直连老库（独立于业务库 bind），做只读查询。
- 该模块是"桥接"性质（老 OP 资产系统即原资产系统）；2026-11-24 定位：过渡期保留并优化改进，最终由自建个人资产管理系统取代（见 TODO）。

---

## 五、目录结构详解

```
intetool-backend/
├── run.py                  # 本地测试启动入口（生产用 script/intetool.service）
├── settings.py             # 配置项唯一声明处（pydantic-settings：env > .env > 默认值）
├── config.py               # settings → Flask config 桥接、业务库/OP 老库 URI 拼装
├── pytest.ini              # pytest 配置（testpaths、integration 标记）
├── docker-compose.yaml     # （空文件，Docker 化尚未落地）
├── app/
│   ├── __init__.py         # create_app 应用工厂（见第二节）
│   ├── exceptions.py       # 异常体系（见 3.2）
│   ├── models/             # ORM 模型（base.py 为公共基类）
│   ├── dao/                # 数据访问层
│   ├── services/           # 业务逻辑层
│   ├── schemas/            # Pydantic 请求/响应契约
│   ├── routes/             # 蓝图路由层（自动注册）
│   ├── utils/              # 横切工具：api_response / error_handler / logger /
│   │                       #   audit_logger / crypto / transaction / ping_util /
│   │                       #   dns_util / hosts_parser / funcs
│   └── config/             # 应用内配置（权限映射等）
├── tests/                  # pytest 测试（三层策略见 tests/README.md）
├── script/                 # 运维脚本：intetool.service(systemd)、EmailForwarder_*.py（邮件告警收集分发，核心）
├── database/               # 开发模式 SQLite 落盘目录（运行时生成，gitignore）
├── log/                    # 开发模式日志目录（运行时生成，gitignore）
├── download/               # 开发模式下载目录（运行时生成，gitignore）
└── docs/                   # 模块接口文档 + 架构参考文档（索引见 docs/README.md）
```

> 注意 `script/` 目录**不属于** Flask 应用代码，是独立脚本与部署物料，修改它们不影响后端服务。
> （原 `modules/` 早期取数脚本目录与 `scripts/` 探索脚本已分别于 2026-11-18 / 2026-11-21 摘除或并入，功能统一由 cloudinstancehandler 提供。）
