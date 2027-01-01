# app/__init__.py
import os
import logging,uuid,time
# 注意：不要在 app 包顶层绑定 `config` 这个名字 —— 本包存在 app/config/ 子包，
# 一旦 app.config.permissions 等被导入（如 auth_service），Python 会把 app 包的
# `config` 属性重绑为该子包模块（曾导致同进程第二次 create_app 崩溃）。
from config import build_flask_config
from flask import Flask,request,g
from flask_sqlalchemy import SQLAlchemy

from app.utils.logger import _setup_logging
from app.utils.error_handler import register_global_error_handler
from app.utils.logger import get_real_ip_from_request

import importlib
from pathlib import Path

# from flask_migrate import Migrate
# ...
# migrate = Migrate(app, db)

db = SQLAlchemy()

def create_app(config_name=None):
    app = Flask(__name__)
    # 配置唯一入口：settings.py 声明配置项（env > .env > 默认值），
    # config.build_flask_config 解析密钥（缺失时自动生成并持久化，
    # 外部 MySQL 形态缺 DATA_ENCRYPTION_KEY 则拒绝启动）并产出本 dict
    app.config.from_mapping(build_flask_config(config_name))

    # 初始化阿里云地域数据（在 app 创建后立即初始化）
    app.config['Aliyun_Regions'] = []

    # 初始化依赖路径
    for DIR in ['LOG_DIR','DATA_DIR','DOWNLOAD_DIR']:
        os.makedirs(app.config[DIR], exist_ok=True)
        print(f" * App Bootstrap: Initialized directory: {app.config[DIR]}")
        
    # 先初始化日志模块
    _setup_logging(app)
    register_global_error_handler(app)

    @app.before_request
    def before_request():
        g.start_time = time.time()
        g.trace_id = request.headers.get("X-Trace-ID") or str(uuid.uuid4()).replace("-", "")[:12]
        # 如果你有认证系统，在此处设置 g.user_id
        # g.user_id = get_current_user_id()  # 你的逻辑

    @app.after_request
    def log_request(response):
        if request.path in ["/health"]:
            return response
        
        duration_ms = round((time.time() - g.start_time) * 1000, 2) if hasattr(g, 'start_time') else 0

        log_extra = {
            "trace_id": getattr(g, "trace_id", "-"),
            "method": request.method,
            "url": request.url,
            "status_code": response.status_code,
            "client_ip": get_real_ip_from_request(),  # 或复用 utils 函数
            "user_id": getattr(g, "user_id", None),
            "duration_ms": duration_ms,
            "user_agent": (request.headers.get("User-Agent") or "")[:100],
        }

        logger = logging.getLogger("app.request")
        # logger.info(
        #     f"{request.method} {request.url} → {response.status_code}",
        #     extra=log_extra
        # )
        logger.info("Request completed", extra=log_extra)
        return response

    bootstrap_logger = logging.getLogger("app.bootstrap")

    # 初始化数据库
    db.init_app(app)
    bootstrap_logger = logging.getLogger("app.bootstrap")

    with app.app_context():
        # 自动加载所有模型模块
        models_dir = os.path.join(os.path.dirname(__file__), "models")
        mod_name_list = []
        for filename in os.listdir(models_dir):
            if filename.endswith('.py') and filename != '__init__.py':
                mod_name = f'app.models.{filename[:-3]}'
                try:
                    importlib.import_module(mod_name)
                    mod_name_list.append(mod_name)
                except Exception as e:
                    bootstrap_logger.error(f"Failed to load {mod_name}: {e}", exc_info=True)
        # bootstrap_logger.info(f"Model module loaded: {mod_name_list}")
        print(f"Model module loaded: {mod_name_list}")

        # 创建数据库表
        db.create_all()
        table_names = list(db.metadata.tables.keys())
        if table_names:
            bootstrap_logger.debug(f"initialized database tables: {table_names}")
        else:
            # bootstrap_logger.debug("No database tables found to initialize")
            print(" * App Bootstrap: No database tables found to initialize")

        # 确保 admin 用户存在
        from app.dao.user_dao import UserDAO
        admin_username = app.config["ADMIN_BOOTSTRAP_USERNAME"]
        admin_user = UserDAO.get_user_by_username(admin_username)
        if not admin_user:
            from app.utils.funcs import generate_password
            temp_password = generate_password(
                length=app.config["ADMIN_BOOTSTRAP_PASSWORD_LENGTH"],
                with_special=app.config["ADMIN_BOOTSTRAP_PASSWORD_WITH_SPECIAL"],
            )
            try:
                UserDAO.create_user(
                    username=admin_username,
                    password=temp_password,
                    usernick=app.config["ADMIN_BOOTSTRAP_NICKNAME"],
                    email=app.config["ADMIN_BOOTSTRAP_EMAIL"],
                    role='admin'
                )
                # 必须显式 commit：UserDAO.create_user 的 docstring 约定
                # 「仅添加到 session，不 commit，调用方需处理 commit/rollback」。
                # 缺少这一行时，with app.app_context() 退出会触发 session.remove()
                # 并回滚未提交事务 —— 结果是控制台照常打印「Admin user initialized」
                # 和临时密码，但该用户实际并不存在，全新部署后无法登录，
                # 且已打印的密码成为一个无效但看起来真实的凭据。
                db.session.commit()
                bootstrap_logger.debug("Admin user created successfully")
                print(f" * App Bootstrap: Admin user initialized. TEMP PASSWORD FOR ADMIN: {temp_password}. Please change it immediately.")
            except Exception as e:
                # 回滚，避免脏 session 影响后续启动流程（如蓝图注册、地域数据初始化）
                db.session.rollback()
                bootstrap_logger.error("Failed to create admin user", exc_info=True)
        else:
            # bootstrap_logger.debug("Admin user already exists")
            print(" * App Bootstrap: Admin user already exists")

    # 注册蓝图
    routes_dir = Path(__file__).parent / "routes"
    routes_lits = []
    for file in routes_dir.glob("*.py"):
        if file.name.startswith("_") or file.name == "base.py":
            continue
        module_name = f"app.routes.{file.stem}"
        try:
            mod = __import__(module_name, fromlist=['bp'])
            if hasattr(mod, 'bp'):
                app.register_blueprint(mod.bp)
                routes_lits.append(module_name)
                print(f" * App Bootstrap: Registered blueprints: {module_name}")
        except Exception as e:
            bootstrap_logger.error(f"Failed to load route {module_name}: {e}", exc_info=True)
    # bootstrap_logger.debug(f"Registered blueprints from: {routes_lits}")
    print(f" * App Bootstrap: Registered blueprints from: {routes_lits}")

    # === 初始化阿里云地域数据 ===
    # 实时优先（取第一个 aliyun 账号），无账号/拉取失败用内置静态兜底数据；
    # 运行期新建账号后接口读取时自动升级为实时数据，无需重启。
    # 详见 app/utils/aliyun_regions.py。
    try:
        from app.utils.aliyun_regions import init_aliyun_regions
        init_aliyun_regions(app)
    except Exception as e:
        bootstrap_logger.error(f"Failed to initialize Aliyun regions data: {e}", exc_info=True)
        print(f" * App Bootstrap: Error - Failed to initialize Aliyun regions: {e}")

    # === 后台任务崩溃恢复 ===
    # 把上次进程重启遗留的 pending/running 任务标记为 failed（单 worker 部署下安全）。
    # 任务实体经 task_runner.register_task_entity 注册，详见 app/utils/task_runner.py。
    try:
        from app.utils.task_runner import recover_stale_tasks
        recover_stale_tasks(app)
    except Exception as e:
        bootstrap_logger.error(f"Failed to recover stale background tasks: {e}", exc_info=True)
        print(f" * App Bootstrap: Error - Failed to recover stale background tasks: {e}")

    # === 告警扫描 Namespace↔资源类型映射种子（幂等灌入，不覆盖用户改动）===
    try:
        from app.services.alarm_scan_service import AlarmScanService
        AlarmScanService.seed_ns_type_map(app)
    except Exception as e:
        bootstrap_logger.error(f"Failed to seed alarm ns-type map: {e}", exc_info=True)
        print(f" * App Bootstrap: Error - Failed to seed alarm ns-type map: {e}")

    # === 进程内调度器（APScheduler：邮件轮询 / 定时扫描触发等常驻周期任务）===
    # 唯一收口；内部已按 SCHEDULER_ENABLED 与 APP_PROFILE=test 门禁
    # （测试进程不启动，不拉线程连真实 IMAP/云 API），详见 app/utils/scheduler.py。
    try:
        from app.utils.scheduler import init_scheduler
        if init_scheduler(app):
            from app.utils.scheduler import register_email_poll_job, register_scan_tick_job
            register_email_poll_job(app)
            register_scan_tick_job(app)
    except Exception as e:
        bootstrap_logger.error(f"Failed to initialize scheduler: {e}", exc_info=True)
        print(f" * App Bootstrap: Error - Failed to initialize scheduler: {e}")

    return app

# 多线程异常钩子
# def thread_exception_hook(args):
#     logger.critical("线程异常未捕获", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
# 注册线程异常钩子
# threading.excepthook = thread_exception_hook
# 异步任务异常处理
# def loop_exception_handler(loop, context):
#     logger.critical("异步任务异常", exc_info=context.get('exception'))
# loop = asyncio.get_event_loop()
# loop.set_exception_handler(loop_exception_handler)

