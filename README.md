# InteTool · 多云运维工具系统

InteTool 是一套**面向多云环境的内网云运维工具系统**（Web 工具集）：Flask 单一后端 + 多个相对独立的业务模块，统一鉴权、统一响应结构、统一异常处理；多云调用底层依赖自研 SDK 集成包 [CloudInstanceHandler](https://github.com/RainReam233/CloudInstanceHandler)（阿里云 / 华为云 / 火山云 / 腾讯云）。

> 本仓库源自作者前公司的生产代码副本，现转入个人维护。部署形态见 [`docs/deployment.md`](docs/deployment.md)。

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

## 特性

- **多云工具 Web 化**：云账号（AK/SK）管理、RAM 子用户批量查询、IP 定位与 EIP 实例查询、共享带宽包 / EIP 带宽排行
- **旧资产系统查询增强**：OP 资产系统多维查询（主机名/公网 IP/序列号/IPv6/用途/节点）、批量 ping 拨测、DNS 解析检查（桥接老资产系统的查询模块，过渡期保留并优化）
- **周边运维工具**：远程主机 SSH 凭证管理与批量 `/etc/hosts` 增删查、邮件转发/屏蔽规则管理、运维组管理
- **工程化基座**：JWT 鉴权与四级角色体系（admin > oper > user > guest）、统一响应外壳与错误码、异常体系 + 全局错误处理、审计日志、事务装饰器

## 技术栈

| 类别 | 选型 |
|------|------|
| 语言 / 框架 | Python 3 + Flask（应用工厂模式） |
| ORM | Flask-SQLAlchemy（`SQLALCHEMY_BINDS` 多库绑定） |
| 参数/响应校验 | Pydantic（schemas 层） |
| 认证 | JWT（HS256，有效期 24h） |
| 数据库 | SQLite（默认，自动建库建表）/ MySQL（`.env` 中 `DB_BACKEND=mysql` 显式切换） |
| 配置 | pydantic-settings：统一入口 `.env`（模板 `.env.example`），取值优先级 env > .env > 默认值 |
| 多云调用 | 自研包 `cloudinstancehandler` |

## 快速开始（本地开发）

依赖安装在工作区共享 venv（`~/workspace/.venv`），系统 python3 无依赖：

```bash
cp .env.example .env                       # 可选：不建也能跑（本机形态密钥自动生成），配置项说明见模板
~/workspace/.venv/bin/python run.py        # 自动建 SQLite 库表、初始化 admin（临时密码打印到控制台）
~/workspace/.venv/bin/python -m pytest     # 运行测试（隔离临时库，不触碰 database/，见 tests/README.md）
```

部署形态（本机测试 systemd / 单机 nginx + gunicorn / 容器化）与数据库配置见 [`docs/deployment.md`](docs/deployment.md)。

## 项目结构

```
intetool-backend/
├── run.py               # 本地测试启动入口（生产用 script/intetool.service）
├── settings.py          # 配置项唯一声明处（pydantic-settings：env > .env > 默认值）
├── config.py            # settings → Flask config 桥接、数据库 URI 拼装
├── pytest.ini           # pytest 配置
├── app/                 # Flask 应用本体：routes / schemas / services / dao / models 五层 + utils
├── docs/                # 接口文档 + 架构/部署/开发文档（索引：docs/README.md）
├── tests/               # pytest 测试（策略见 tests/README.md）
├── script/              # 部署物料与运维脚本（systemd 单元、邮件告警收集分发脚本）
└── database/            # 开发模式 SQLite 落盘目录（运行时生成，gitignore）
```

分层架构、启动流程与横切机制详见 [`docs/architecture.md`](docs/architecture.md)。

## 模块清单（已启用）

| 模块 | 路由前缀 | 功能 |
|------|----------|------|
| auth | `/api/auth` | 登录认证、Token |
| user | `/api` | 用户/资料/密码 CRUD |
| cloud_account | `/api/cloud-accounts` | 多云账号（AK/SK）管理 |
| cloud_tool | `/api/cloud-tools` | 地域列表、RAM 子用户批量查询、IP 定位与实例查询 |
| cloud_monitor | `/api/cloud-monitor` | 共享带宽包 / EIP 带宽排行 |
| oper_group | `/api/oper-groups` | 运维组管理 |
| remote_host | `/api/remotehosts` | SSH 凭证管理 + 远程 `/etc/hosts` 批量增删查 |
| email_forwarder | `/api` | 邮箱、转发/屏蔽规则、通知机器人管理 |
| op_system | `/api/op-system` | 旧 OP 资产系统查询、ping/DNS 拨测（过渡期保留，最终由个人资产管理系统取代） |
| system（health.py） | `/` | `/health` 健康检查 |

各模块接口明细与全量速查表见 [`docs/README.md`](docs/README.md)。

## 文档导航

| 文档 | 内容 |
|------|------|
| [`docs/README.md`](docs/README.md) | API 文档索引、全量接口速查表、通用约定（响应外壳/错误码/分页/鉴权） |
| [`docs/architecture.md`](docs/architecture.md) | 分层架构、应用启动流程、横切机制、外部依赖、目录详解 |
| [`docs/deployment.md`](docs/deployment.md) | 部署形态、启动模式、数据库初始化、生产注意事项 |
| [`docs/development.md`](docs/development.md) | 开发约定：新增模块五层 SOP、编码红线、契约变更流程、测试 |
| [`tests/README.md`](tests/README.md) | 测试三层策略与隔离约定 |
| [`CHANGELOG.md`](CHANGELOG.md) | 变更日志（含前端对接公告 / 破坏性变更） |

## 变更日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

本项目基于 Apache License 2.0 开源，详见 [LICENSE](LICENSE)。
