# app/utils/logger.py
import sys,os
import json
import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler

# 如果日志模块影响到主线程性能时，可以使用 queue 模块启动后台监听线程记录日志
# import queue

# ===== 统一日志格式器 TEXT & JSON =====
class UnifiedFormatter(logging.Formatter):
    """
    统一日志格式：
      - 开发默认输出为带关键字段、调用栈的文本（便于直接调试）
      - 生产默认输出为 JSON 格式（便于日志收集、分析、审计）
      - 所有 extra 字段自动合并到日志中
    """
    def __init__(self,format_style='text',show_exception=True):
        super().__init__()
        self.format_style = format_style
        self.show_exception = show_exception

    def format(self, record):
        # 基础字段
        log_entry = {
            # "timestamp": datetime.fromtimestamp(record.created, tz=zoneinfo.ZoneInfo("Asia/Shanghai")).isoformat(),
            "timestamp": datetime.fromtimestamp(record.created).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "lineno": record.lineno,
            "message": record.getMessage(),
        }

        # 合并 extra 字段（如 trace_id, user_id, error_id 等）
        reserved_attrs = {
            'name', 'msg', 'args', 'levelname', 'levelno', 'pathname',
            'filename', 'module', 'lineno', 'funcName', 'created',
            'msecs', 'relativeCreated', 'thread', 'threadName',
            'process', 'processName', 'exc_info', 'exc_text',
            'stack_info', 'getMessage', 'asctime'
        }
        for key, value in record.__dict__.items():
            if key not in reserved_attrs and not key.startswith('_'):
                log_entry[key] = value

        # 是否处理异常（traceback）
        if record.exc_info and self.show_exception:
            log_entry["exception"] = self.formatException(record.exc_info)

        # 输出格式
        if self.format_style == 'json':
            return json.dumps(log_entry, ensure_ascii=False)
        # elif self.format_style == 'text':
        #     timestamp = log_entry.get('timestamp', '')
        #     client_ip = log_entry.get('client_ip') or log_entry.get('ip') or '-'
        #     method = log_entry.get('method', '-')
        #     url = log_entry.get('url', log_entry.get('path', '-'))
        #     protocol = log_entry.get('protocol', 'HTTP/1.1')
        #     status_code = log_entry.get('status_code', '-')
        #     duration_ms = log_entry.get('duration_ms')
        #     duration_str = f"{duration_ms}ms" if duration_ms is not None else "-"

        #     # 构建请求行（类似 Nginx）
        #     if method != '-' and url != '-':
        #         request_line = f'"{method} {url} {protocol}"'
        #     else:
        #         request_line = '"-"'

        #     # 主消息（原 record.getMessage()）
        #     message = log_entry.get('message', '')

        #     # 基础行：时间 + IP + 请求 + 状态 + 耗时 + 消息
        #     base_parts = [
        #         f"[{timestamp}]",
        #         client_ip,
        #         "- -",  # user ident 和 userid（通常为 -）
        #         request_line,
        #         str(status_code),
        #         duration_str,
        #         message
        #     ]
        #     base_msg = " ".join(base_parts)

        #     # === 补充其他 extra 字段（排除已展示的）===
        #     shown_keys = {
        #         'timestamp', 'client_ip', 'ip', 'method', 'url', 'path',
        #         'protocol', 'status_code', 'duration_ms', 'message',
        #         'level', 'logger', 'lineno', 'exception'
        #     }
        #     extra_parts = []
        #     for key, value in log_entry.items():
        #         if key not in shown_keys and value is not None:
        #             extra_parts.append(f"{key}={value}")

        #     if extra_parts:
        #         base_msg += " | " + " ".join(extra_parts)

        #     # 异常信息（单独换行）
        #     if self.show_exception and "exception" in log_entry:
        #         base_msg += "\n" + log_entry["exception"]

        #     return base_msg
        else:
            base_msg = f"[{log_entry['timestamp']}] [{log_entry['level']}] {log_entry['logger']}:{log_entry['lineno']} - {log_entry['message']}"

            # === 收集所有非保留 extra 字段（排除已展示的基础字段）===
            extra_parts = []
            for key, value in log_entry.items():
                if key not in {'timestamp', 'level', 'logger', 'lineno', 'message', 'exception'}:
                    # 避免重复：client_ip 已转为 ip，但这里统一处理
                    display_key = 'ip' if key == 'client_ip' else key
                    extra_parts.append(f"{display_key}={value}")

            if extra_parts:
                base_msg += " | " + " ".join(extra_parts)

            if self.show_exception and "exception" in log_entry:
                base_msg += "\n" + log_entry["exception"]
            
            return base_msg


