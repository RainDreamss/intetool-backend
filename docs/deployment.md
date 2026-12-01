# 部署与运维

> 本文记录原生产部署方式（**systemd + nginx**），作为自行部署的参考；容器化未落地（`docker-compose.yaml` 为空文件）。快速开始见 [`../README.md`](../README.md)。

---

## 一、部署形态

```
浏览器 ──> nginx (:80, 前端静态 + 反向代理)
              │
              └──> InteTool Flask 后端 (:5000, systemd 服务 intetool.service)
                        ├── MySQL / SQLite（业务库 InteTool；曾规划 EmailForwarder 库）
                        ├── OP 资产系统 MySQL（op_system 模块直连只读查询）
                        ├── Consul（配置热加载）
                        └── 多云厂商 API（经 cloudinstancehandler，AK/SK 来自 cloud_account 表）
```

- 部署主机：内网 `<原生产内网IP>`；后端 5000 端口，前端 80 端口，统一由 nginx 代理。
- 生产日志目录 `/var/log/InteTool`，下载目录 `/data/InteTool/download`。
- systemd 单元文件在 `script/intetool.service`。

---

## 二、启动模式

* **`defaults` / `development`**：使用 sqlite3 数据库，并自动创建数据库和表到项目根目录 `database/`，不需要手动操作。本地测试入口 `run.py`：

  ```bash
  # 依赖安装在工作区共享 venv（~/workspace/.venv），系统 python3 无依赖
  ~/workspace/.venv/bin/python run.py
  ```

* **`production`**：需要手动创建数据库和表，并在环境变量中设置以下键值，长期使用时写入 `~/.bashrc`：

  ```bash
  export MYSQL_HOST=your_host
  export MYSQL_PORT=3306
  export MYSQL_USER=your_user
  export MYSQL_PASSWORD=your_password
  ```

  切换逻辑：`config.py::build_db_uri` 以 `MYSQL_PASSWORD` 是否设置为准（设置即 MySQL，否则 SQLite）；`FLASK_CONFIG` 环境变量选择 `development` / `production`。

* 虽然程序会自动判断创建依赖目录，但仍然建议手动创建和授权，注意授权对象为实际 flask 项目启动用户：

  ```bash
  mkdir /var/log/InteTool
  mkdir /data/InteTool/download
  chown -R www-data:www-data /var/log/InteTool
  chown -R www-data:www-data /data/InteTool
  ```

---

## 三、数据库初始化（production 模式）

`mysql -uxxx -pxxx`：

```sql
CREATE DATABASE InteTool CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE EmailForwarder CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
GRANT ALL PRIVILEGES ON InteTool.* TO 'admin'@'%';
GRANT ALL PRIVILEGES ON EmailForwarder.* TO 'admin'@'%';
FLUSH PRIVILEGES;
```

> `EmailForwarder` 库为早期规划，当前 `config.py` 中该 bind 已注释、模型统一落 `InteTool` 库，仅生产库存量保留。

---

## 四、生产注意事项

1. 生产 `SECRET_KEY` 与数据库口令通过环境变量注入，代码库中出现的默认值仅用于本地开发，部署时必须覆盖。
2. 首次启动会自动创建 `admin` 用户并在控制台打印 12 位随机临时密码，**需立即登录修改**。
3. 多云调用依赖自研包 `cloudinstancehandler`（安装方式见 [`architecture.md`](architecture.md#41-cloudinstancehandler多云-sdk-集成包自研)），生产机需单独安装。
4. 依赖清单尚未固化为 `requirements.txt`。本地共享 venv 观察到的可用版本组合（2026-11，仅供搭建参考，生产以服务器现状为准）：
   Flask 3.1.2 / Flask-SQLAlchemy 3.1.1 / Flask-Caching 2.3.1 / pydantic 2.12.4 / PyJWT 2.10.1 / PyMySQL 1.1.2 / paramiko 4.0.0 / python-consul 1.1.0 / cryptography 44.0.3 / email-validator 2.3.0，另加 `crazy-cloud-instance-handler`（各云厂商 SDK 按需安装）。

---

## 五、本机测试服务（systemd，2026-11-25 gunicorn 化）

本机（WSL Ubuntu）已安装 `script/intetool.service`（gunicorn 生产同构入口：`--workers 1 --threads 8 --timeout 120 run:app`，`User=crazy`、共享 venv）：

```bash
sudo systemctl start intetool      # 测试时启动（Wants=mysql.service 连带拉起 mysql 测试库）
curl http://127.0.0.1:5000/health  # 验证（返回统一响应外壳即正常）
sudo systemctl stop intetool       # 测试完停止（PartOf 耦合连带停 mysql）
```

- **未 enable，不随开机自启**（约定：仅测试时手动 start）。
- **mysql 同起同停**：起靠 unit 的 `Wants/After=mysql.service`；停靠 mysql 侧 drop-in `PartOf=intetool.service`（`script/mysql-intetool-coupling.conf`，安装到 `/etc/systemd/system/mysql.service.d/`，安装命令见该文件头）。前提：mysql 为本服务专用测试库，若另有独立用途请移除 drop-in。
- gunicorn **无热重载**：日常开发用 `python run.py` / flask --reload；本服务用于联调与生产同构验证。`--timeout 120` 防带宽查询超默认 30s 被杀 worker。
- 监听 `0.0.0.0:5000`，局域网可访问；gunicorn 不暴露 werkzeug 调试器（比 flask --debug 暴露面小）。
- 后端当前仍走 SQLite（未注入 MYSQL_*）；mysql 被拉起但空转，介意内存可在切库前注释 Wants（见 TODO）。
- 2026-11-25 验证通过：起服连带 mysql active、/health 与地域接口正常；停服连带 mysql inactive。
