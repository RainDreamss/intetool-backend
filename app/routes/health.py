# app/routes/health.py — 系统级探活
# 原 /consul/reloadconf（Consul 热加载调试日志开关）已于 2026-12-03 随 Consul
# 全量下线删除：配置统一走 .env（settings.py），ENABLE_DEBUG_LOG 改动需重启服务；
# 如将来需要运行期热改，另做管理端接口，不得回退到外部配置中心。
from flask import Blueprint

from app.utils.api_response import api_response

bp = Blueprint('health', __name__)


@bp.route('/health', methods=['GET'])
def health():
    return api_response(message="Check health success")
