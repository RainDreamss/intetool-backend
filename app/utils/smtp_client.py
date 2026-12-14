# app/utils/smtp_client.py — 纯 stdlib SMTP 发信工具（无 Flask 依赖）
import logging
import smtplib
import socket
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr

logger = logging.getLogger("app.smtp")

DEFAULT_SMTP_TIMEOUT = 10.0


class SmtpSendError(Exception):
    """发信失败，message 为中文用户可见错误（绝不包含密码）。"""


@dataclass
class SmtpConfig:
    host: str
    port: int
    security_mode: str
    username: str
    password: str
    from_name: str | None = None


def send_email(
    config: SmtpConfig,
    to_addrs: list[str],
    subject: str,
    text_body: str,
    html_body: str | None = None,
    timeout: float = DEFAULT_SMTP_TIMEOUT,
) -> None:
    """同步发送一封邮件；失败统一抛 SmtpSendError（消息不含密码）。"""
    msg = EmailMessage()
    msg['From'] = (formataddr((config.from_name, config.username))
                   if config.from_name else config.username)
    msg['To'] = to_addrs
    msg['Subject'] = subject
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype='html')

    server = None
    try:
        if config.security_mode == 'ssl':
            server = smtplib.SMTP_SSL(config.host, config.port, timeout=timeout)
        else:
            server = smtplib.SMTP(config.host, config.port, timeout=timeout)
            if config.security_mode == 'starttls':
                server.starttls()
        server.login(config.username, config.password)
        server.send_message(msg)
    # 异常映射注意顺序：SMTPException 是 OSError 的子类，细分类型必须排在
    # 泛化类型之前，否则「收件人被拒」会被误报成「无法连接服务器」
    except smtplib.SMTPAuthenticationError as exc:
        raise SmtpSendError("SMTP 认证失败，请检查用户名与密码/授权码") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise SmtpSendError("收件人地址被 SMTP 服务器拒绝，请检查用户邮箱是否正确") from exc
    except smtplib.SMTPSenderRefused as exc:
        raise SmtpSendError("发件地址被 SMTP 服务器拒绝，请检查发信账号配置") from exc
    except smtplib.SMTPServerDisconnected as exc:
        raise SmtpSendError(
            f"无法连接 SMTP 服务器：{config.host}:{config.port}") from exc
    except smtplib.SMTPException as exc:
        # 服务器侧拒绝（内容/大小/频率等），透传服务器响应便于排查；不含本地凭证
        raise SmtpSendError(f"SMTP 服务器拒绝发送：{exc}") from exc
    except (socket.timeout, TimeoutError) as exc:
        raise SmtpSendError("SMTP 连接超时") from exc
    except (ConnectionRefusedError, OSError) as exc:
        raise SmtpSendError(
            f"无法连接 SMTP 服务器：{config.host}:{config.port}") from exc
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:  # noqa: BLE001 — 收尾失败不影响发送结果
                try:
                    server.close()
                except Exception:  # noqa: BLE001
                    pass

    # 只记收件人与主题，绝不记正文与密码
    logger.info("SMTP email sent to=%s subject=%s", to_addrs, subject)