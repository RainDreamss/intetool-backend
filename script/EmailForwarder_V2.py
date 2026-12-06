import imaplib,email
import os
from email.header import decode_header
import hmac,hashlib,base64,requests,json,urllib.parse,datetime,netifaces
import html2text
from bs4 import BeautifulSoup
from translate import Translator
import pandas as pd
import re,sys
from pathlib import Path
import logging
import logging.handlers
import socket

def getModulesVersion():
    return "v2.2"

class EmailForwarderJSONFormatter(logging.Formatter):
    def format(self, record):
        # 创建日志条目字典，包含基本的日志信息
        log_entry = {
            "timestamp": datetime.datetime.fromtimestamp(record.created).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "lineno": record.lineno,
            "message": record.getMessage(),
        }
        reserved = {'name', 'msg', 'args', 'levelname', 'levelno', 'pathname',
                    'filename', 'module', 'lineno', 'funcName', 'created',
                    'msecs', 'relativeCreated', 'thread', 'threadName',
                    'process', 'processName', 'exc_info', 'exc_text', 'stack_info'}
        for key, value in record.__dict__.items():
            if key not in reserved and not key.startswith('_'):
                log_entry[key] = value
        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_entry, ensure_ascii=False)
    
def handle_global_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    
    logger.critical(
        "Unhandled exception in main thread",
        extra={'action': 'global_unhandled_exception'},
        exc_info=(exc_type, exc_value, exc_traceback)
    )    
    
def init_email_forwarder_logger():
    LOG_DIR = Path(__file__).parent.parent / "log"
    LOG_DIR.mkdir(exist_ok=True)
    LOG_FILE = LOG_DIR / "EmailForwarder.log"

    logger = logging.getLogger("EmailForwarder")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    handler = logging.handlers.RotatingFileHandler(
        LOG_FILE,
        maxBytes=10 * 1024 * 1024,  # 10MB
        backupCount=5,
        encoding='utf-8'
    )
    handler.setFormatter(EmailForwarderJSONFormatter())
    logger.addHandler(handler)
    return logger

logger = init_email_forwarder_logger()
sys.excepthook = handle_global_exception

# 清理并标准化编码名
def normalize_charset(cs):
    if not cs:
        return None
    cs = str(cs).strip().lower()
    # 常见别名映射
    alias_map = {
        'gb2312': 'gbk',
        'gb_2312': 'gbk',
        'gb18030': 'gb18030',
        'utf8': 'utf-8',
        'unicode-1-1-utf-8': 'utf-8'
    }
    return alias_map.get(cs, cs)

def safe_decode_header(header_value):
    if not header_value:
        return ""
    decoded_parts = decode_header(header_value)
    parts = []
    for part, enc in decoded_parts:
        if isinstance(part, bytes):
            # 使用与 safe_decode_payload 类似的逻辑处理编码
            part = safe_decode_payload(part, enc)
        else:
            part = str(part)
        parts.append(part)
    return ''.join(parts).replace('\n', '').replace('\r', '')

def safe_decode_payload(payload_bytes, declared_charset=None):
    if not payload_bytes:
        return ""
    charset = normalize_charset(declared_charset)
    # 尝试顺序：声明编码（但 gb2312 强制转 gbk） -> gbk -> utf-8 -> ignore
    candidates = []
    if charset:
        # 如果声明的是 gb2312，优先试 gbk（更兼容）
        if 'gb2312' in charset:
            candidates = ['gbk', 'gb18030', 'utf-8']
        else:
            candidates = [charset, 'gbk', 'gb18030', 'utf-8']
    else:
        candidates = ['utf-8', 'gbk', 'gb18030']
    for enc in candidates:
        try:
            return payload_bytes.decode(enc, errors='strict')
        except (UnicodeDecodeError, LookupError, TypeError):
            continue
    # 最终兜底：忽略错误
    return payload_bytes.decode('utf-8', errors='ignore')

def getHostIP(ifname):
    try:
        addrs = netifaces.ifaddresses(ifname)
        if netifaces.AF_INET in addrs:
            IP = addrs[netifaces.AF_INET][0]['addr']
        else:
            IP = "<IP_Address_Notfound>"
    except:
        IP = "<NIC_Interface_Notfound>"
    return IP
        
