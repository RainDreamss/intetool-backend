# app/utils/api_response.py
from flask import jsonify,g

def api_response(status=200, code:str="success", message="Success", data=None):
    return jsonify({
        "code": code,
        "message": message,
        "data": data,
        "trace_id": getattr(g, "trace_id", "-")
    }), status
    
def api_response_pagination(status=200, code:str="success", message="Success", items=None, page=1, per_page=20, total=0):
    return jsonify({
        "code": code,
        "message": message,
        "data": {
            # "items": [item.model_dump() for item in items],
            # 时间契约（2026-11-28）：必须 mode="json"，python 模式会把 datetime
            # 泄漏给 jsonify 渲染成 RFC 1123（第十七批漏掉分页出口的教训）
            "items": [item.model_dump(mode="json") if hasattr(item, 'model_dump') else item for item in items],
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total": total,
                "total_pages": (total + per_page - 1) // per_page
            }
        },
        "trace_id": getattr(g, "trace_id", "-")
    }), status
# 为了拓展api_response，让它支持传入一个字典
def api_response_custom(status=200, code="success", message="Success", data=None, **extra_fields):
    response = {
        "code": code,
        "message": message,
        "data": data,
        "trace_id": getattr(g, "trace_id", "-")
    }
    for key, value in extra_fields.items():
        # if key not in response:
        response[key] = value
        # else:
        #     raise ValueError(f"Reserved field '{key}' cannot be overridden")
    
    return jsonify(response), status


# {   
#     "code": code,
#     "message": message,
#     "data":{
#         "items": [item.model_dump() for item in items],
#         "pagination": {
#             "page": page,
#             "per_page": per_page,
#             "total": total,
#             "total_pages": (total + per_page - 1) // per_page
#         }
#     }
# }