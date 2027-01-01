# app/services/email_poll_service.py
"""平台内置邮件轮询：历史脚本 EmailForwarder_V2.py 执行逻辑的平台化迁移（批次 B）。

原脚本已于 2026-12-12 退役删除（git 历史可溯）；下文「必改项/保留语义」
的对照基准即该脚本 v2.2 的行为规格。

入口 ``run_email_poll_cycle()`` 执行单轮完整轮询（读配置 -> 逐邮箱拉取转发 ->
状态落库）。调用方必须在 Flask app context 内调用（调度注册与测试负责包裹
context）；函数内部任何异常只记日志、绝不上抛，调度线程不能被打死。

相对外部 crontab 脚本的**必改项**（行为规格 §11）：
- IMAP / 钉钉 HTTP 均显式传超时；translate 库自身零超时，构造后给其
  provider session 注入默认 timeout（挂死端点会永久阻塞轮询线程）；
- 钉钉失败分支不再引用未定义的 e / error_msg（原脚本实际会 NameError）；
- 配置加载失败绝不 sys.exit；
- 页脚不泄漏主机 IP / 脚本路径，也不再依赖 env webhook / secret；
- 配置走 ORM / DAO（加密列经模型 property 解密），不再用 pandas / 裸 SQL；
- 兼容平台统一 logger，无文件 handler，不覆盖 sys.excepthook。

**保留语义**（§12，看着奇怪但有意为之，勿顺手修复）：
- \\Seen 在解码前标记（解码失败静默丢弃，防毒邮件死循环）；
- 规则匹配是正则 re.search + IGNORECASE，不是子串；
- cc 匹配列存在但从不参与匹配；
- 屏蔽规则匹配用 soup.get_text() 原文，转发正文用 processed_message 清洗文本；
- multipart 取第一个 text part，不优先 text/plain；
- 双重截断（bot.max_message_bytes + 钉钉 14000 字节硬顶）；
- 发送失败不重试。
"""
import base64
import datetime
import email as email_lib
import functools
import hashlib
import hmac
import imaplib
import json
import logging
import re
import socket
import urllib.parse
from email.header import decode_header
from email.utils import parseaddr

import html2text
import requests
import translate
from bs4 import BeautifulSoup

from app import db
from app.dao.scheduler_dao import SchedulerSettingsDAO
from app.models.email_forwarder import (
    ForwardRule,
    MailboxAccount,
    NotificationBot,
    ShieldRule,
)
from settings import Settings

logger = logging.getLogger("app.email_poll")

# 三个超时是协议级安全阀（默认值声明在 settings.py，经 Settings 读取；
# 模块级常量保留供现有调用点与测试引用）：
# - IMAP 连接若没有超时，坏网络会让单轮轮询永久挂起；调度器 max_instances=1
#   会让后续触发一直跳过，邮件轮询等于停摆；
# - 钉钉 HTTP 同理，且错误通知本身也走这条发送链路，不能无限等。
_settings = Settings()
IMAP_TIMEOUT_SECONDS = _settings.email_imap_timeout_seconds
DING_HTTP_TIMEOUT_SECONDS = _settings.email_ding_http_timeout_seconds

# translate 库（3.8.0）内部 HTTP 调用全部不带 timeout，端点挂起会永久阻塞
# 轮询线程（max_instances=1 下等于整个邮件轮询停摆），构造后注入此默认值
TRANSLATE_HTTP_TIMEOUT_SECONDS = _settings.email_translate_http_timeout_seconds

# 认证类失败退避（默认值声明在 settings.py，经 Settings 读取；模块级常量
# 保留供调用点与测试引用）。仅 IMAP 登录/认证阶段被服务器拒绝才计入：
# 第 n 次连续认证失败后 delay = min(base × 2^(n-1), cap) 秒。
EMAIL_BACKOFF_BASE_SECONDS = _settings.email_backoff_base_seconds
EMAIL_BACKOFF_CAP_SECONDS = _settings.email_backoff_cap_seconds

# 钉钉 markdown 单条消息的协议硬顶（与 bot.max_message_bytes 是两道独立限制）
DING_MESSAGE_HARD_LIMIT_BYTES = 14000

# last_error 摘要上限：避免异常长文本把 mailbox 列表响应撑大
LAST_ERROR_MAX_CHARS = 500

