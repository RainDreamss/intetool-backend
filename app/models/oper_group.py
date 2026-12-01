# models/oper_group.py
from sqlalchemy import Column, Integer, String, Text
from app import db

class OperGroup(db.Model):
    __tablename__ = 'oper_groups'
    __bind_key__ = 'InteTool'

    gid = Column(Integer, primary_key=True, comment='Primary key ID')
    op_group = Column(String(255), unique=True, nullable=False, comment='Name of the operational group (unique business unit)')
    owner = Column(String(255), nullable=False, comment='Primary owner (username or email)')
    backup_oper = Column(String(255), nullable=True, comment='Backup owner for failover or escalation')
    description = Column(Text, nullable=True, comment='Detailed notes: SLA, dependencies, contacts, on-call rules, etc.')

# 该DAO的上层接口可能会被经常访问，可以考虑设计Redis
# 不需要时请不要把description算上，db.session.query(OperGroup.gid, OperGroup.op_group, OperGroup.owner).all()
# 使用flask_sqlalchemy，而不是sqlchemy，此models不适合提供给AI
# flask_sqlalchemy ：1.每个 HTTP 请求有独立会话 2.出错自动回滚 3.成功自动提交（除非显式控制）
# 原生sqlalchemy：需要手动管理session。