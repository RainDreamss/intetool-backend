# app/routes/email_forwarder.py
from flask import request, Blueprint
from app.services.email_forwarder_service import EmailForwarderService
from app.services.auth_service import require_auth, require_role
from app.utils.api_response import api_response,api_response_pagination
from app.schemas.email_forwarder_schema import (
    CreateMailboxRequest,
    UpdateMailboxRequest,
    CreateNotificationBotRequest,
    UpdateNotificationBotRequest,
    CreateForwardRuleRequest,
    UpdateForwardRuleRequest,
    CreateShieldRuleRequest,
    UpdateShieldRuleRequest,
)
from app.schemas.common_schema import PaginationQuery
from pydantic import ValidationError as PydanticValidationError  # 避免命名冲突
from app.exceptions import ValidationError
from app.utils.transaction import with_transaction  # ← 假设装饰器在此路径

bp = Blueprint('email_forwarder', __name__, url_prefix='/api')

# 列表过滤参数（rule_name / search）的字符串长度上限
_FILTER_MAX_LEN = 200

# def _get_operator_info():
#     operator_id = getattr(request, 'current_user_id', None)
#     operator_username = getattr(request, 'current_user_name', None)
#     if operator_id is None:
#         raise AppValidationError(message='Authentication required')
#     return operator_id, operator_username

# def _get_operator_info():
#     return (
#         getattr(request, 'current_user_id', None)
#         getattr(request, 'current_user_name', None)
#     )

# ==================== MAILBOX ACCOUNT ====================
@bp.route('/mailboxes', methods=['GET'])
@require_auth
def list_mailboxes():
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)
    
    email_address = request.args.get('email_address')
    is_active = request.args.get('is_active')
    if is_active is not None:
        is_active = is_active.lower() in ('true', '1', 'yes')

    items, total = EmailForwarderService.list_mailboxes(email_address, is_active, pagination.page, pagination.per_page)
    return api_response_pagination(items=items, total=total, per_page=pagination.per_page, page=pagination.page)

@bp.route('/mailboxes/<int:mailbox_id>', methods=['GET'])
@require_auth
def get_mailbox(mailbox_id: int):
    mailbox = EmailForwarderService.get_mailbox(mailbox_id)
    return api_response(data=mailbox.model_dump(mode="json"))