# 翻译输入摘要长度（保留原脚本语义：无论是否超长都拼 "..."）
TRANSLATE_SUMMARY_CHARS = 496


def _naive_utcnow():
    """库内 naive UTC 契约。"""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _error_summary(exc: BaseException) -> str:
    """异常摘要（last_error 落库与钉钉通知共用文本）。

    imaplib 异常的 args 常为 bytes（如 b'[AUTHENTICATIONFAILED] ...'），直接
    str() 会得到 b'' repr 并原样泄漏到前端（约定前端不做清洗），逐个 arg
    decode 后拼接。
    """
    if exc.args:
        parts = [arg.decode("utf-8", errors="replace") if isinstance(arg, bytes)
                 else str(arg) for arg in exc.args]
        text = " ".join(parts)
    else:
        text = str(exc)
    return text[:LAST_ERROR_MAX_CHARS]


class _IMAPAuthFailure(Exception):
    """IMAP 登录/认证阶段被服务器拒绝（可计入退避的失败标记）。

    包装原始异常，保证 last_error 摘要仍取原始异常文本，同时在邮箱级
    异常处理里能把它与网络/后续阶段失败区分开。
    """

    def __init__(self, original: Exception):
        super().__init__(_error_summary(original))
        self.original = original


def _is_imap_auth_rejection(exc: BaseException) -> bool:
    """登录阶段异常是否属于服务器认证/限流拒绝（计入退避）。

    判定依据（对齐 imaplib 异常层级与登录阶段调用点）：
    - 计入：imaplib.IMAP4.error（服务器对 LOGIN 命令回 NO/BAD，含授权码
      错误 [AUTHENTICATIONFAILED]、QQ「login frequency limited」限流拒绝）；
    - 不计入：imaplib.IMAP4.abort（连接被中断/EOF，属连接层故障）与
      OSError 族（socket.timeout / TimeoutError / ConnectionResetError /
      SSLError 等网络异常，避免网络抖动误触发退避惩罚）。
    """
    if isinstance(exc, (imaplib.IMAP4.abort, OSError)):
        return False
    return isinstance(exc, imaplib.IMAP4.error)


def _backoff_delay_seconds(consecutive_failures: int) -> int:
    """第 n 次连续认证失败后的退避秒数：min(base × 2^(n-1), cap)。"""
    n = max(1, consecutive_failures)
    delay = max(0, EMAIL_BACKOFF_BASE_SECONDS)
    remaining = n - 1
    while remaining > 0 and delay < EMAIL_BACKOFF_CAP_SECONDS:
        delay *= 2
        remaining -= 1
    return min(delay, EMAIL_BACKOFF_CAP_SECONDS)


# ---------------------------------------------------------------------------
# 邮件解码工具（与脚本逐字保持）
# ---------------------------------------------------------------------------

def _normalize_charset(cs):
    if not cs:
        return None
    cs = str(cs).strip().lower()
    alias_map = {
        "gb2312": "gbk",
        "gb_2312": "gbk",
        "gb18030": "gb18030",
        "utf8": "utf-8",
        "unicode-1-1-utf-8": "utf-8",
    }
    return alias_map.get(cs, cs)


def _safe_decode_header(header_value):
    if not header_value:
        return ""
    decoded_parts = decode_header(header_value)
    parts = []
    for part, enc in decoded_parts:
        if isinstance(part, bytes):
            part = _safe_decode_payload(part, enc)
        else:
            part = str(part)
        parts.append(part)
    return "".join(parts).replace("\n", "").replace("\r", "")


def _safe_decode_payload(payload_bytes, declared_charset=None):
    if not payload_bytes:
        return ""
    charset = _normalize_charset(declared_charset)
    # 尝试顺序（保留）：声明编码（gb2312 强制先试 gbk）-> gbk -> gb18030 -> utf-8
    if charset:
        if "gb2312" in charset:
            candidates = ["gbk", "gb18030", "utf-8"]
        else:
            candidates = [charset, "gbk", "gb18030", "utf-8"]
    else:
        candidates = ["utf-8", "gbk", "gb18030"]
    for enc in candidates:
        try:
            return payload_bytes.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError, TypeError):
            continue
    # 最终兜底：忽略错误
    return payload_bytes.decode("utf-8", errors="ignore")


# ---------------------------------------------------------------------------
# 规则匹配（规格 §5）
# ---------------------------------------------------------------------------

