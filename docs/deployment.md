# 部署与运维

> 配置项清单与说明见 [`.env.example`](../.env.example)（唯一声明处 `settings.py`，取值优先级 进程 env > `.env` > 代码默认值）。快速开始见 [`../README.md`](../README.md)；前端部署见 [前端 deployment.md](https://github.com/RainDreamss/intetool-front/blob/main/docs/deployment.md)。

---

## 一、部署形态与共识

本文覆盖三种部署形态，三者的配置来自同一套 `.env` 机制：

| 形态 | 用途 | 状态 | 章节 |
|---|---|---|---|
| 本机测试部署 | WSL 上 systemd 托管 gunicorn（生产同构入口），联调与回归 | 已在用 | 第二节 |
| 单机部署 | 一台机器 nginx + gunicorn + MySQL，不依赖 docker | 正式支持（提供用户选择） | 第三、四节 |
| 容器部署 | CI 构建镜像推阿里云 ACR，部署端 compose 起服务 | 重点方向，规划中（`docker-compose.yaml` 为空文件） | 第五节 |

配置入口（三形态通用）：

- 配置项统一在 `settings.py` 声明（pydantic-settings），取值优先级 **进程环境变量 > `.env` 文件 > 代码默认值**
- systemd 形态经 unit 的 `EnvironmentFile=` 注入 `.env`；容器形态经 compose 的 `environment` / `env_file`；手跑经 `set -a; source .env`
- `APP_PROFILE` 选择形态：`test`（本机测试，DEBUG 开）/ `standalone`（单机）/ `container`（容器）；旧值 `FLASK_CONFIG=development|production` 仍可识别（过渡兼容）
- 密钥（`SECRET_KEY` / `DATA_ENCRYPTION_KEY`）**没有代码默认值**：SQLite 形态下缺失时自动生成并持久化到 `database/.secret_keys`（备份/迁移 `database/` 目录时必须一并带走）；`DB_BACKEND=mysql` 下缺 `DATA_ENCRYPTION_KEY` 会拒绝启动——它加密库内数据，必须与密文同生命周期，显式注入是唯一安全方式

---

## 二、本机测试部署（systemd）

unit 文件为 `script/intetool.service`，gunicorn 生产同构入口（`--workers 1 --threads 8 --timeout 120 run:app`）。改 unit 的流程：改 `script/intetool.service` → `sudo cp` 到 `/etc/systemd/system/` → `sudo systemctl daemon-reload` → `sudo systemctl restart intetool`。

```bash
sudo systemctl start intetool      # 测试时启动（Wants=mysql.service 连带拉起 mysql 测试库）
curl http://127.0.0.1:5000/health  # 验证（返回统一响应外壳即正常）
sudo systemctl stop intetool       # 停止（PartOf 耦合连带停 mysql）；共同开发期服务常驻，stop 仅由维护者统一操作
```

- **未 enable，不随开机自启**（约定：需要时手动 start / restart；多人或多 agent 共同开发期服务保持常驻，各会话不 stop，停止由维护者统一操作，避免误停他人正在使用的共享服务）
- 监听地址来自统一配置：unit 内 `--bind "${SERVER_HOST}:${SERVER_PORT}"`，`Environment=` 提供默认值 `0.0.0.0:5000`，`.env` 中的值优先。局域网可访问；gunicorn 不暴露 werkzeug 调试器
- **mysql 同起同停**：起靠 unit 的 `Wants/After=mysql.service`；停靠 mysql 侧 drop-in `PartOf=intetool.service`（`script/mysql-intetool-coupling.conf`，安装命令见该文件头）。前提：mysql 为本服务专用测试库，若另有独立用途请移除 drop-in
- gunicorn **无热重载**：日常开发用 `python run.py`；本服务用于联调与生产同构验证。`--timeout 120` 防带宽查询超默认 30s 被杀 worker
- 数据库当前为 `DB_BACKEND=sqlite`；MySQL 账密已记录在 `.env`，建库授权后改开关即可切换（见第三节）

---

## 三、配置与数据库

### 启动入口

| 入口 | 场景 | 说明 |
|---|---|---|
| `python run.py` | 开发 | werkzeug 内置服务器；host / port / debug 全部读统一配置（`SERVER_HOST` / `SERVER_PORT` / `APP_PROFILE`）；自动建 SQLite 库表并初始化 admin（临时密码打印到控制台） |
| gunicorn（systemd） | 测试 / 单机 | 见第二节，打 `run:app` 模块级 app |
| gunicorn（容器） | 容器 | 见第五节 |

### 数据库切换（DB_BACKEND 显式开关）

- `sqlite`（默认）：库文件在 `DATA_DIR/InteTool.db`（默认 `<项目根>/database/`），零配置，自动建库建表
- `mysql`：先建库并授权，再在 `.env` 设 `DB_BACKEND=mysql` 重启。库名拼为 `{MYSQL_DATABASE_PREFIX}_InteTool`（Linux 下大小写敏感）；`MYSQL_USER` / `MYSQL_PASSWORD` 缺失时启动即失败，不再静默回退 SQLite

  ```sql
  CREATE DATABASE intetool_InteTool CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
  GRANT ALL PRIVILEGES ON intetool_InteTool.* TO '<账号>'@'%';
  FLUSH PRIVILEGES;
  ```

  > `EmailForwarder` 独立库为早期规划，bind 已移除，模型统一落 `InteTool` 库。

### 目录

`LOG_DIR` / `DATA_DIR` / `DOWNLOAD_DIR` 默认为项目根下 `log/`、`database/`、`download/`（启动时自动创建）；单机/容器部署经 `.env` 覆盖为绝对路径。旧生产路径 `/var/log/InteTool`、`/data/InteTool/download` 不再是代码默认值，需要时写进 `.env` 即可，注意授权给实际运行用户。

---

## 四、单机部署（nginx + gunicorn + MySQL）

正式支持的部署形态之一（提供用户选择）；容器化落地后为重点形态，单机长期保留：

```
浏览器 ──> nginx (:80, 前端静态 + 反向代理)
              │
              └──> InteTool Flask 后端 (:5000, gunicorn, systemd 托管)
                        ├── MySQL（业务库 {prefix}_InteTool）
                        ├── OP 资产系统 MySQL（op_system 模块直连只读查询，经 OP_SYSTEM_DB_* 配置）
                        └── 多云厂商 API（经 cloudinstancehandler，AK/SK 来自 cloud_account 表）
```

部署要点：

1. `.env` 设 `APP_PROFILE=standalone`、`DB_BACKEND=mysql`，目录类配置改绝对路径；两把密钥**必须显式生成注入**（生成命令见 `.env.example` 注释）。轮换影响：`SECRET_KEY` 只作废已签发 token；`DATA_ENCRYPTION_KEY` 会使库内既有密文（SSH 密码等）不可解，需先迁移
2. 首次启动自动创建 `admin` 用户并在控制台打印 12 位随机临时密码，**需立即登录修改**
3. 依赖以 `requirements.txt` 为准（`pip install -r requirements.txt`；CID 行为 git 源引用，部署机需能访问 GitHub）；多云调用依赖自研包 `cloudinstancehandler`（见 [architecture.md](architecture.md#41-cloudinstancehandler多云-sdk-集成包自研)）
4. nginx 反代与前端托管配置见 [前端 deployment.md](https://github.com/RainDreamss/intetool-front/blob/main/docs/deployment.md)

---

## 五、容器部署（规划中）

`docker-compose.yaml` 现为空文件。已定方向：GitHub Actions 构建镜像推阿里云 ACR（只用 ACR），部署端（局域网内部机器）`docker compose pull && up -d`。服务划分：`backend`（gunicorn）+ `frontend`（nginx 托管 dist 并反代 `/api`）+ `mysql` + `email-forwarder`；compose 归属本仓库，前端镜像构建见前端仓 deployment.md。

配置经 compose 的 `environment` / `env_file` 注入（与第一、三节同一套机制）；密钥必须显式注入，**不打进镜像**。`DATA_ENCRYPTION_KEY` 与数据库 volume 同生命周期管理：库 volume 保留而密钥丢失 = 密文永久不可解。

---

## 六、部署验证清单

服务起来后按序确认：

1. `curl http://<host>:5000/health` 返回统一响应外壳（`code: "success"`）
2. 经 nginx 反代后 `curl -i http://<host>/api/me` 返回后端的 401 JSON 而非 nginx 的 404/502（验证 `/api` 前缀未被吃掉）
3. 登录一次并携带 token 调用任一接口，验证密钥链路；随即修改 admin 初始密码
4. 若密钥是自动生成的（启动日志有 `App Bootstrap` 提示）：确认 `database/.secret_keys` 已纳入备份策略
