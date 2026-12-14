# app/utils/audit_logger.py
from typing import Optional, Any, Dict
from flask import has_request_context
from .logger import get_logger, get_real_ip_from_request

# 审计日志已独立到 log/InteTool_Audit.log（JSON 格式，100MB × 8 份轮转 ≈ 800MB，
# 单条约 300B，可留存约 260 万条），且 propagate=False ——
# **不再**写入 InteTool.log / InteTool_Debug.log。
# 三个日志文件的磁盘预算分配（合计 2GB）见 app/utils/logger.py 的 _setup_logging()。
# 查审计记录请直接用 InteTool_Audit.log，不要在主日志里 grep。
audit_logger = get_logger('app.audit')

# target_type 的标准取值集合。
# 列出常量是为了避免它退化成自由文本（'user' / 'User' / 'users' 混用会让检索失效）。
# 新增被审计的资源类型时在此登记。
TARGET_TYPES = (
    'user',
    'cloud_account',
    'oper_group',
    'mailbox',
    'notification_bot',
    'forward_rule',
    'shield_rule',
    'remote_host',
    'scan_shield',
    'smtp_setting',
)


def log_user_action(
    action: str,
    operator_id: int,
    target_type: Optional[str] = None,
    target_id: Optional[int] = None,
    details: Optional[Dict[str, Any]] = None,
    status: str = 'success',  # 'success', 'failed'
    error: Optional[str] = None
):
    """
    记录一条用户操作审计日志。

    字段设计原则（2026-09 重构确立，改动前请先读完）：

    1. **只记录唯一标识（ID），不记录可反查的冗余属性。**
       operator_username / target_username 已移除 —— 姓名可由 ID 关联 users 表查得，
       重复写入只增加日志体积，且用户改名后会造成历史记录前后不一致。
       实测 537 条生产审计日志中 operator_username 的有值率为 **0%**，是纯死字段。

    2. **被操作对象统一为 target_type + target_id。**
       原先 target_user_id 与 target_resource_id 并存，但在 118 个调用点中
       两者**从未同时出现**（同时传 0 次 / 仅 user_id 24 次 / 仅 resource_id 32 次），
       证明它们本就是同一概念「被操作对象的 ID」。合并后 target_type 还补上了
       原先缺失的关键信息 —— 光看 target_resource_id=137 无法知道 137 是
       shield_rule 还是 mailbox。

    3. **target_* 保持为顶层结构化字段，不埋进 details。**
       审计日志的核心查询是「谁 对哪个对象 做了什么」，埋进自由格式的 dict 后
       就无法建索引、无法写稳定的告警规则（"用户5被谁改过"会退化成 JSON 全文检索）。
       details 只承载变更内容等业务上下文（before/after、批量数量等）。

    4. **值为 None / 空的字段不写入日志。**
       error 的空值率 98%、target_* 达 99%，输出 "error": "None" 纯属噪声，
       且会让每条日志白白多出数十字节。
    """
    extra = {
        'action': action,
        'operator_id': operator_id,
        'target_type': target_type,
        'target_id': target_id,
        'status': status,
        'error': error,
        'ip': get_real_ip_from_request() if has_request_context() else 'N/A',
        'details': details or {},
    }
    # 剔除 None / 空容器 / 空串，避免每条日志都带上 "error": "None" 这类噪声字段
    extra = {k: v for k, v in extra.items() if v is not None and v != {} and v != ''}

    if status == 'failed':
        audit_logger.warning("User operation failed", extra=extra)
    else:
        audit_logger.info("User operation performed", extra=extra)