def _check_rule(mail_from, subject, body, mail_to, rule):
    """按脚本语义做正则匹配：re.search + IGNORECASE，body 另加 DOTALL。

    pd.notna(...) 改为 is not None：ORM 空值即 None。
    cc_contain / cc_not_contain 在脚本中被注释掉、从不参与匹配；迁移保持
    现状并在 docs 注明，不静默「修复」。
    """
    # 发送者
    if rule.from_not_contain is not None and re.search(
            rule.from_not_contain, mail_from, re.IGNORECASE):
        return False
    if rule.from_contain is not None and not re.search(
            rule.from_contain, mail_from, re.IGNORECASE):
        return False
    # 主题
    if rule.subject_not_contain is not None and re.search(
            rule.subject_not_contain, subject, re.IGNORECASE):
        return False
    if rule.subject_contain is not None and not re.search(
            rule.subject_contain, subject, re.IGNORECASE):
        return False
    # 正文（DOTALL）
    if rule.body_not_contain is not None and re.search(
            rule.body_not_contain, body, re.IGNORECASE | re.DOTALL):
        return False
    if rule.body_contain is not None and not re.search(
            rule.body_contain, body, re.IGNORECASE | re.DOTALL):
        return False
    # 收件人
    if rule.to_not_contain is not None and re.search(
            rule.to_not_contain, mail_to, re.IGNORECASE):
        return False
    if rule.to_contain is not None and not re.search(
            rule.to_contain, mail_to, re.IGNORECASE):
        return False
    # cc_* 列不参与匹配（源脚本对应代码被注释，保留现状）
    return True


# ---------------------------------------------------------------------------
# 钉钉发送（规格 §6 / §7，必改项 #2 #3 #6 #9）
# ---------------------------------------------------------------------------