@bp.route('/mailboxes', methods=['POST'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def create_mailbox():
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    
    operator_id = getattr(request, 'current_user_id', None)
    req = CreateMailboxRequest(**data)
    mailbox = EmailForwarderService.create_mailbox(operator_id, req)
    return api_response(status=201, data=mailbox.model_dump(mode="json"))


@bp.route('/mailboxes/<int:mailbox_id>', methods=['PUT'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def update_mailbox(mailbox_id: int):
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = UpdateMailboxRequest(**data)
    mailbox = EmailForwarderService.update_mailbox(operator_id, mailbox_id, req)
    return api_response(data=mailbox.model_dump(mode="json"))


@bp.route('/mailboxes/<int:mailbox_id>', methods=['DELETE'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def delete_mailbox(mailbox_id: int):
    operator_id = getattr(request, 'current_user_id', None)
    mailbox = EmailForwarderService.delete_mailbox(operator_id, mailbox_id)
    return api_response(data=mailbox.model_dump(mode="json"))


# ==================== NOTIFICATION BOTS ====================

@bp.route('/notification-bots', methods=['GET'])
@require_auth
def list_notification_bots():
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)
    bot_type = request.args.get('bot_type')
    name = request.args.get('name')

    items, total = EmailForwarderService.list_notification_bots(bot_type, name, pagination.page, pagination.per_page)
    return api_response_pagination(items=items, total=total, per_page=pagination.per_page, page=pagination.page)


@bp.route('/notification-bots/<int:bot_id>', methods=['GET'])
@require_auth
def get_notification_bot(bot_id: int):
    bot = EmailForwarderService.get_notification_bot(bot_id)
    return api_response(data=bot.model_dump(mode="json"))


@bp.route('/notification-bots', methods=['POST'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def create_notification_bot():
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = CreateNotificationBotRequest(**data)
    bot = EmailForwarderService.create_notification_bot(operator_id, req)
    return api_response(status=201, data=bot.model_dump(mode="json"))


@bp.route('/notification-bots/<int:bot_id>', methods=['PUT'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def update_notification_bot(bot_id: int):
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = UpdateNotificationBotRequest(**data)
    bot = EmailForwarderService.update_notification_bot(operator_id, bot_id, req)
    return api_response(data=bot.model_dump(mode="json"))


@bp.route('/notification-bots/<int:bot_id>', methods=['DELETE'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def delete_notification_bot(bot_id: int):
    operator_id = getattr(request, 'current_user_id', None)
    bot = EmailForwarderService.delete_notification_bot(operator_id, bot_id)
    return api_response(data=bot.model_dump(mode="json"))


# ==================== FORWARD RULES ====================

@bp.route('/forward-rules', methods=['GET'])
@require_auth
def list_forward_rules():
    ### TODO: 这里可以用一个GetForwardRulesRequest(PaginationQuery)来统一验证参数 ###
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)
    mailbox_id = request.args.get('mailbox_id')
    if mailbox_id is None:
        raise ValidationError("mailbox_id is required")
    try:
        mailbox_id = int(mailbox_id)
    except ValueError:
        raise ValidationError("mailbox_id must be integer")
    ############################################################################
    is_active = request.args.get('is_active')
    if is_active is not None:
        is_active = is_active.lower() in ('true', '1', 'yes')

    rule_name = request.args.get('rule_name')
    if rule_name is not None and len(rule_name) > _FILTER_MAX_LEN:
        raise ValidationError(f"rule_name 长度不能超过 {_FILTER_MAX_LEN} 个字符")

    items, total = EmailForwarderService.list_forward_rules(
        mailbox_id, is_active, pagination.page, pagination.per_page,
        rule_name=rule_name
    )
    return api_response_pagination(items=items, total=total, per_page=pagination.per_page, page=pagination.page)


@bp.route('/forward-rules/<int:rule_id>', methods=['GET'])
@require_auth
def get_forward_rule(rule_id: int):
    rule = EmailForwarderService.get_forward_rule(rule_id)
    return api_response(data=rule.model_dump(mode="json"))


@bp.route('/forward-rules', methods=['POST'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def create_forward_rule():
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = CreateForwardRuleRequest(**data)
    rule = EmailForwarderService.create_forward_rule(operator_id, req)
    return api_response(status=201, data=rule.model_dump(mode="json"))


@bp.route('/forward-rules/<int:rule_id>', methods=['PUT'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def update_forward_rule(rule_id: int):
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = UpdateForwardRuleRequest(**data)
    rule = EmailForwarderService.update_forward_rule(operator_id, rule_id, req)
    return api_response(data=rule.model_dump(mode="json"))


@bp.route('/forward-rules/<int:rule_id>', methods=['DELETE'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def delete_forward_rule(rule_id: int):
    operator_id = getattr(request, 'current_user_id', None)
    rule = EmailForwarderService.delete_forward_rule(operator_id, rule_id)
    return api_response(data=rule.model_dump(mode="json"))


# ==================== SHIELD RULES ====================

@bp.route('/shield-rules', methods=['GET'])
@require_auth
def list_shield_rules():
    ### TODO: 这里可以用一个GetShieldRulesRequest(PaginationQuery)来统一验证参数 ###
    # 校验失败由全局 handle_pydantic_validation_error 统一渲染为 400 + 结构化 data.errors。
    # 此处不再 try-except 包装：包装会把 pydantic 的结构化错误降级成噪声字符串，
    # 且丢失 field 路径，前端无法定位到是 page 还是 per_page 出错。
    pagination = PaginationQuery(**request.args)
    mailbox_id = request.args.get('mailbox_id')
    if mailbox_id is None:
        raise ValidationError("mailbox_id is required")
    try:
        mailbox_id = int(mailbox_id)
    except ValueError:
        raise ValidationError("mailbox_id must be integer")
    is_active = request.args.get('is_active')
    if is_active is not None:
        is_active = is_active.lower() in ('true', '1', 'yes')

    search = request.args.get('search')
    if search is not None and len(search) > _FILTER_MAX_LEN:
        raise ValidationError(f"search 长度不能超过 {_FILTER_MAX_LEN} 个字符")
    ###############################################################################

    items, total = EmailForwarderService.list_shield_rules(
        mailbox_id, is_active, pagination.page, pagination.per_page,
        search=search
    )
    return api_response_pagination(items=items, total=total, per_page=pagination.per_page, page=pagination.page)

@bp.route('/shield-rules/<int:rule_id>', methods=['GET'])
@require_auth
def get_shield_rule(rule_id: int):
    rule = EmailForwarderService.get_shield_rule(rule_id)
    return api_response(data=rule.model_dump(mode="json"))


@bp.route('/shield-rules', methods=['POST'])
@require_auth
# @require_role(['oper', 'admin'])
@with_transaction
def create_shield_rule():
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = CreateShieldRuleRequest(**data)
    rule = EmailForwarderService.create_shield_rule(operator_id, req)
    return api_response(status=201, data=rule.model_dump(mode="json"))


@bp.route('/shield-rules/<int:rule_id>', methods=['PUT'])
@require_auth
# @require_role(['oper', 'admin'])
@with_transaction
def update_shield_rule(rule_id: int):
    data = request.get_json()
    if not data:
        raise ValidationError("JSON body required")
    operator_id = getattr(request, 'current_user_id', None)
    req = UpdateShieldRuleRequest(**data)
    rule = EmailForwarderService.update_shield_rule(operator_id, rule_id, req)
    return api_response(data=rule.model_dump(mode="json"))


@bp.route('/shield-rules/<int:rule_id>', methods=['DELETE'])
@require_auth
# @require_role(['oper', 'admin'])
@with_transaction
def delete_shield_rule(rule_id: int):
    operator_id = getattr(request, 'current_user_id', None)
    rule = EmailForwarderService.delete_shield_rule(operator_id, rule_id)
    return api_response(data=rule.model_dump(mode="json"))

@bp.route('/shield-rules/cleanup-expired', methods=['DELETE'])
@require_auth
@require_role(['oper', 'admin'])
@with_transaction
def cleanup_expired_shield_rules():
    operator_id = getattr(request, 'current_user_id', None)
    result = EmailForwarderService.cleanup_expired_shield_rules(
        operator_id=operator_id
    )
    return api_response(data=result)