# app/exceptions.py
from typing import Optional

class BusinessLogicError(Exception):
    """所有业务异常的基类"""
    def __init__(self, status_code: int = 400, error_code: str = "Business_Error", message: str = "发生业务错误"):
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        super().__init__(self.message)

class InfrastructureError(Exception):
    """表示外部依赖、网络、系统等非业务故障"""
    pass

# --- 具体异常 ---
class ValidationError(BusinessLogicError):
    def __init__(self, message: str = "参数校验失败"):
        super().__init__(status_code=400, error_code="Validation_Error", message=message)

class ConflictError(BusinessLogicError):
    def __init__(self, message: str = "数据冲突"):
        super().__init__(status_code=409, error_code="Conflict", message=message)

class ForbiddenError(BusinessLogicError):
    def __init__(self, message: str = "权限不足"):
        super().__init__(status_code=403, error_code="Forbidden", message=message)

class ResourceNotFoundError(BusinessLogicError):
    def __init__(self, resource_type: str = "资源", resource_id=None):
        if resource_id is not None:
            message = f"{resource_type}（ID：{resource_id}）不存在"
        else:
            message = f"{resource_type}不存在"
        super().__init__(status_code=404, error_code="Resource_Not_Found", message=message)

class AuthenticationError(BusinessLogicError):
    def __init__(self, error_code: str = 'Invalid_Token', message: str = '登录凭证无效或已过期'):
        super().__init__(status_code=401, error_code=error_code, message=message)

class AuthorizationError(BusinessLogicError):
    def __init__(self, error_code: str = 'Insufficient_Permission', message: str = '权限不足'):
        super().__init__(status_code=403, error_code=error_code, message=message)

class CloudUpstreamError(BusinessLogicError):
    """上游云平台接口故障（CIDError 翻译后的用户可见业务异常，502）"""
    def __init__(self, message: str = "云平台接口异常"):
        super().__init__(status_code=502, error_code="Cloud_Upstream_Error", message=message)

# SSH Remote Host Exceptions
class SSHAuthError(BusinessLogicError):
    def __init__(self, message: str = "SSH 认证失败"):
        super().__init__(status_code=400, error_code="SSH_Auth_Failed", message=message)  # 👈 注意：这里你可能想用 400 或 401

class SSHConnectionError(InfrastructureError):
    def __init__(self, message: str = "连接远程主机失败"):
        self.message = message
        super().__init__(self.message)

class DatabaseError(InfrastructureError):
    """
    数据库故障（连接失败、SQL 执行错误等），属服务端基础设施问题，不是客户端参数错误。
    由 error_handler 统一渲染为 503 Service_Unavailable。

    cause 仅用于服务端日志，**不回显给客户端** ——
    DB 原始错误信息通常包含连接串、库表名、SQL 片段等敏感内容。
    """
    def __init__(self, message: str = "数据库操作失败", cause: Optional[Exception] = None):
        self.message = message
        self.cause = cause
        super().__init__(self.message)
        
        
    
# # 成功	"200"
# # 缺少字段	"Missing_Field"
# # JSON 无效	"Invalid_JSON"
# # 参数错误	"Invalid_Param"
# # 时间格式错	"Invalid_Time_Format"
# # 资源不存在	"Not_Found"
# # 数据库失败	"DB_Insert_Failed"
# # 服务内部错误	"Internal_Server_Error"