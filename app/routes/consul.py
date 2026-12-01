# app/routes/consul
# 测试用后续可以删除
import logging
import os

import consul as pyconsul
from flask import Blueprint, current_app

from app.utils.api_response import api_response
from app.services.auth_service import require_auth, require_role

# 模块级 logger：get_consul_kv 可能在 request context 之外被调用，
# 因此不能用 current_app.logger
logger = logging.getLogger(__name__)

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
    """
    从 Consul KV 获取值，若不存在返回 default

    注意：这里的 except 是**有意的降级设计**，不是异常吞没 ——
    Consul 属可选外部依赖，其宕机不应导致 /consul/reloadconf 直接 500，
    因此失败时记录日志并回退到 default。请勿改成向上抛出。
    """
    try:
        c = get_consul_client()
        index, data = c.kv.get(key)
        if data and data.get('Value'):
            return data['Value'].decode('utf-8')
        return default
    except Exception as e:
        logger.warning(f"Failed to read Consul KV '{key}', falling back to default={default!r}: {e}")
        return default


bp = Blueprint('health', __name__)

@bp.route('/health', methods=['GET'])
def health():
    return api_response(message="Check health success")

@bp.route('/consul/reloadconf', methods=['GET'])
@require_auth
# 必须传 list：require_role 内部做 `role not in allowed_roles`，
# 传字符串会退化成子串匹配 —— 角色名 "a" / "dmi" / "in" 都能误通过 admin 鉴权
@require_role(["admin"])
def reloadconf():
    current_app.config['ENABLE_DEBUG_LOG'] = get_consul_kv('config/intetool/log/debug', 'true').lower() in ('1', 'true', 'yes')
    return api_response(message="Reload config success",data={"ENABLE_DEBUG_LOG":current_app.config['ENABLE_DEBUG_LOG']})