def _send_ding_message(title, message, *, bot, at_mobiles=None,
                       is_at_all=False, more_info=True, content_color=None):
    """向指定 NotificationBot 发送 markdown。

    webhook / secret 只从 bot 取（无 env 回退）；发送失败不重试，只记录
    干净的错误日志（重写原脚本引用未定义 e / error_msg 的 NameError 分支）。
    """
    webhook = bot.url
    secret = bot.secret

    encoded = message.encode("utf-8")
    if len(encoded) > DING_MESSAGE_HARD_LIMIT_BYTES:
        message = (
            encoded[:DING_MESSAGE_HARD_LIMIT_BYTES].decode("utf-8", errors="ignore")
            + "...  \n\n<font color=red>send_ding_message:Message is too long. "
              "Exceeding the limit triggers truncation.  \n</font>  \n"
        )

    now = datetime.datetime.now()
    timestamp = str(round(now.timestamp() * 1000))
    if more_info:
        # 必改项 #6：不泄漏主机 IP / 文件路径，只留平台标识与时间
        message += (f"> Via: InteTool EmailForwarder  \n"
                    f"Date: {now.strftime('%Y-%m-%d %H:%M:%S')}  \n")
    if at_mobiles and isinstance(at_mobiles, list):
        message += "> At: "
        for mobile in at_mobiles:
            message += f"@{mobile} "
    if content_color:
        message = f"<font color={content_color}>\n\n" + message + "</font>"

    if secret is not None:
        # 加签算法与脚本逐字一致：
        # timestamp + HMAC-SHA256(secret, f"{timestamp}\n{secret}") -> base64 -> urlencode
        secret_enc = secret.encode("utf-8")
        string_to_sign = "{}\n{}".format(timestamp, secret)
        string_to_sign_enc = string_to_sign.encode("utf-8")
        hmac_code = hmac.new(secret_enc, string_to_sign_enc,
                             digestmod=hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        url = webhook + "&timestamp=" + timestamp + "&sign=" + sign
    else:
        url = webhook

    headers = {"Content-Type": "application/json"}
    data = {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": message},
        "at": {
            "atMobiles": at_mobiles if at_mobiles else [],
            "isAtAll": is_at_all,
        },
    }

    response = requests.post(
        url, headers=headers, data=json.dumps(data),
        timeout=DING_HTTP_TIMEOUT_SECONDS,
    )
    try:
        response_body = response.json()
    except ValueError:
        response_body = {}

    if response.status_code == 200 and response_body.get("errcode") == 0:
        logger.info(
            "Message sent to DingTalk successfully",
            extra={"action": "send_ding_message", "status": "success",
                   "bot_id": getattr(bot, "id", None)},
        )
    else:
        logger.error(
            "Failed to send message to DingTalk (status_code=%s, errcode=%s, errmsg=%s)",
            response.status_code, response_body.get("errcode"),
            response_body.get("errmsg"),
            extra={"action": "send_ding_message", "status": "failed",
                   "bot_id": getattr(bot, "id", None),
                   "http_status": response.status_code},
        )


def _send_error_notification(error_bot, title, message):
    """错误通知：未配置 error_notify_bot_id 时只记日志。"""
    if error_bot is None:
        logger.info("error notification skipped: error_notify_bot_id not configured")
        return
    try:
        _send_ding_message(title, message, bot=error_bot)
    except Exception:
        logger.exception("failed to send error notification")


# ---------------------------------------------------------------------------
# 每轮懒构造的翻译器
# ---------------------------------------------------------------------------

def _apply_session_timeout(translator) -> None:
    """给 translate 的 provider session 注入默认 timeout（幂等）。

    translate 库不提供超时参数且 _make_request 直接 session.get(...) 不传
    timeout；Session.get/post 最终都汇入 Session.request，故在实例层面用
    partial 绑定即可覆盖所有 provider，不触碰全局 socket 默认值。
    超时触发后走既有的翻译失败降级路径（占位文案，邮件照常转发）。
    """
    session = getattr(getattr(translator, "provider", None), "session", None)
    if session is None or isinstance(session.request, functools.partial):
        return
    session.request = functools.partial(
        session.request, timeout=TRANSLATE_HTTP_TIMEOUT_SECONDS)


class _TranslatorHolder:
    """每轮一个：仅当命中规则 enable_translator 时才构造 Translator。

    脚本按邮箱实例构造；平台改为每轮懒构造，避免没有翻译规则时的公网开销。
    """

    def __init__(self):
        self._translator = None

    def get(self):
        if self._translator is None:
            translator = translate.Translator(to_lang="zh")
            _apply_session_timeout(translator)
            self._translator = translator
        return self._translator


# ---------------------------------------------------------------------------
# 单邮箱执行器（对应脚本 EmailForwarder 类）
# ---------------------------------------------------------------------------

class _MailboxProcessor:
    def __init__(self, mailbox, forward_rules, shield_rules, bot_map,
                 error_bot, translator_holder):
        self.mailbox = mailbox
        self.forward_rules = forward_rules
        self.shield_rules = shield_rules
        self.bot_map = bot_map
        self.error_bot = error_bot
        self.translator_holder = translator_holder
        self._network_error = None
        # 本轮 IMAP 登录是否成功（成功即清零认证退避计数，即便后续阶段失败）
        self.login_succeeded = False

    # -- 解码 / 清洗（规格 §4） --

    def _decode_email(self, email_id, msg_data):
        try:
            msg = email_lib.message_from_bytes(msg_data[0][1])
            subject = _safe_decode_header(msg["Subject"])
            mail_from = parseaddr(msg["From"])[1]
            mail_to = msg.get("To", None)
            if mail_to:
                mail_to = _safe_decode_header(mail_to)
            cc = msg.get("Cc", None)
            if cc:
                cc = _safe_decode_header(cc)

            body = None
            if msg.is_multipart():
                for part in msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = str(part.get("Content-Disposition"))
                    if "attachment" in content_disposition:
                        continue
                    if content_type in ("text/plain", "text/html"):
                        payload = part.get_payload(decode=True)
                        if payload:
                            body = _safe_decode_payload(
                                payload, part.get_content_charset())
                            break  # 保留：取第一个文本部分，不优先 text/plain
            else:
                content_type = msg.get_content_type()
                if content_type in ("text/plain", "text/html"):
                    payload = msg.get_payload(decode=True)
                    body = _safe_decode_payload(payload, msg.get_content_charset())

            return {
                "email_id": email_id,
                "subject": subject,
                "from": mail_from,
                "to": mail_to,
                "cc": cc,
                "message": body,
            }
        except Exception:
            logger.exception(
                "Failed to decode email",
                extra={"action": "decode_email",
                       "imap_username": self.mailbox.imap_username,
                       "status": "failed", "email_id": email_id},
            )
            return None

    def _clean_mail_content(self, email_data):
        h = html2text.HTML2Text()
        h.ignore_links = True
        h.ignore_images = True
        h.ignore_emphasis = True

        body = email_data.get("message")
        if body is None or body == "":
            email_data["processed_message"] = (
                f"Eamail_ID:{email_data['email_id']}, No plain text or HTML body "
                "found. Plese check the email content mannually."
            )
            return email_data
        try:
            email_data["soup"] = None
            soup = BeautifulSoup(body, "html.parser")
            if "aliyun" in email_data["from"]:
                for span in soup.find_all(
                        "span", style=lambda value: value and "display: none;" in value):
                    span.decompose()
                for tag in soup.find_all(class_="email-footer"):
                    tag.decompose()
                for tag in soup.find_all(attrs={"rel": "noopener"}):
                    tag.decompose()
                for td in soup.find_all("td", style="background-color:#FF6A00;"):
                    td.decompose()
                body = h.handle(str(soup))
            elif "volcengine" in email_data["from"]:
                for tag in soup.find_all(
                        "div", style=lambda value: value and (
                            "border-bottom: 1px solid #eaedf1;" in value
                            or "border-top: 1px solid #eaedf1" in value)):
                    tag.decompose()
                body = h.handle(str(soup))
            elif "aws.com" in email_data["from"]:
                body = h.handle(str(soup))
            else:
                if "alibaba" in email_data["from"]:
                    for tag in soup.find_all(
                            "table", attrs={"bgcolor": "#373d41", "height": "48"}):
                        tag.decompose()
                lines = (line.strip() for line in soup.get_text().splitlines())
                body = "  \n".join(line for line in lines if line)
            email_data["processed_message"] = body
            email_data["soup"] = soup
            return email_data
        except Exception as e:
            logger.exception(
                "Failed to clean email content",
                extra={"action": "clean_email_content",
                       "imap_username": self.mailbox.imap_username,
                       "email_id": email_data["email_id"],
                       "email_subject": email_data["subject"],
                       "status": "failed"},
            )
            email_data["processed_message"] = (
                f"Eamail_ID:{email_data['email_id']}, Failed to clean email content: {e}"
            )
            return email_data

    # -- 拉取未读（规格 §2） --

    def fetch_unseen_email(self):
        mail = imaplib.IMAP4_SSL(
            self.mailbox.imap_server, timeout=IMAP_TIMEOUT_SECONDS)
        email_data_list = []
        try:
            # 登录单独成段：只有服务器对 LOGIN 的认证/限流拒绝才包成
            # _IMAPAuthFailure 计入退避，其余异常（网络/超时）原样上抛
            try:
                mail.login(self.mailbox.imap_username, self.mailbox.imap_password)
            except Exception as e:
                logger.exception(
                    "Failed to connect/search IMAP inbox",
                    extra={"action": "fetch_unseen_email_ids",
                           "imap_username": self.mailbox.imap_username,
                           "status": "failed"},
                )
                if _is_imap_auth_rejection(e):
                    raise _IMAPAuthFailure(e) from e
                raise
            self.login_succeeded = True
            try:
                mail.select("inbox")
                status, messages = mail.search(None, "UNSEEN")
            except Exception:
                logger.exception(
                    "Failed to connect/search IMAP inbox",
                    extra={"action": "fetch_unseen_email_ids",
                           "imap_username": self.mailbox.imap_username,
                           "status": "failed"},
                )
                raise

            if status != "OK":
                logger.error(
                    "Failed to fetch unseen emails: status is %s", status,
                    extra={"action": "fetch_unseen_email_ids",
                           "imap_username": self.mailbox.imap_username,
                           "status": "failed"},
                )
                raise RuntimeError(f"IMAP SEARCH returned status {status}")

            unseen_email_ids = messages[0].split()
            if not unseen_email_ids:
                return email_data_list

            for email_id in unseen_email_ids:
                email_id_decoded = email_id.decode()
                try:
                    status, msg_data = mail.fetch(email_id, "(RFC822)")
                    if status != "OK":
                        # 必改项 #4：原脚本此处引用未定义的 e，实际会 NameError
                        logger.error(
                            "Failed to fetch email",
                            extra={"action": "fetch_email",
                                   "imap_username": self.mailbox.imap_username,
                                   "email_id": email_id_decoded,
                                   "status": "failed"},
                        )
                        mail.store(email_id, "+FLAGS", "\\Seen")
                        _send_error_notification(
                            self.error_bot, "Error",
                            "### 邮件获取失败，请自行检查邮件\n----\n"
                            f"IMAP_User: {self.mailbox.imap_username}  \n"
                            f"Email_ID: {email_id_decoded}  \n"
                            f"Error: IMAP FETCH returned status {status}  \n\n----\n",
                        )
                        continue

                    # 保留：\Seen 先于解码标记。解码失败邮件会被静默丢弃（已读），
                    # 这是防毒邮件死循环的有意取舍（规格 §12）。
                    mail.store(email_id, "+FLAGS", "\\Seen")
                    email_data = self._decode_email(email_id_decoded, msg_data)
                    if email_data:
                        email_data_list.append(self._clean_mail_content(email_data))
                except (socket.timeout, ConnectionResetError, TimeoutError) as e:
                    # 保留：网络类异常不标已读，下一轮重试。记录到邮箱级失败，
                    # 本轮已拉取邮件仍会转发，随后再向 last_error 汇报。
                    logger.warning(
                        "Temporary network error, keeping email unread",
                        extra={"action": "fetch_email",
                               "imap_username": self.mailbox.imap_username,
                               "email_id": email_id_decoded,
                               "status": "failed"},
                        exc_info=True,
                    )
                    self._network_error = e
                except Exception as e:
                    mail.store(email_id, "+FLAGS", "\\Seen")
                    logger.exception(
                        "Permanent processing error, marking as read",
                        extra={"action": "fetch_email",
                               "imap_username": self.mailbox.imap_username,
                               "email_id": email_id_decoded,
                               "status": "failed"},
                    )
                    _send_error_notification(
                        self.error_bot, "Error",
                        "### 邮件获取失败，请自行检查邮件\n----\n"
                        f"IMAP_User: {self.mailbox.imap_username}  \n"
                        f"Email_ID: {email_id_decoded}  \n"
                        f"Error: {_error_summary(e)}  \n\n----\n",
                    )
            return email_data_list
        finally:
            # 必改项 #8：无论成功/失败都 logout，避免连接泄漏
            try:
                mail.logout()
            except Exception:
                logger.warning(
                    "Failed to logout IMAP connection",
                    extra={"action": "imap_logout",
                           "imap_username": self.mailbox.imap_username},
                )

    # -- 规则匹配 + 转发（规格 §5/§6/§7） --

    def forward_email(self, email_data_list):
        for email_data in email_data_list:
            try:
                # 屏蔽匹配固定用 soup.get_text() 原文；转发正文用 processed_message
                source_text = email_data["soup"].get_text()

                # 屏蔽规则先查
                if self.shield_rules:
                    is_shield = False
                    for rule in self.shield_rules:
                        if _check_rule(email_data["from"], email_data["subject"],
                                       source_text, email_data["to"], rule):
                            logger.info(
                                "Blocked email id: %s", email_data["email_id"],
                                extra={"action": "block_email",
                                       "imap_username": self.mailbox.imap_username,
                                       "email_id": email_data["email_id"],
                                       "email_subject": email_data["subject"],
                                       "status": "success", "rule_id": rule.id},
                            )
                            is_shield = True
                            break
                    if is_shield:
                        continue

                # 转发规则按 exec_order 逐条
                for rule in self.forward_rules:
                    if not _check_rule(email_data["from"], email_data["subject"],
                                       source_text, email_data["to"], rule):
                        continue

                    bot = self.bot_map.get(rule.bot_id)
                    if bot is None:
                        logger.error(
                            "Failed to forward email caused bot not found",
                            extra={"action": "forward_email",
                                   "imap_username": self.mailbox.imap_username,
                                   "email_id": email_data["email_id"],
                                   "status": "failed", "rule_id": rule.id},
                        )
                        continue

                    processed_message_encoded = email_data["processed_message"].encode("utf-8")

                    if rule.enable_translator:
                        body_summary = (
                            email_data["processed_message"][:TRANSLATE_SUMMARY_CHARS] + "...")
                        try:
                            translation = self.translator_holder.get().translate(body_summary)
                            logger.info(
                                "Translated email: %s", translation,
                                extra={"action": "translate_email",
                                       "imap_username": self.mailbox.imap_username,
                                       "email_id": email_data["email_id"],
                                       "status": "success"},
                            )
                        except Exception as e:
                            logger.exception(
                                "Failed to translate email: %s", e,
                                extra={"action": "translate_email",
                                       "imap_username": self.mailbox.imap_username,
                                       "email_id": email_data["email_id"],
                                       "status": "failed",
                                       "details": {"length": len(body_summary)}},
                            )
                            translation = "[WARNING] Failed to translate email"
                        translation_message_encode = translation.encode("utf-8")
                        if (len(processed_message_encoded) + len(translation_message_encode)
                                > bot.max_message_bytes):
                            body_summary = processed_message_encoded[
                                :(bot.max_message_bytes - len(translation_message_encode))
                            ].decode("utf-8", errors="ignore") + "..."
                        body_summary = body_summary + "\n\n----\n" + translation
                    else:
                        if len(processed_message_encoded) > bot.max_message_bytes:
                            body_summary = processed_message_encoded[
                                :bot.max_message_bytes
                            ].decode("utf-8", errors="ignore")
                        else:
                            body_summary = email_data["processed_message"]

                    message = (
                        f"### {email_data['subject']}\n\n----\n"
                        f"<font size=1 color=gray>From: {email_data['from']}</font>\n\n"
                        f"----\n{body_summary}\n\n----\n"
                    )
                    logger.info(
                        "Forwarded email id: %s", email_data["email_id"],
                        extra={"action": "forward_email",
                               "imap_username": self.mailbox.imap_username,
                               "email_id": email_data["email_id"],
                               "email_subject": email_data["subject"],
                               "status": "success", "rule_id": rule.id},
                    )
                    _send_ding_message(
                        email_data["subject"],
                        message + f"> HitRule: {rule.rule_name}  \n"
                                  f"Account: {self.mailbox.imap_username}  \n",
                        bot=bot, at_mobiles=rule.at_mobiles,
                    )
                    if rule.is_break:
                        break
            except Exception:
                # 保留：单邮件异常仅 log，不发钉钉，继续下一封
                logger.exception(
                    "Failed to forward email",
                    extra={"action": "forward_email",
                           "imap_username": self.mailbox.imap_username,
                           "email_id": email_data.get("email_id"),
                           "status": "failed"},
                )

    def run(self):
        email_data_list = self.fetch_unseen_email()
        self.forward_email(email_data_list)
        # 网络类异常保留未读、下轮重试；本轮已拉取的邮件转发完成后再向邮箱级
        # 失败通道汇报（写 last_error + 防刷屏通知）。
        if self._network_error is not None:
            raise self._network_error


# ---------------------------------------------------------------------------
# 配置加载与邮箱级事务（后台任务分段落库模式）
# ---------------------------------------------------------------------------

def _group_by_mailbox(rules):
    grouped = {}
    for rule in rules:
        grouped.setdefault(rule.mailbox_id, []).append(rule)
    return grouped


def _load_error_bot(bot_id):
    if bot_id is None:
        return None
    return db.session.get(NotificationBot, bot_id)


def _process_mailbox(mailbox, forward_rules, shield_rules, bot_map,
                     error_bot, translator_holder):
    """单邮箱独立事务：成功清 last_error/退避计数，失败写 last_error + 防刷屏通知。

    认证类失败（_IMAPAuthFailure）额外累加 auth_fail_count 并写 next_retry_at
    （now + 退避延迟）；网络/超时及后续阶段失败不计入退避，但若本轮登录
    已成功则清零既有退避计数（成功登录即清零）。
    """
    previous_error = mailbox.last_error
    processor = _MailboxProcessor(
        mailbox, forward_rules, shield_rules, bot_map, error_bot, translator_holder)
    try:
        processor.run()
    except Exception as e:
        is_auth_failure = isinstance(e, _IMAPAuthFailure)
        original_exc = e.original if is_auth_failure else e
        error_text = _error_summary(original_exc)
        try:
            db.session.rollback()
        except Exception:
            logger.exception("Failed to rollback session after mailbox failure")

        mailbox.last_error = error_text
        if is_auth_failure:
            fail_count = (mailbox.auth_fail_count or 0) + 1
            delay_seconds = _backoff_delay_seconds(fail_count)
            mailbox.auth_fail_count = fail_count
            mailbox.next_retry_at = (
                _naive_utcnow() + datetime.timedelta(seconds=delay_seconds))
        elif processor.login_succeeded:
            mailbox.auth_fail_count = 0
            mailbox.next_retry_at = None
        db.session.add(mailbox)
        db.session.commit()

        logger.exception(
            "Failed to process mailbox",
            extra={"action": "process_mailbox", "mailbox_id": mailbox.id,
                   "email_address": mailbox.email_address, "status": "failed"},
        )
        # 防刷屏：仅当从无错误变为有错误，或错误文本变化时通知一次
        if (not previous_error) or previous_error != error_text:
            _send_error_notification(
                error_bot, "Mailbox Processing Failed",
                "### 邮箱处理失败\n\n----\n"
                f"IMAP_User: {mailbox.imap_username}  \n"
                f"Error: {error_text}  \n\n-----\n",
            )
        return

    mailbox.last_check_at = _naive_utcnow()
    mailbox.last_error = None
    mailbox.auth_fail_count = 0
    mailbox.next_retry_at = None
    db.session.add(mailbox)
    db.session.commit()
    logger.info(
        "Mailbox poll completed",
        extra={"action": "process_mailbox", "mailbox_id": mailbox.id,
               "email_address": mailbox.email_address, "status": "success"},
    )


# ---------------------------------------------------------------------------
# 单轮入口
# ---------------------------------------------------------------------------

def run_email_poll_cycle():
    """执行单轮完整轮询；必须在 app context 内调用；异常只 log 不外抛。"""
    try:
        settings = SchedulerSettingsDAO.get_settings()
        # 无配置行按出厂默认解析（enabled=true、无错误 bot），与
        # GET /api/scheduler/settings 及 register_email_poll_job 的口径一致
        if settings is not None and not settings.email_poll_enabled:
            logger.info("email poll skipped: disabled by scheduler settings")
            return

        error_bot_id = settings.error_notify_bot_id if settings is not None else None

        try:
            mailboxes = MailboxAccount.query.filter_by(is_active=True).all()
            forward_rules = (
                ForwardRule.query.filter_by(is_active=True)
                .order_by(ForwardRule.mailbox_id, ForwardRule.exec_order)
                .all()
            )
            shield_rules = ShieldRule.query.filter(
                ShieldRule.is_active.is_(True),
                ShieldRule.end_time > _naive_utcnow(),
            ).all()
            bots = NotificationBot.query.all()
        except Exception as e:
            # 配置加载失败本轮放弃；绝不 sys.exit（会杀 gunicorn worker）
            logger.exception("Failed to load email poll configuration")
            try:
                db.session.rollback()
            except Exception:
                logger.exception("Failed to rollback session after config load failure")
            try:
                config_error_bot = _load_error_bot(error_bot_id)
            except Exception:
                logger.exception("Failed to load error notify bot")
                config_error_bot = None
            _send_error_notification(
                config_error_bot, "Email Poll Configuration Failed",
                "### 运行错误\n\n----\n"
                f"获取数据表失败:{e}  \n\n-----\n",
            )
            return

        bot_map = {bot.id: bot for bot in bots}
        error_bot = bot_map.get(error_bot_id) if error_bot_id is not None else None
        if error_bot_id is not None and error_bot is None:
            logger.warning(
                "error notify bot id %s not found; errors will be logged only",
                error_bot_id)

        forward_rules_by_mailbox = _group_by_mailbox(forward_rules)
        shield_rules_by_mailbox = _group_by_mailbox(shield_rules)
        translator_holder = _TranslatorHolder()

        now = _naive_utcnow()
        for mailbox in mailboxes:
            # 认证失败退避期：跳过且不建 IMAP 连接；跳过不算错误、不通知、
            # 不更新 last_check_at / last_error（退避期 last_check_at 停滞属预期）
            if mailbox.next_retry_at is not None and now < mailbox.next_retry_at:
                logger.info(
                    "Mailbox skipped: auth backoff active",
                    extra={"action": "process_mailbox", "mailbox_id": mailbox.id,
                           "email_address": mailbox.email_address,
                           "status": "skipped"},
                )
                continue
            _process_mailbox(
                mailbox,
                forward_rules_by_mailbox.get(mailbox.id, []),
                shield_rules_by_mailbox.get(mailbox.id, []),
                bot_map,
                error_bot,
                translator_holder,
            )
    except Exception:
        # 兜底：单轮任何异常都不能打死调度线程
        logger.exception("email poll cycle failed",
                         extra={"action": "email_poll_cycle", "status": "failed"})