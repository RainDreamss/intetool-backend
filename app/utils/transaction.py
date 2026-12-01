# app/utils/transaction.py
from functools import wraps
from flask import current_app
from app import db

def with_transaction(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        try:
            result = f(*args, **kwargs)
            db.session.commit()
            return result
        except Exception as e:
            db.session.rollback()
            current_app.logger.exception("Transaction rolled back due to exception")
            raise  # 重新抛出，让上层 Route 捕获并返回错误响应
    return decorated
