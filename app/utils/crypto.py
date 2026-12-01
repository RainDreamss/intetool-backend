# app/utils/crypto.py

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import base64
from flask import current_app

# 全局缓存 Fernet 实例（按 SECRET_KEY 缓存）
_fernet_instance = None

def _get_fernet():
    global _fernet_instance
    secret_key = current_app.config['SECRET_KEY']
    if _fernet_instance is None:
        # 使用固定 salt + SECRET_KEY 衍生 32 字节密钥
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"InteToolCryptoSalt",  # 固定 salt，足够安全（因为 SECRET_KEY 是随机的）
            iterations=100000,
        )
        key = base64.urlsafe_b64encode(kdf.derive(secret_key.encode()))
        _fernet_instance = Fernet(key)
    return _fernet_instance

def encrypt(plaintext: str) -> str:
    if not isinstance(plaintext, str):
        raise TypeError("Plaintext must be a string")
    f = _get_fernet()
    return f.encrypt(plaintext.encode()).decode()

def decrypt(ciphertext: str) -> str:
    f = _get_fernet()
    return f.decrypt(ciphertext.encode()).decode()