def _setup_logging(app):
    # ===== 日志磁盘预算：总计 2 GB（实际 2000MB，留 48MB 余量）=====
    # 分配依据是实测增长速率与留存需求，而非平均切分：
    #
    #   文件                  占用上限          说明
    #   InteTool.log          100MB × 6 = 600MB   日常排查主力（请求日志）
    #   InteTool_Debug.log    100MB × 6 = 600MB   增长最快（含 traceback，实测约为
    #                                             主日志 10 倍），但可由 ENABLE_DEBUG_LOG 关闭
    #   InteTool_Audit.log    100MB × 8 = 800MB   单条最小（~300B）却需留存最久，
    #                                             故份数给最多：800MB ≈ 260 万条 ≈ 7 年
    #
    # ⚠️ RotatingFileHandler 的实际占用是 maxBytes × (backupCount + 1)，
    #    因为 backupCount 只数**备份**，不含当前正在写的那个活动文件。
    #    所以 LOG_BACKUP_COUNT=5 对应 6 个文件、LOG_AUDIT_BACKUP_COUNT=7 对应 8 个文件。
    #    调这两个配置时请按 +1 换算，否则容易超出磁盘预算。
    #
    # 注意 100MB = 100 * 1024 * 1024 = 104857600（settings.py 默认值）。
    # 此处曾长期写作 10485760（= 10MB）却注释为「100 MB」，实际留存只有 50MB，
    # 修正时勿再混淆这两个数。
    # 轮转阈值与文件名均在 settings.py 声明，经 create_app 注入 app.config。
    max_bytes = app.config['LOG_MAX_BYTES']
    backup_count = app.config['LOG_BACKUP_COUNT']
    audit_max_bytes = app.config['LOG_AUDIT_MAX_BYTES']
    audit_backup_count = app.config['LOG_AUDIT_BACKUP_COUNT']
    main_log_name = app.config['LOG_FILE_NAME']
    debug_log_name = app.config['LOG_DEBUG_FILE_NAME']
    audit_log_name = app.config['LOG_AUDIT_FILE_NAME']

    root_logger = logging.getLogger('app')
    root_logger.setLevel(logging.DEBUG if app.debug else logging.INFO)
    root_logger.handlers.clear()

    # 主日志文件（不含traceback）
    main_log_file = os.path.abspath(os.path.join(app.config['LOG_DIR'], main_log_name))
    main_handler = RotatingFileHandler(main_log_file, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
    # 使用文本格式，但不输出 exception（即使有 exc_info）
    main_handler.setFormatter(UnifiedFormatter(format_style='json', show_exception=False))
    main_handler.setLevel(logging.INFO)
    root_logger.addHandler(main_handler)

    # 调试日志文件（含traceback）
    if app.config.get('ENABLE_DEBUG_LOG', False) or app.debug:
        debug_log_file = os.path.abspath(os.path.join(app.config['LOG_DIR'], debug_log_name))
        debug_handler = RotatingFileHandler(debug_log_file, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8')
        # 使用文本格式，且显示 exception
        debug_handler.setFormatter(UnifiedFormatter(format_style='text', show_exception=True))
        debug_handler.setLevel(logging.DEBUG)  
        root_logger.addHandler(debug_handler)
        
        # 是否同时输出到控制台
        # if app.debug:
        #     formatter = UnifiedFormatter(format_style='text')
        #     console_handler = logging.StreamHandler()
        #     console_handler.setFormatter(formatter)
        #     console_handler.setLevel(logging.DEBUG)
        #     root_logger.addHandler(console_handler)

    # ===== 审计日志：独立文件 + 关闭向上传播 =====
    # 这是本项目**唯一**不走「多个 logger 共用一个 handler」设计的 logger（见文件末尾说明）。
    # 独立的理由：
    #   1. 合规留存周期远长于业务日志。若混在 InteTool.log 里，会被业务日志的
    #      轮转策略（100MB × 5）提前冲掉，无法长期追溯。
    #   2. 避免与业务日志混淆，合规导出时可直接提供单个文件，无需从混合日志里筛。
    #   3. 业务日志噪声（请求日志、异常栈）不会淹没审计记录。
    #
    # propagate=False 的后果（运维需知）：
    #   审计记录**不再出现在** InteTool.log / InteTool_Debug.log 中，
    #   原先 `grep action= log/InteTool.log` 的查询方式失效，
    #   需改为查 log/InteTool_Audit.log；依赖审计字段的看板/告警规则也要同步指向新文件。
    audit_log_file = os.path.abspath(os.path.join(app.config['LOG_DIR'], audit_log_name))
    audit_handler = RotatingFileHandler(
        audit_log_file, maxBytes=audit_max_bytes,
        backupCount=audit_backup_count, encoding='utf-8'
    )
    # JSON 格式：审计日志的典型消费方式是导入 ELK/SIEM 做合规检索，结构化优于纯文本。
    # show_exception=False：失败原因已由 log_user_action 的 error 字段承载，不需要 traceback。
    audit_handler.setFormatter(UnifiedFormatter(format_style='json', show_exception=False))
    audit_handler.setLevel(logging.INFO)

    audit_logger = logging.getLogger('app.audit')
    audit_logger.handlers.clear()      # 防止 create_app 被多次调用时重复挂载
    audit_logger.addHandler(audit_handler)
    audit_logger.propagate = False     # 完全分离：不再向 'app' 传播
    audit_logger.setLevel(logging.INFO)

    # 禁用 Flask 默认 logger
    app.logger.disabled = True


# ===== 全局未捕获异常钩子（进程级）=====
def _handle_global_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    logger = logging.getLogger('app.unhandled')
    logger.critical("Unhandled exception at process level", exc_info=(exc_type, exc_value, exc_traceback))

sys.excepthook = _handle_global_exception


# ===== 工具函数 =====
def get_logger(name: str = None):
    if name is None:
        import inspect
        frame = inspect.currentframe().f_back
        name = frame.f_globals['__name__']
    return logging.getLogger(name)

# 内联 IP 获取（避免循环导入）
def get_real_ip_from_request():
    from flask import request
    if request.headers.get('X-Real-IP'):
        return request.headers.get('X-Real-IP')
    elif request.headers.get('X-Forwarded-For'):
        return request.headers.get('X-Forwarded-For').split(',')[0].strip()
    else:
        return request.remote_addr

# 如何使用：
# app/routes/auth.py
# from app.utils.logger import get_logger
# logger = get_logger(__name__)

# @bp.route('/login', methods=['POST'])
# def login():
#     try:
#         ...
#     except Exception as e:
#         logger.error("Login failed for user %s", username, exc_info=True)
#         ...

# 它们通常共用同一个 handler（输出目标）
# 这是因为 Python logging 模块有 层级继承 + propagation（传播）机制：
# app                      ← 你在这里加了 FileHandler（在 _setup_logging 中）
# ├── app.routes
# │   └── app.routes.auth   ← 这个 logger 没有 handler，但会把日志“向上传播”
# ├── app.service
# │   └── app.service.user  ← 同样向上传播
# └── app.request           ← 也是子 logger
# 默认 propagate = True
# 所有子 logger 的日志会自动传递给父 logger
# 父 logger（'app'）有 FileHandler → 所有日志都写入同一个文件 InteTool.log
# 所以：多个 logger，一个 handler（文件） —— 这正是你想要的！
#
# ⚠️ 唯一例外：app.audit（审计日志）
#   它在 _setup_logging 中被显式设置了 propagate = False 和专属 handler，
#   只写入 log/InteTool_Audit.log，**不会**出现在 InteTool.log / InteTool_Debug.log 中。
#   原因见 _setup_logging 内该段的注释（合规留存周期、避免混淆、导出便利）。
#   因此查审计记录要去 InteTool_Audit.log，不要在主日志里 grep。