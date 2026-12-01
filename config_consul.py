# config.py
import os
from urllib.parse import quote_plus
import consul as pyconsul

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 全局缓存 Consul 客户端（避免重复创建）
_consul_client = None

def get_consul_client():
    global _consul_client
    if _consul_client is None:
        # 从环境变量或硬编码获取 Consul 地址
        host = os.getenv('CONSUL_HOST', 'localhost')
        port = int(os.getenv('CONSUL_PORT', '8500'))
        _consul_client = pyconsul.Consul(host=host, port=port)
    return _consul_client

def get_consul_kv(key: str, default=None):
    """从 Consul KV 获取值，若不存在返回 default"""
    try:
        c = get_consul_client()
        index, data = c.kv.get(key)
        if data and data.get('Value'):
            return data['Value'].decode('utf-8')
        return default
    except Exception as e:
        print(f"[WARN] Failed to read Consul KV '{key}': {e}")
        return default

def build_db_uri(db_name: str) -> str:
    # 优先从 Consul KV 读取，其次环境变量，最后默认值
    mysql_host = get_consul_kv('config/intetool/mysql/host') or os.getenv('MYSQL_HOST', 'localhost')
    mysql_port = get_consul_kv('config/intetool/mysql/port') or os.getenv('MYSQL_PORT', '3306')
    mysql_user = get_consul_kv('config/intetool/mysql/user') or os.getenv('MYSQL_USER', 'admin')
    mysql_password = get_consul_kv('config/intetool/mysql/password')  # 可为 None

    if mysql_password:  # 只要 KV 有值（即使空字符串），就启用 MySQL
        pwd = quote_plus(mysql_password or '')
        return (
            f"mysql+pymysql://{mysql_user}:{pwd}@{mysql_host}:{mysql_port}/"
            f"{os.getenv('MYSQL_DATABASE_PREFIX', 'intetool')}_{db_name}?charset=utf8mb4"
        )
    else:
        # 回退到 SQLite
        db_path = os.path.join(BASE_DIR, 'database', f'{db_name}.db')
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        return f"sqlite:///{db_path}"

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'SDOn1lSKw1CrazyOkkSDRainDream18SdpD'

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    LOG_DIR = os.path.join(BASE_DIR, 'log')
    DATA_DIR = os.path.join(BASE_DIR, 'database')
    DOWNLOAD_DIR = os.path.join(BASE_DIR, 'download')

    # 从 Consul KV 读取调试日志开关
    ENABLE_DEBUG_LOG = (
        get_consul_kv('config/intetool/log/debug', 'true').lower() in ('1', 'true', 'yes')
    )

    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 3600,
        'echo': False
    }

    SQLALCHEMY_BINDS = {
        "InteTool": build_db_uri("InteTool"),
        "EmailForwarder": build_db_uri("EmailForwarder")
    }

    SQLALCHEMY_DATABASE_URI = SQLALCHEMY_BINDS["InteTool"]