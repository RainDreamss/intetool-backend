# app/models/user.py
# from flask_sqlalchemy import SQLAlchemy
from passlib.hash import pbkdf2_sha256
from app import db
from app.models.base import DateTime6
from datetime import datetime,timezone

def utcnow():
    return datetime.now(timezone.utc)

class User(db.Model):
    __tablename__ = 'users'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    usernick = db.Column(db.String(64), nullable=False)
    password_hash = db.Column(db.String(128), nullable=False)
    role = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(256), nullable=True)
    descript = db.Column(db.String(256), nullable=True)
    created_at = db.Column(DateTime6, default=utcnow)
    updated_at = db.Column(DateTime6, default=utcnow, onupdate=utcnow)
    last_login_at = db.Column(DateTime6, nullable=True)
    is_active = db.Column(db.Boolean, default=True)

    def set_password(self, password):
        self.password_hash = pbkdf2_sha256.hash(password)

    def verify_password(self, password):
        return pbkdf2_sha256.verify(password, self.password_hash)

    # admin,oper,user,guest