# app/utils/crypto.py — 库内数据对称加密（Fernet）
#
# 密钥来源：DATA_ENCRYPTION_KEY（settings 声明，create_app 注入 app.config，
# 解析与自动生成见 app/utils/keys.py）。该密钥本身就是合法 Fernet 密钥
# （32 字节 urlsafe base64），直接使用——旧实现用 SECRET_KEY + 固定 salt 做
# PBKDF2 派生，导致轮换签名密钥会连带毁掉库内密文，且 salt 公开后派生可被复现，
# 2026-12-03 起废弃（当时库内无存量密文，零迁移）。
#
# 轮换须知：更换 DATA_ENCRYPTION_KEY 会使既有密文不可解，需先解密重加密迁移。
from cryptography.fernet import Fernet
from flask import current_app

# 按密钥值缓存 Fernet 实例：同进程可能先后建多个 app（pytest），
# 旧的「单实例全局缓存」会让第二个 app 复用第一个 app 的密钥
_fernet_cache = {}


def _get_fernet() -> Fernet:
    key = current_app.config["DATA_ENCRYPTION_KEY"]
    if isinstance(key, bytes):
        key = key.decode()
    instance = _fernet_cache.get(key)
    if instance is None:
        # 非法密钥在 keys.resolve_keys 已拦截；此处构造失败属编程错误，直接抛出
        instance = _fernet_cache[key] = Fernet(key.encode())
    return instance


def encrypt(plaintext: str) -> str:
    if not isinstance(plaintext, str):
        raise TypeError("Plaintext must be a string")
    return _get_fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    return _get_fernet().decrypt(ciphertext.encode()).decode()