def send_ding_message(title,message,more_info=True,content_color=None,at_mobiles:list=None,is_at_all=False,webhook=None,secret=None,debug=False):
    # 当指定了secret和webhook参数时，以下默认配置不生效
    if (secret is None and webhook is None) or debug:
        # 不指定时默认发到如下
        webhook = os.getenv('DINGTALK_WEBHOOK', '')
        secret = os.getenv('DINGTALK_SECRET', '')
    encoded = message.encode('utf-8')
    if len(encoded) > 14000:
        message = encoded[:14000].decode('utf-8', errors='ignore') + "...  \n\n<font color=red>send_ding_message:Message is too long. Exceeding the limit triggers truncation.  \n</font>  \n"
    Now_Datetime = datetime.datetime.now()
    timestamp = str(round(Now_Datetime.timestamp() * 1000))
    if more_info:
        message += f"> ExecLoc: {getHostIP('ens34')}:{__file__}  \nDate: {Now_Datetime.strftime('%Y-%m-%d %H:%M:%S')}  \n"
    if at_mobiles and isinstance(at_mobiles, list):
        message+="> At: "
        for mobile in at_mobiles:
            message += f"@{mobile} "
    if content_color:
        message = f"<font color={content_color}>\n\n" + message + "</font>"
    if secret is not None and webhook is not None:
        secret_enc = secret.encode('utf-8')
        string_to_sign = '{}\n{}'.format(timestamp, secret)
        string_to_sign_enc = string_to_sign.encode('utf-8')
        hmac_code = hmac.new(secret_enc, string_to_sign_enc, digestmod=hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        url = webhook+'&timestamp='+timestamp+'&sign='+sign
    else:
        url = webhook
    headers = {'Content-Type': 'application/json'}
    data = {
        'msgtype': 'markdown',  
        'markdown': {'title':title,'text': message}, 
        'at': {
            'atMobiles': at_mobiles if at_mobiles else [],
            'isAtAll': is_at_all 
        }
    }
    response = requests.post(url, headers=headers, data=json.dumps(data))
    if response.status_code == 200:
        if response.json()['errcode'] == 0:
            logger.info(
                f"Message sent to DingTalk successfully!",
                extra={
                    'action': 'send_ding_message',
                    'status': 'success',
                    'webbook': webhook,
                    'data': data
                }
            )
            print("Message sent to DingTalk successfully!")
        else:
            error_msg = response.json()['errmsg']
            logger.error(
                f"Failed to send message to DingTalk: {e}",
                extra={
                    'action': 'send_ding_message',
                    'status': 'failed',
                    'webbook': webhook,
                    'data': data,
                    'response': error_msg
                },
                exc_info=True
            )
            print("Failed to send message to DingTalk: ",error_msg)
    else:   
        logger.error(
            f"Failed to send message to DingTalk: {e}",
            extra={
                'action': 'send_ding_message',
                'status': 'failed',
                'webbook': webhook,
                'data': data,
                'response': error_msg
            },
            exc_info=True
        )
        print("Failed to send message to DingTalk, status code:",response.status_code)
        # 发送邮件等冗余操作

def check_rule(mail_from, subject, body, mail_to, rule):
    # 检查发送者是否不包含
    if pd.notna(rule['from_not_contain']) and re.search(rule['from_not_contain'], mail_from, re.IGNORECASE):
        return False
    # 检查发送者是否包含
    if pd.notna(rule['from_contain']) and not re.search(rule['from_contain'], mail_from, re.IGNORECASE):
        return False
    # 检查主题是否不包含
    if pd.notna(rule['subject_not_contain']) and re.search(rule['subject_not_contain'], subject, re.IGNORECASE):
        return False
    # 检查主题是否包含
    if pd.notna(rule['subject_contain']) and not re.search(rule['subject_contain'], subject, re.IGNORECASE):
        return False
    # 检查正文是否不包含
    if pd.notna(rule['body_not_contain']) and re.search(rule['body_not_contain'], body, re.IGNORECASE | re.DOTALL):
        return False
    # 检查正文是否包含
    if pd.notna(rule['body_contain']) and not re.search(rule['body_contain'], body, re.IGNORECASE | re.DOTALL):
        return False
    # 检查发送者是否不包含
    if pd.notna(rule['to_not_contain']) and re.search(rule['to_not_contain'], mail_to, re.IGNORECASE):
        return False
    # 检查发送者是否包含
    if pd.notna(rule['to_contain']) and not re.search(rule['to_contain'], mail_to, re.IGNORECASE):
        return False
    # # 检查抄送是否不包含
    # if pd.notna(rule['']) and re.search(rule['to_not_contain'], , re.IGNORECASE):
    #     return False
    # # 检查抄送是否包含
    # if pd.notna(rule['cc_contain']) and not re.search(rule['cc_contain'], , re.IGNORECASE):
    #     return False
    return True

class EmailForwarder:
    def __init__(self, imap_server, imap_username, imap_password, df_forward_rules, df_shields_rules, bot_map, Send_Error_Webhook, Send_Error_Secret, select_inbox="inbox"):
        self.imap_server = imap_server
        self.imap_username = imap_username
        self.imap_password = imap_password
        self.df_forward_rules = df_forward_rules
        self.df_shields_rules = df_shields_rules
        self.bot_map = bot_map
        self.Send_Error_Webhook = Send_Error_Webhook
        self.Send_Error_Secret = Send_Error_Secret
        self.select_inbox = select_inbox
        self.mail = imaplib.IMAP4_SSL(self.imap_server)
        self.translator = Translator(to_lang="zh")
        
        # self.logger = logging.LoggerAdapter(
        #     logger, 
        #     {
        #         'imap_username': self.imap_username,
        #     }
        # )
    
    def _decode_email(self, email_id, msg_data):
        try:
            msg = email.message_from_bytes(msg_data[0][1])
            subject = safe_decode_header(msg['Subject'])
            mail_from = email.utils.parseaddr(msg['From'])[1]
            mail_to = msg.get('To', None)
            if mail_to:
                mail_to = safe_decode_header(mail_to)
            cc = msg.get('Cc', None)
            if cc:
                cc = safe_decode_header(cc)
            
            body = None
            if msg.is_multipart():
                for part in msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = str(part.get('Content-Disposition'))
                    if 'attachment' in content_disposition:
                        continue
                    if content_type in ('text/plain', 'text/html'):
                        payload = part.get_payload(decode=True)
                        if payload:
                            charset = part.get_content_charset()
                            body = safe_decode_payload(payload, charset)
                            break  # 优先取第一个文本部分
            else:
                content_type = msg.get_content_type()
                if content_type in ('text/plain', 'text/html'):
                    payload = msg.get_payload(decode=True)
                    charset = msg.get_content_charset()
                    body = safe_decode_payload(payload, charset)
            
            print("Subject: ",subject)
            print("Mail From: ",mail_from)
            # print("Body:",body)
            return {
                'email_id': email_id,
                'subject': subject,
                'from': mail_from,
                'to': mail_to,
                'cc': cc,
                'message': body
            }
        except Exception as e:
            logger.error(
                f"Failed to decode email: {e}",
                extra={
                    'action': 'decode_email',
                    'imap_username': self.imap_username,
                    'status': 'failed',
                    'email_id': email_id
                },
                exc_info=True
            )
            return None
            
    def _clean_mail_content(self,email_data):
        h = html2text.HTML2Text()
        h.ignore_links = True
        h.ignore_images = True
        h.ignore_emphasis = True

        body = email_data.get('message')
        if body is None or body == "":
            email_data['processed_message'] = f"Eamail_ID:{email_data['email_id']}, No plain text or HTML body found. Plese check the email content mannually."
            return email_data
        try:
            email_data['soup'] = None
            soup = BeautifulSoup(body, 'html.parser')            
            if 'aliyun' in email_data['from']:
                for span in soup.find_all('span', style=lambda value: value and "display: none;" in value):
                    span.decompose()
                for tag in soup.find_all(class_='email-footer'):
                    tag.decompose()
                for tag in soup.find_all(attrs={"rel": "noopener"}):
                    tag.decompose()
                for td in soup.find_all('td', style="background-color:#FF6A00;"):
                    td.decompose()
                body = h.handle(str(soup))
            elif 'volcengine' in email_data['from']:
                for tag in soup.find_all('div', style=lambda value: value and ("border-bottom: 1px solid #eaedf1;" in value or "border-top: 1px solid #eaedf1" in value)):
                    tag.decompose()
                body = h.handle(str(soup))
            elif 'aws.com' in email_data['from']:
                body = h.handle(str(soup))
            else:
                if 'alibaba' in email_data['from']:
                    for tag in soup.find_all('table', attrs={"bgcolor":"#373d41","height":"48"}):
                        tag.decompose()
                # body = soup.get_text()
                lines = (line.strip() for line in soup.get_text().splitlines())
                body = '  \n'.join(line for line in lines if line)
            email_data['processed_message'] = body
            email_data['soup'] = soup
            return email_data
        except Exception as e:
            logger.error(
                "Failed to clean email content",
                extra={
                    'action': 'clean_email_content',
                    'imap_username': self.imap_username,
                    'email_id': email_data['email_id'],
                    'email_subject': email_data['subject'],
                    'status': "failed"
                },
                exc_info=True
            )
            email_data['processed_message'] = f"Eamail_ID:{email_data['email_id']}, Failed to clean email content: {e}"
            return email_data
        
    # def _translate_text(self,text):
    #     pass

    def fetch_unseen_email(self) -> list:
        unseen_email_ids = []
        try:
            self.mail.login(self.imap_username, self.imap_password)
            self.mail.select(self.select_inbox)
            status, messages = self.mail.search(None, 'UNSEEN')
            if status != 'OK':
                logger.error(
                    f"Failed to fetch unseen emails: status is {status}",
                    extra={
                        'action': 'fetch_unseen_email_ids',
                        'status': 'failed'
                    }
                )
                print("[WARNING] Failed to fetch unseen emails")
            else:
                unseen_email_ids = messages[0].split()
                print(f"[INFO] Found unread emails: {len(unseen_email_ids)}")                
        except Exception as e:
            # self.mail.logout()
            logger.error(
                f"Failed to fetch unseen emails: {e}",
                extra={
                    'action': 'fetch_unseen_email_ids',
                    'imap_username': self.imap_username,
                    'status': 'failed'
                },
                exc_info=True
            )
            # send_ding_message(title="Error",message=f"### 邮件服务器连接失败\n----\nIMAP_Server: {self.imap_server}  \nIMAP_User: {self.imap_username}  \nError: {e}  \n\n----\n",webhook=self.Send_Error_Webhook,secret=self.Send_Error_Secret)
    
        email_data_list = []
        if len(unseen_email_ids) <= 0:
            return email_data_list
        for email_id in unseen_email_ids:
            try:
                email_id_decoded = email_id.decode()
                print(f"[INFO] Fetching email: {email_id}")
                print(f"Email ID: {email_id_decoded}")
                status, msg_data = self.mail.fetch(email_id, '(RFC822)')
                if status != 'OK':
                    print(f"[WARNING] Failed to fetch message {email_id_decoded}")
                    logger.error(
                        "Failed to fetch email",
                        extra={
                            'action': 'fetch_email',
                            'imap_username': self.imap_username,
                            'email_id': email_id_decoded,
                            'status': "failed"
                        }
                    )
                    self.mail.store(email_id, '+FLAGS', '\\Seen')
                    send_ding_message(title="Error",message=f"### 邮件获取失败，请自行检查邮件\n----\nIMAP_User: {self.imap_username}  \nEmail_ID: {email_id}  \nError:{e}  \n\n----\n",webhook=self.Send_Error_Webhook,secret=self.Send_Error_Secret)
                    continue
                
                self.mail.store(email_id, '+FLAGS', '\\Seen')
                email_data = self._decode_email(email_id_decoded,msg_data)
                if email_data:
                    processed_message = self._clean_mail_content(email_data)
                    email_data_list.append(processed_message)
            except (socket.timeout, ConnectionResetError, TimeoutError) as e:
                logger.warning(
                    "Temporary network error, keeping email unread",
                    extra={
                        'action': 'fetch_email',
                        'imap_username': self.imap_username,
                        'email_id': email_id_decoded,
                        'status': "failed"
                    },
                    exc_info=True
                )
                # 明确的网络/超时错误不标记为已读，下次重试
            except Exception as e:
                self.mail.store(email_id, '+FLAGS', '\\Seen')
                logger.error(
                    "Permanent processing error, marking as read",
                    extra={
                        'action': 'fetch_email',
                        'imap_username': self.imap_username,
                        'email_id': email_id_decoded,
                        'status': "failed"
                    },
                    exc_info=True
                )
                send_ding_message(title="Error",message=f"### 邮件获取失败，请自行检查邮件\n----\nIMAP_User: {self.imap_username}  \nEmail_ID: {email_id}  \nError:{e}  \n\n----\n",webhook=self.Send_Error_Webhook,secret=self.Send_Error_Secret)
        self.mail.logout()
        return email_data_list
    
    def forward_email(self,email_data_list):
        for email_data in email_data_list:
            try:
                # 屏蔽检索
                if not self.df_shields_rules.empty:
                    is_shield = False
                    for _, rule in self.df_shields_rules.iterrows():
                        if check_rule(email_data['from'], email_data['subject'], email_data['soup'].get_text(), email_data['to'], rule):
                            logger.info(
                                f"Blocked email id: {email_data['email_id']}",
                                extra={
                                    'action': 'block_email',
                                    'imap_username': self.imap_username,
                                    'email_id': email_data['email_id'],
                                    'email_subject': email_data['subject'],
                                    'status': "success",
                                    'rule_id': rule['id'],
                                }
                            )
                            print(f"Action: Blocked, hit rule id: {rule['id']}")
                            is_shield = True
                            break
                    if is_shield:
                        continue

                # 转发检索
                for _, rule in self.df_forward_rules.iterrows():
                    if check_rule(email_data['from'], email_data['subject'], email_data['soup'].get_text(), email_data['to'], rule):
                        print("HitRule: ",rule['rule_name'])
                        
                        bot = self.bot_map.get(rule['bot_id'])
                        if not bot:
                            print(f"[WARNING] Bot ID {rule['bot_id']} not found in bot_map!")
                            logger.error(
                                "Failed to forward email caused bot not found",
                                extra={
                                    'action': 'forward_email',
                                    'imap_username': self.imap_username,
                                    'email_id': email_data['email_id'],
                                    'status': "failed"
                                }
                            )
                            continue
                        
                        webhook = bot['url']
                        secret = bot['secret'] if pd.notna(bot['secret']) else None
                        max_bytes = bot.get('max_message_bytes', 14000)
                        processed_message_encoded = email_data['processed_message'].encode('utf-8')
                        
                        # print(email_data['processed_message'])
                        if rule.get('enable_translator', False):
                            body_summary = email_data['processed_message'][:496] + '...'
                            try :
                                translation = self.translator.translate(body_summary)
                                logger.info(
                                    f"Translated email: {translation}",
                                    extra={
                                        'action': 'translate_email',
                                        'imap_username': self.imap_username,
                                        'email_id': email_data['email_id'],
                                        'status': "success"
                                    }
                                )
                            except Exception as e:
                                logger.error(
                                    f"Failed to translate email: {e}",
                                    extra={
                                        'action': 'translate_email',
                                        'imap_username': self.imap_username,
                                        'email_id': email_data['email_id'],
                                        'status': "failed",
                                        'details': {
                                            "length": len(body_summary)
                                            }
                                    },
                                    exc_info=True
                                )
                                translation = "[WARNING] Failed to translate email"
                            translation_message_encode = translation.encode('utf-8') 
                            if len(processed_message_encoded) + len(translation_message_encode) > max_bytes:
                                body_summary = processed_message_encoded[:(max_bytes-len(translation_message_encode))].decode('utf-8', errors='ignore') + '...'
                            body_summary = body_summary+'\n\n----\n'+translation
                        else:
                            if len(processed_message_encoded) > max_bytes: 
                                body_summary = processed_message_encoded[:max_bytes].decode('utf-8', errors='ignore')
                            else:
                                body_summary = email_data['processed_message']
                        
                        message = f"### {email_data['subject']}\n\n----\n<font size=1 color=gray>From: {email_data['from']}</font>\n\n----\n{body_summary}\n\n----\n"
                        # message = f"### {subject}\n\n----\n{body_summary}\n\n----\n"
                        print("Message: \n",message)
                        logger.info(
                            f"Forwarded email id: {email_data['email_id']}",
                            extra={
                                'action': 'forward_email',
                                'imap_username': self.imap_username,
                                'email_id': email_data['email_id'],
                                'email_subject': email_data['subject'],
                                'status': "success",
                                'rule_id': rule['id']
                            }
                        )
                        send_ding_message(email_data['subject'],message+f"> HitRule: {rule['rule_name']}  \nAccount: {self.imap_username}  \n",at_mobiles=rule['at_mobiles'],webhook=webhook,secret=secret)
                        if rule['is_break']:
                            break
            except Exception as e:
                logger.error(
                    "Failed to forward email",
                    extra={
                        'action': 'forward_email',
                        'imap_username': self.imap_username,
                        'email_id': email_data['email_id'],
                        'status': "failed"
                    },
                    exc_info=True
                )

# ----------- 配置 -----------
# 数据库访问跟随后端统一配置（根目录 settings.py / .env，DB_BACKEND=sqlite|mysql），
# 不再写死 SQLite 路径；imap_password / bot url / bot secret 三列为 Fernet 密文，
# 加载后需解密（密钥解析与 app/utils/keys.py 同序：env → database/.secret_keys）
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
from settings import Settings               # noqa: E402
from config import build_db_uri             # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from cryptography.fernet import Fernet      # noqa: E402

_settings = Settings()
ENGINE = create_engine(build_db_uri("InteTool", _settings))


def _resolve_dek() -> str:
    if _settings.data_encryption_key:
        return _settings.data_encryption_key
    keys_file = _settings.resolved_dir("data_dir") / ".secret_keys"
    if keys_file.exists():
        persisted = json.loads(keys_file.read_text(encoding="utf-8"))
        if persisted.get("DATA_ENCRYPTION_KEY"):
            return persisted["DATA_ENCRYPTION_KEY"]
    raise RuntimeError("DATA_ENCRYPTION_KEY 未配置（.env 与 database/.secret_keys 均缺失），无法解密库内数据")


_FERNET = Fernet(_resolve_dek().encode())


def _decrypt(value):
    """解密单个值；None/NaN 原样返回（secret 列可空）"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return _FERNET.decrypt(str(value).encode()).decode()


TABLES = {
    "mailbox_accounts": """
        SELECT id, email_address, imap_server, imap_username, imap_password,
               is_active, last_check_at
        FROM mailbox_accounts
        WHERE is_active = 1
    """,
    "forward_rules": """
        SELECT id, rule_name, mailbox_id, exec_order, is_break, is_active,
               enable_translator, bot_id, at_mobiles,
               from_contain, from_not_contain,
               to_contain, to_not_contain,
               cc_contain, cc_not_contain,
               subject_contain, subject_not_contain,
               body_contain, body_not_contain
        FROM forward_rules
        WHERE is_active = 1
        ORDER BY mailbox_id, exec_order
    """,
    "shield_rules": """
        SELECT id, mailbox_id, end_time, is_active,
               from_contain, from_not_contain,
               to_contain, to_not_contain,
               cc_contain, cc_not_contain,
               subject_contain, subject_not_contain,
               body_contain, body_not_contain
        FROM shield_rules
        WHERE is_active = 1 AND end_time > :now
    """,
    "notification_bots": """
        SELECT id, name, bot_type, url, secret, max_message_bytes
        FROM notification_bots
    """
}

def load_tables(Send_Error_Webhook=None,Send_Error_Secret=None):
    """用 pandas 加载所有需要的表（引擎随 DB_BACKEND，SQLite/MySQL 通用）"""
    data = {}
    now = datetime.datetime.utcnow()  # 库内时间契约：naive UTC
    try:
        with ENGINE.connect() as conn:
            for name, query in TABLES.items():
                df = pd.read_sql_query(text(query), conn, params={"now": now})
                # 将空字符串转为 None（与 ORM 行为一致）
                df = df.where(pd.notnull(df), None)
                # 加密列解密（列均为密文存储，明文只在内存中使用）
                if name == "mailbox_accounts":
                    df["imap_password"] = df["imap_password"].map(_decrypt)
                elif name == "notification_bots":
                    df["url"] = df["url"].map(_decrypt)
                    df["secret"] = df["secret"].map(_decrypt)
                data[name] = df
                print(f"[INFO] Loaded {len(df)} rows from {name}")
    except Exception as e:
        logger.error(
            "Failed to load tables: {e}",
            extra={
                'action': 'load_tables',
                'status': 'failed'
            },
            exc_info=True
        )
        send_ding_message('Error',f"### 运行错误\n\n----\n获取数据表失败:{e}  \n\n-----\n",Send_Error_Webhook,Send_Error_Secret)
        sys.exit(1)
    return data

if __name__ == '__main__':
    Send_Error_Webhook = os.getenv('DINGTALK_WEBHOOK_ERROR', '')
    Send_Error_Secret = os.getenv('DINGTALK_SECRET_ERROR', '')

    # 修复（2026-12-03）：第二参原误传 Send_Error_Webhook，导致库读取失败时的
    # 钉钉告警签名错误、告警发不出去；应为 Send_Error_Secret
    data = load_tables(Send_Error_Webhook,Send_Error_Secret)
    mailboxes = data["mailbox_accounts"]
    forward_rules = data["forward_rules"]
    shield_rules = data["shield_rules"]
    bots = data["notification_bots"]
    forward_rules['at_mobiles'] = forward_rules['at_mobiles'].apply(
        lambda x: json.loads(x) if pd.notna(x) else None
    )
    # Dict = id -> bot info
    bot_map = {row["id"]: row.to_dict() for _, row in bots.iterrows()}
    forward_rules_by_mailbox = forward_rules.groupby("mailbox_id")
    shields_rules_by_mailbox = shield_rules.groupby("mailbox_id")
    
    for _, mb in mailboxes.iterrows():
        try:
            print("-------------------------------------------------")
            print(f"[INFO] Processing mailbox: {mb['email_address']}")

            # 获取该邮箱的规则
            df_forward_rules = forward_rules_by_mailbox.get_group(mb["id"]) if mb["id"] in forward_rules_by_mailbox.groups else pd.DataFrame()
            df_shields_rules = shields_rules_by_mailbox.get_group(mb["id"]) if mb["id"] in shields_rules_by_mailbox.groups else pd.DataFrame()
            
            InteToolForwarder = EmailForwarder(
                imap_server=mb['imap_server'],
                imap_username=mb['imap_username'],
                imap_password=mb['imap_password'],
                df_forward_rules=df_forward_rules,
                df_shields_rules=df_shields_rules,
                bot_map=bot_map,
                Send_Error_Webhook=Send_Error_Webhook,
                Send_Error_Secret=Send_Error_Secret
            )
            email_data_list = InteToolForwarder.fetch_unseen_email()
            InteToolForwarder.forward_email(email_data_list)
            
            with ENGINE.begin() as conn:
                conn.execute(
                    text("UPDATE mailbox_accounts SET last_check_at = :now WHERE id = :mid"),
                    {"now": datetime.datetime.utcnow(), "mid": mb['id']}
                )
            print(f"[INFO] Updated last_check_at for mailbox ID {mb['id']}")
        except Exception as e:
            logger.error(
                "Failed to process mailbox",
                extra={
                    'action': 'process_mailbox',
                    'mailbox_id': mb['id'],
                    'email_address': mb['email_address'],
                    'status': 'failed'
                },
                exc_info=True
            )
            
            send_ding_message(
                title="Mailbox Processing Failed",
                message=f"### 邮箱处理失败\n\n----\nIMAP_User: {mb['imap_username']}  \nError: {str(e)}  \n\n-----\n",
                webhook=Send_Error_Webhook,
                secret=Send_Error_Secret
            )
            continue
        
# TODO: 增加是否开启正则匹配字段
# TODO: 增加是否输出plain_text字段
# TODO: 统一通用截断函数
# def truncate_utf8(text: str, max_bytes: int) -> str:
#     """安全截断 UTF-8 文本至指定字节数"""
#     encoded = text.encode('utf-8')
#     if len(encoded) <= max_bytes:
#         return text
#     return encoded[:max_bytes].decode('utf-8', errors='ignore')
# TODO: 拆分翻译功能至独立方法