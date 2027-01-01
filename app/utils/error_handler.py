# app/utils/error_handlers.py
import uuid
import logging
from flask import g, request
from app.utils.api_response import api_response, api_response_custom
from app.utils.logger import get_real_ip_from_request
from werkzeug.exceptions import HTTPException
from app.exceptions import (
    ConflictError,
    ValidationError,
    ForbiddenError,
    ResourceNotFoundError,
    BusinessLogicError,      # 可选：兜底处理其他业务异常
    InfrastructureError,     # 兜底处理外部依赖/系统故障（SSH、云 API 等）
    DatabaseError
)
from pydantic import ValidationError as PydanticValidationError 

logger = logging.getLogger(__name__)

# Werkzeug HTTPException 的默认 description 为英文；响应外壳 message 面向用户，统一给中文说明
_HTTP_DESCRIPTION_ZH = {
    400: '请求无效',
    401: '未授权',
    403: '禁止访问',
    404: '请求的资源不存在',
    405: '请求方法不允许',
    409: '请求冲突',
    413: '请求体过大',
    415: '不支持的媒体类型',
    500: '服务器内部错误',
    503: '服务暂时不可用',
}

def register_global_error_handler(app):
    # ===== 1. Werkzeug HTTP 异常（如 404, 405, 400 等）=====
    @app.errorhandler(HTTPException)
    def handle_http_exception(e: HTTPException):
        trace_id = getattr(request, 'trace_id', str(uuid.uuid4()))
        ip = request.headers.get('X-Forwarded-For', request.remote_addr)

        if e.code >= 500:
            logger.error(f"HTTP {e.code} error: {e.description} | trace_id={trace_id} ip={ip}")

        return api_response(
            status=e.code or 500,
            code=f'HTTP_{e.code}',
            message=_HTTP_DESCRIPTION_ZH.get(e.code) or e.description or '发生错误'
        )

    # ===== 2. 自定义业务异常 =====

    @app.errorhandler(ResourceNotFoundError)
    def handle_resource_not_found(e: ResourceNotFoundError):
        # 可选：记录 404 日志（通常不记，除非调试或安全审计需要）
        # 如果要记，建议用 warning 级别
        # logger.warning()
        return api_response(
            status=404,
            code="Resource_Not_Found",
            message=str(e)
        )

    @app.errorhandler(ValidationError)
    def handle_validation_error(e: ValidationError):
        return api_response(
            status=400,
            code="Validation_Error",
            message=str(e)
        )

    @app.errorhandler(ForbiddenError)
    def handle_forbidden_error(e: ForbiddenError):
        return api_response(
            status=403,
            code="Forbidden",
            message=str(e)
        )

    @app.errorhandler(ConflictError)
    def handle_conflict(e: ConflictError):
        return api_response(
            status=409,
            code="Conflict",
            message=str(e)
        )

    # 可选：兜底处理其他 BusinessLogicError 子类（防御性编程）
    @app.errorhandler(BusinessLogicError)
    def handle_generic_business_error(e: BusinessLogicError):
        return api_response(
            status=e.status_code,
            code=e.error_code,
            message=str(e)
        )

    # ===== 3. 基础设施故障（外部依赖 / 数据库 / 网络）=====
    # 注意：InfrastructureError 不继承 BusinessLogicError。
    # 未注册本 handler 前，它会落到下面的通用 Exception handler，
    # 被渲染成 500 Internal_Error 且 **message 被完全丢弃**，排障无从下手。

    @app.errorhandler(DatabaseError)
    def handle_database_error(e: DatabaseError):
        # 原始 DB 错误（含连接串/库表名/SQL 片段）只进日志，不回客户端
        logger.error(
            f"DatabaseError: {e.message} | url={request.url} method={request.method} "
            f"trace_id={getattr(g, 'trace_id', '-')}",
            exc_info=e.cause
        )
        return api_response(
            status=503,
            code="Service_Unavailable",
            message="数据库服务暂时不可用，请稍后重试"
        )

    @app.errorhandler(InfrastructureError)
    def handle_infrastructure_error(e: InfrastructureError):
        # 当前子类为 SSHConnectionError（DatabaseError 已被上面更具体的 handler 截获）。
        # 这里回显 str(e)：其 message 是内网连通性排障所必需，
        # 与 SSHAuthError 走 BusinessLogicError handler 回显 str(e) 的既有做法一致。
        # 若将来新增不宜回显的子类，为其单独注册更具体的 handler 即可（Flask 按 MRO 匹配）。
        logger.error(
            f"InfrastructureError: {e} | url={request.url} method={request.method} "
            f"trace_id={getattr(g, 'trace_id', '-')}",
            exc_info=True
        )
        return api_response(
            status=503,
            code="Service_Unavailable",
            message=str(e) or "服务暂时不可用"
        )

    # 捕获所有未预期的异常（真正的 500）
    @app.errorhandler(Exception)
    def handle_unexpected_error(e):
        error_id = str(uuid.uuid4())
        trace_id = getattr(g, "trace_id", "-")

        # 构建结构化上下文（全部作为 extra 字段）
        log_extra = {
            "error_id": error_id,
            "trace_id": trace_id,
            "url": request.url,
            "method": request.method,
            "client_ip": get_real_ip_from_request(),  # 内联或复用
            "user_id": getattr(g, "user_id", None),
            "user_agent": (request.headers.get("User-Agent") or "")[:100],
        }

        logger = logging.getLogger("app.errors")
        logger.critical(
            "Unhandled exception in request",
            extra=log_extra,
            exc_info=True,
        )

        # 始终返回简洁响应
        response = api_response_custom(
            status=500,
            code="Internal_Error",
            message="服务器内部错误",
            data={"error_id": error_id}
        )
        return response

    @app.errorhandler(PydanticValidationError)
    def handle_pydantic_validation_error(e: PydanticValidationError):
        """
        Pydantic 校验错误的统一渲染。

        分层约定（重要）：
          - **schema 层**的 field_validator / model_validator 内一律 `raise ValueError`。
            这是 Pydantic v2 的原生用法：pydantic 会捕获它、继续校验其余字段，
            最后把**全部**错误聚合进一个 ValidationError 抛出。
            若改抛自定义异常（app.exceptions.ValidationError），异常会立即穿透
            pydantic、中断后续校验，前端一次只能看到第一个错误，
            无法同时标红多个输入框。
          - **service / dao / router 层**才用 app.exceptions.ValidationError，
            因为那里已脱离 pydantic 的校验流程，需要直接表达业务语义。

        为什么不直接 str(e)：
          pydantic 的默认字符串是调试格式，形如
          `1 validation error for XxxRequest\\nhost\\n  Value error, ... [type=value_error,
          input_value='...', input_type=str]\\n    For further information visit https://...`
          含大量噪声且回显了用户输入，不适合直接返回给调用方，故在此重新格式化。
        """
        errors = []
        lines = []
        for err in e.errors():
            # loc 形如 ('host',) 或 ('items', 0, 'name')；
            # model_validator(mode='after') 产生的模型级错误 loc 为空元组 ()
            loc = [str(p) for p in err.get('loc', ()) if p != '__root__']
            field = '.'.join(loc)
            msg = err.get('msg', '')
            # 自定义 validator 抛出的 ValueError 会被 pydantic 加上此前缀，剥掉还原原文
            if msg.startswith('Value error, '):
                msg = msg[len('Value error, '):]
            errors.append({
                "field": field or None,     # None 表示模型级错误（非单个字段）
                "message": msg,
                "type": err.get('type'),    # 如 value_error / missing / int_parsing
            })
            lines.append(f"{field}: {msg}" if field else msg)

        return api_response_custom(
            status=400,
            code="Validation_Error",
            # message: 人类可读的多行文本，一次列出全部错误
            message="\n".join(lines),
            # data.errors: 结构化列表，前端可据此精确定位并标红对应输入框
            data={"errors": errors}
        )

    # ===== 4. 裸 ValueError 兜底（安全网）=====
    # 分层约定见上面 handle_pydantic_validation_error 的 docstring：
    #   - schema 层 validator 内的 ValueError 会被 pydantic 捕获并包装成
    #     PydanticValidationError，**不会**走到这里（由上面的专属 handler 处理）；
    #   - service / dao / router 层应当 raise app.exceptions.ValidationError。
    # 因此本 handler 命中即意味着「某处业务代码裸抛了内置 ValueError」，
    # 属架构违规：打 WARNING 并带固定前缀，用 `grep -c 架构违规 log/*.log` 统计欠账。
    # 保留它而不让其落到通用 Exception handler，是为了避免这类输入校验问题
    # 被误报成 500（服务端错误）。
    #
    # MRO 说明：pydantic.ValidationError 虽是 ValueError 的子类，
    # 但 Flask 按 type(e).__mro__ 选「已注册的最具体」handler，与注册顺序无关，
    # 因此它仍命中 handle_pydantic_validation_error，不会被本 handler 抢走。
    # 而 app.exceptions.ValidationError 继承链是 BusinessLogicError -> Exception，
    # 与 ValueError 无继承关系，同样不受影响。
    #
    # 例外：app/utils/ 下的纯工具函数（如 dns_util.determine_nameservers、
    # funcs.generate_password）抛 ValueError 是正确分层，由调用方负责转换，
    # 若漏转换会落到这里，warning 日志正好能暴露这类遗漏。
    @app.errorhandler(ValueError)
    def handle_value_error(e: ValueError):
        logger.warning(
            "架构违规：裸 ValueError 逃逸至 API 边界，应改用 app.exceptions.ValidationError "
            "| url=%s method=%s trace_id=%s message=%s",
            request.url, request.method, getattr(g, "trace_id", "-"), str(e),
            exc_info=True
        )
        return api_response(
            status=400,
            code="Value_Error",
            message=str(e)
        )