# app/routes/auth.py
from flask import Blueprint, request
from app.services.auth_service import AuthService
from app.utils.api_response import api_response
from app.exceptions import ValidationError
from app.schemas.auth_schema import LoginRequest

bp = Blueprint('auth', __name__)

@bp.route('/api/auth', methods=['POST'])
def login():
    data = request.get_json()
    if not data:
        raise ValidationError("Request body is required")

    # 触发 Pydantic 验证（自动处理缺失/空值）
    req = LoginRequest(**data)

    # AuthService.login 应在失败时抛 AuthenticationError
    result = AuthService.login(req.username, req.password)
    return api_response(message="Login successful", data=result)