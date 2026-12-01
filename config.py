# config.py
import os
from urllib.parse import quote_plus  # 防止密码含特殊字符

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# OP系统数据库配置(临时模块) #
# 2026-11-18 git 重建净化：原前公司环境默认值（内网地址/账号/口令）已移除；
# 如需启用 op_system 模块，请通过 OP_SYSTEM_DB_* 环境变量注入（模块保留，方向为优化改进；2026-11-24 定位变更）。
OP_SYSTEM_DB_HOST = os.getenv("OP_SYSTEM_DB_HOST", "localhost")
OP_SYSTEM_DB_PORT = int(os.getenv("OP_SYSTEM_DB_PORT", "3306"))
OP_SYSTEM_DB_USER = os.getenv("OP_SYSTEM_DB_USER", "")
OP_SYSTEM_DB_PASS = os.getenv("OP_SYSTEM_DB_PASS", "")
OP_SYSTEM_DB_NAME = os.getenv("OP_SYSTEM_DB_NAME", "")

OP_SYSTEM_DB_URI = (
    f"mysql+pymysql://{OP_SYSTEM_DB_USER}:{quote_plus(OP_SYSTEM_DB_PASS)}"
    f"@{OP_SYSTEM_DB_HOST}:{OP_SYSTEM_DB_PORT}/{OP_SYSTEM_DB_NAME}"
    "?charset=latin1"
)
#############################

def build_db_uri(db_name: str) -> str:
    """
    根据环境变量自动选择 SQLite 或 MySQL。
    切换方式：
      - 默认：SQLite（当 MYSQL_PASSWORD 未设置或为空）
      - 启用 MySQL：设置 MYSQL_PASSWORD（即使为空字符串也视为启用）
    """
    # 从环境变量读取 MySQL 配置
    mysql_host = os.getenv('MYSQL_HOST', 'localhost')
    mysql_port = os.getenv('MYSQL_PORT', '3306')
    mysql_user = os.getenv('MYSQL_USER', 'admin')
    mysql_password = os.getenv('MYSQL_PASSWORD')  # 可为 None
    mysql_prefix = os.getenv('MYSQL_DATABASE_PREFIX', 'intetool')

    if mysql_password:
        pwd = quote_plus(mysql_password or '')  # 安全处理 None 或空密码
        return (
            f"mysql+pymysql://{mysql_user}:{pwd}@{mysql_host}:{mysql_port}/"
            f"{mysql_prefix}_{db_name}?charset=utf8mb4"
        )
    else:
        # 使用 SQLite
        db_path = os.path.join(BASE_DIR, 'database', f'{db_name}.db')
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        return f"sqlite:///{db_path}"

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'SDOn1lSKw1CrazyOkkSDRainDream18SdpD'
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    LOG_DIR = os.path.join(BASE_DIR, 'log')
    DATA_DIR = os.path.join(BASE_DIR, 'database')
    DOWNLOAD_DIR = os.path.join(BASE_DIR, 'download')

    # 是否开启调试日志，与DEBUG标志位为或关系，只有两者为False时才关闭
    ENABLE_DEBUG_LOG = os.getenv('ENABLE_DEBUG_LOG', 'True').lower() in ('1', 'true', 'yes')
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 3600,
        'echo': False
    }

    SQLALCHEMY_BINDS = {
        "InteTool": build_db_uri("InteTool"),
        # "EmailForwarder": build_db_uri("EmailForwarder")
    }

    # 主数据库（可选，通常指向其中一个 bind）
    SQLALCHEMY_DATABASE_URI = SQLALCHEMY_BINDS["InteTool"]    

class DevelopmentConfig(Config):
    DEBUG = True

class ProductionConfig(Config):
    DEBUG = False
    LOG_DIR = "/var/log/InteTool"
    DOWNLOAD_DIR = "/data/InteTool/download"

config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig
}

# # 获取项目所在目录

# # 自动锚定各模块数据存储路径
# LOG_DIR = os.path.join(BASE_DIR, 'log')
# DATA_DIR = os.path.join(BASE_DIR, 'database')
# DOWNLOAD_DIR = os.path.join(BASE_DIR, 'download')

# # 配置数据库路径
# InteTool_DB_PATH = os.path.join(DATA_DIR, 'InteTool.db')
# EmailForwarder_DB_PATH = os.path.join(DATA_DIR, 'EmailForwarder.db')
