"""crypto 单测：Fernet 加解密往返、随机性、错误密钥失败、非法入参（使用 conftest 隔离测试密钥）。"""
import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.utils.crypto import decrypt, encrypt


def test_encrypt_decrypt_roundtrip(app):
    with app.app_context():
        for plaintext in ["s3cr3t-value", "", "中文与符号 !@#", "a" * 512]:
            ciphertext = encrypt(plaintext)
            assert isinstance(ciphertext, str)
            assert ciphertext != plaintext
            assert decrypt(ciphertext) == plaintext


def test_encrypt_is_nondeterministic(app):
    with app.app_context():
        first = encrypt("same-plaintext")
        second = encrypt("same-plaintext")
        assert first != second
        assert decrypt(first) == decrypt(second) == "same-plaintext"


def test_decrypt_with_wrong_key_fails(app, monkeypatch):
    with app.app_context():
        ciphertext = encrypt("bound-to-first-key")
        monkeypatch.setitem(app.config, "DATA_ENCRYPTION_KEY",
                            Fernet.generate_key().decode())
        with pytest.raises(InvalidToken):
            decrypt(ciphertext)


def test_encrypt_non_string_raises_type_error(app):
    with app.app_context():
        with pytest.raises(TypeError):
            encrypt(b"bytes-not-allowed")


def test_decrypt_invalid_token_raises(app):
    with app.app_context():
        with pytest.raises(InvalidToken):
            decrypt("not-a-valid-fernet-token")


def test_bytes_key_in_config_supported(app, monkeypatch):
    key = Fernet.generate_key()
    monkeypatch.setitem(app.config, "DATA_ENCRYPTION_KEY", key)
    with app.app_context():
        ciphertext = encrypt("bytes-key")
        assert decrypt(ciphertext) == "bytes-key"
