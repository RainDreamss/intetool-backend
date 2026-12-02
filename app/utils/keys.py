# app/utils/keys.py — 密钥解析：env → 本地持久化文件 → 自动生成（有条件）
#
# 设计原则（2026-12-03 配置统一一期定稿，决策记录见 TODO「配置统一」段）：
# - 密钥一律没有代码默认值。旧 config.py 的 SECRET_KEY 硬编码回退随公开仓库泄露，
#   根因就是「取不到时静默降级为公开默认值」——缺失必须要么生成并持久化，要么启动失败
# - SECRET_KEY 任何形态都可自动生成：最坏影响是重启后已签发 token 失效、重新登录
# - DATA_ENCRYPTION_KEY 仅在 DB_BACKEND=sqlite 时允许自动生成：它加密的是库内数据
#   （SSH 密码等），密钥必须与密文同生命周期。密钥文件放数据目录、随库走；
#   外部 MySQL 形态下数据在别处，本机生成的密钥一旦丢失（换机/容器重建）密文永久
#   不可解，因此拒绝启动、强制显式注入
import json
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet

KEYS_FILENAME = ".secret_keys"

_GENERATE_HINT = (
    'SECRET_KEY: python -c "import secrets; print(secrets.token_urlsafe(48))"；'
    'DATA_ENCRYPTION_KEY: python -c "from cryptography.fernet import Fernet; '
    'print(Fernet.generate_key().decode())"'
)


def _load_persisted(keys_file: Path) -> dict:
    if not keys_file.exists():
        return {}
    try:
        data = json.loads(keys_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        # 不静默重新生成：文件损坏时再生成 DATA_ENCRYPTION_KEY 会让既有密文悄悄变成
        # 永久不可解，必须让人来处置（修复文件或显式注入新密钥并接受数据作废）
        raise RuntimeError(
            f"密钥持久化文件 {keys_file} 存在但无法解析（{e}）。"
            f"请修复该文件，或在 .env 中显式注入 SECRET_KEY / DATA_ENCRYPTION_KEY。"
        )
    return data if isinstance(data, dict) else {}


def _validate_fernet_key(key: str, source: str) -> None:
    try:
        Fernet(key.encode() if isinstance(key, str) else key)
    except Exception:
        raise RuntimeError(
            f"DATA_ENCRYPTION_KEY（{source}）不是合法的 Fernet 密钥"
            f"（要求 32 字节 urlsafe base64）。生成方式：{_GENERATE_HINT}"
        )


def resolve_keys(settings) -> tuple:
    """返回 (secret_key, data_encryption_key)，必要时自动生成并持久化到数据目录。

    自动生成时以 " * App Bootstrap:" 前缀打印提示（与 create_app 现有引导输出同风格）。
    持久化文件为 <data_dir>/.secret_keys（JSON，0600），先写临时文件再原子替换。
    """
    data_dir = settings.resolved_dir("data_dir")
    keys_file = data_dir / KEYS_FILENAME
    persisted = _load_persisted(keys_file)
    generated = {}

    secret_key = settings.secret_key or persisted.get("SECRET_KEY")
    if not secret_key:
        secret_key = secrets.token_urlsafe(48)
        generated["SECRET_KEY"] = secret_key
        print(f" * App Bootstrap: SECRET_KEY 未配置，已自动生成并写入 {keys_file}"
              f"（重启后登录态不丢；生产/容器部署请在 .env 显式注入）")

    dek = settings.data_encryption_key or persisted.get("DATA_ENCRYPTION_KEY")
    dek_generated = False
    if not dek:
        if settings.db_backend != "sqlite":
            raise RuntimeError(
                f"DATA_ENCRYPTION_KEY 未配置，且 DB_BACKEND={settings.db_backend} 下禁止自动生成："
                f"该密钥加密数据库内存量数据，必须与数据同生命周期，本机生成的密钥在"
                f"换机/容器重建后会导致密文永久不可解。请生成后写入 .env 或环境变量。{_GENERATE_HINT}"
            )
        dek = Fernet.generate_key().decode()
        generated["DATA_ENCRYPTION_KEY"] = dek
        dek_generated = True
        print(f" * App Bootstrap: DATA_ENCRYPTION_KEY 未配置，已自动生成并写入 {keys_file}"
              f"（与 SQLite 库同生命周期；备份/迁移 database/ 时必须一并带走）")

    if generated:
        data_dir.mkdir(parents=True, exist_ok=True)
        merged = {**persisted, **generated}
        tmp = keys_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(keys_file)

    _validate_fernet_key(dek, "自动生成" if dek_generated else "来自 .env/持久化文件")
    return secret_key, dek
