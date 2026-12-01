# app/config/permissions.py

# 格式: 'blueprint_name.view_function_name': ['允许的角色列表']
PERMISSION_MAP = {
    # 用户自身操作（所有登录用户都能用）
    'user.get_current_user': ['admin', 'oper', 'user', 'guest'],
    'user.update_self': ['admin', 'oper', 'user', 'guest'],
    'user.change_own_password': ['admin', 'oper', 'user', 'guest'],

    # 普通查询（假设 oper/user 可查他人基本信息）
    'user.get_user_by_id': ['admin', 'oper', 'user'],

    # 管理员 & 操作员专用
    'user.admin_create_user': ['admin', 'oper'],
    'user.admin_update_user': ['admin', 'oper'],
    'user.admin_reset_password': ['admin', 'oper'],
    'user.list_users': ['admin', 'oper', 'user'],
}

# 所有路由扫描
# app.url_map