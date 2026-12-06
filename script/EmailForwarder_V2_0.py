import imaplib,email
import os
from email.header import decode_header
import hmac,hashlib,base64,requests,json,urllib.parse,datetime,netifaces,time
import html2text
from bs4 import BeautifulSoup
from translate import Translator
import pandas as pd
import re,sys
from pathlib import Path

def getModulesVersion():
    return "v2.1.0"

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
    if sys.getsizeof(message) > 12000:
        message = message[:12000]+"...  \n\n<font color=red>send_ding_message:Message is too long. 超过接口限制触发强制截断</font>  \n"
    Now_Datetime = datetime.datetime.now()
    timestamp = str(round(Now_Datetime.timestamp() * 1000))
    if more_info:
        message += f"> ExecLoc: {getHostIP('ens34')}:{__file__}  \nDate: {Now_Datetime.strftime('%Y-%m-%d %H:%M:%S')}  \n"
    if at_mobiles and isinstance(at_mobiles, list):
        message+="> At："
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
            print("Message sent to DingTalk successfully!")
        else:
            print("Failed to send message to DingTalk: ",response.json()['errmsg'])
            print('Webhook:',webhook)
    else:   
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

# 太长，之后考虑拆散
def Forwarder(imap_server, imap_username, imap_password, df_forward_rules, df_shields_rules, bot_map, Send_Error_Webhook=None, Send_Error_Secret=None):
    h = html2text.HTML2Text()
    h.ignore_links = True
    h.ignore_images = True
    h.ignore_emphasis = True

    translator = Translator(to_lang="zh")
    mail = imaplib.IMAP4_SSL(imap_server)

    try:
        mail.login(imap_username, imap_password)
        mail.select('inbox')
        # 搜索未读邮件并获取邮件ID
        status, messages = mail.search(None, 'UNSEEN')
        if status != 'OK':
            # print()
            print("[INFO] No unread emails found")
            exit()
        message_ids = messages[0].split()
        print(f"[INFO] Found unread emails: {len(message_ids)}")
    except Exception as e:
        send_ding_message(title="Error",message=f"### 邮件服务器连接/邮件获取失败\n----\nIMAP_Server: {imap_server}  \nIMAP_User: {imap_username}  \n{e}  \n\n----\n",webhook=Send_Error_Webhook,secret=Send_Error_Secret)

    for msg_id in message_ids:
        try:
            # 获取邮件信息
            print(f"Email ID:{msg_id}")
            # print(f"[INFO] Start processing email ID: {msg_id}")
            status, msg_data = mail.fetch(msg_id, '(RFC822)')
            if status != 'OK':
                print(f"Failed to fetch message {msg_id}")
                continue
            # 解析邮件内容
            msg = email.message_from_bytes(msg_data[0][1])
            
            # 解析主题
            subject = safe_decode_header(msg['Subject'])
            # 解析发件人
            mail_from = email.utils.parseaddr(msg['From'])[1]
            # subject, encoding = decode_header(msg['Subject'])[0]
            # if isinstance(subject, bytes):
            #     subject = subject.decode(encoding or 'utf-8')
            # subject = subject.replace('\n', '').replace('\r', '')
            print("Subject：",subject)
            print("Mail From：",mail_from)
            print()

            # 解析收件人
            mail_to = msg['To']
            if mail_to:
                mail_to = safe_decode_header(mail_to)
                # if re.search(same_receivers, mail_to): 
                #     print("Skip forward this mail cause mail_to matched..")
                #     mail.store(msg_id, '+FLAGS', '\\Seen')
                #     continue

            # 解析抄送
            cc = msg['Cc']
            if cc:
                cc = safe_decode_header(cc)
                # if re.search(same_receivers, cc):
                #     print("Skip forward this mail cause cc matched..")
                #     mail.store(msg_id, '+FLAGS', '\\Seen')
                #     continue
            
            # 解析body
            body = None
            soup = None
            # if msg.is_multipart():
            #     for part in msg.walk():
            #         content_type = part.get_content_type()
            #         content_disposition = str(part.get('Content-Disposition'))
            #         if content_type == 'text/plain' and 'attachment' not in content_disposition:
            #             try:
            #                 body = part.get_payload(decode=True).decode()
            #             except:
            #                 body = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf-8')
            #             break
            #         elif content_type == 'text/html' and 'attachment' not in content_disposition:
            #             body = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf-8')
            #             break
            # else:
            #     content_type = msg.get_content_type()
            #     if content_type == 'text/plain':
            #         body = msg.get_payload(decode=True).decode()
            #     elif content_type == 'text/html':
            #         body = msg.get_payload(decode=True).decode(msg.get_content_charset() or 'utf-8') 
            #         # body = h.handle(str(soup))
            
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

            if body is None:
                body = f"Eamail_ID:{msg_id.decode('utf-8')},No plain text or HTML body found."
            soup = BeautifulSoup(body, 'html.parser')            

            # 按指定发件人来执行清洗规则，如阿里云邮件的footer等多余信息
            if 'aliyun' in mail_from:
                for span in soup.find_all('span', style=lambda value: value and "display: none;" in value):
                    span.decompose()
                for tag in soup.find_all(class_='email-footer'):
                    tag.decompose()
                for tag in soup.find_all(attrs={"rel": "noopener"}):
                    tag.decompose()
                for td in soup.find_all('td', style="background-color:#FF6A00;"):
                    td.decompose()
                body = h.handle(str(soup))
            elif 'volcengine' in mail_from:
                for tag in soup.find_all('div', style=lambda value: value and ("border-bottom: 1px solid #eaedf1;" in value or "border-top: 1px solid #eaedf1" in value)):
                    tag.decompose()
                body = h.handle(str(soup))
            else:
                if 'alibaba' in mail_from:
                    for tag in soup.find_all('table', attrs={"bgcolor":"#373d41","height":"48"}):
                        tag.decompose()
                # body = soup.get_text()
                lines = (line.strip() for line in soup.get_text().splitlines())
                body = '  \n'.join(line for line in lines if line)

            if not df_shields_rules.empty:
                is_shield = False
                for _, rule in df_shields_rules.iterrows():
                    if check_rule(mail_from, subject, soup.get_text(), mail_to, rule):
                        print("Action: Blocked, hit rule id: {rule['id']}")
                        is_shield = True
                        break
                if is_shield:
                    mail.store(msg_id, '+FLAGS', '\\Seen')
                    continue
                print("Action: Forward")

            for _, rule in df_forward_rules.iterrows():
                if check_rule(mail_from, subject, soup.get_text(), mail_to, rule):
                    print("HitRule: ",rule['rule_name'])
                    
                    bot = bot_map.get(rule['bot_id'])
                    if not bot:
                        print(f"[WARN] Bot ID {rule['bot_id']} not found in bot_map!")
                        continue
                    
                    webhook = bot['url']
                    secret = bot['secret'] if pd.notna(bot['secret']) else None
                    max_bytes = bot.get('max_message_bytes', 12000)
                    
                    if rule.get('enable_translator', False):
                        body_summary = body[:496] + '...'
                        if len(body) > 500: 
                            body_summary += '...'
                    else:
                        body_summary = body[:max_bytes]
                        if len(body) > max_bytes: 
                            body_summary += '...'
                    
                    message = f"### {subject}\n\n----\n<font size=1 color=gray>From: {mail_from}</font>\n\n----\n{body_summary}\n\n----\n"
                    # message = f"### {subject}\n\n----\n{body_summary}\n\n----\n"
                    if rule.get('enable_translator', False):
                        translation = translator.translate(body_summary)
                        message += f"{translation}\n\n----\n"
                    # print(rule['at_mobiles'])
                    send_ding_message(subject,message+f"> HitRule: {rule['rule_name']}  \nAccount: {imap_username}  \n",at_mobiles=rule['at_mobiles'],webhook=webhook,secret=secret)
                    if rule['is_break']:
                        break
            mail.store(msg_id, '+FLAGS', '\\Seen')
        except Exception as e:
            print(f"[ERROR] Error processing email id {msg_id.decode('utf-8')}: {str(e)}")
            send_ding_message('Error',f"### {imap_username}邮箱转发错误 \n\n----\nError processing email id {msg_id.decode('utf-8')}: {str(e)}.\n请自行检查邮件  \n\n-----\n",webhook=Send_Error_Webhook,secret=Send_Error_Secret)
            mail.store(msg_id, '+FLAGS', '\\Seen')
    mail.logout()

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
        send_ding_message('Error',f"### 运行错误\n\n----\n获取数据表失败:{e}  \n\n-----\n",Send_Error_Webhook,Send_Error_Secret)
        sys.exit(1)
    return data

if __name__ == '__main__':
    Send_Error_Webhook = os.getenv('DINGTALK_WEBHOOK_ERROR', '')
    Send_Error_Secret = os.getenv('DINGTALK_SECRET_ERROR', '')

    # 修复（2026-12-03）：第二参原误传 Send_Error_Webhook（同 V2 的笔误），应为 Send_Error_Secret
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
        print("-------------------------------------------------")
        print(f"[INFO] Processing mailbox: {mb['email_address']}")

        # 获取该邮箱的规则
        df_forward_rules = forward_rules_by_mailbox.get_group(mb["id"]) if mb["id"] in forward_rules_by_mailbox.groups else pd.DataFrame()
        df_shields_rules = shields_rules_by_mailbox.get_group(mb["id"]) if mb["id"] in shields_rules_by_mailbox.groups else pd.DataFrame()
        
        Forwarder(
            imap_server=mb['imap_server'],
            imap_username=mb['imap_username'],
            imap_password=mb['imap_password'],
            df_forward_rules=df_forward_rules,
            df_shields_rules=df_shields_rules,
            bot_map=bot_map,
            Send_Error_Webhook=Send_Error_Webhook,
            Send_Error_Secret=Send_Error_Secret
        )
        
        with ENGINE.begin() as conn:
            conn.execute(
                text("UPDATE mailbox_accounts SET last_check_at = :now WHERE id = :mid"),
                {"now": datetime.datetime.utcnow(), "mid": mb['id']}
            )
        print(f"[INFO] Updated last_check_at for mailbox ID {mb['id']}")
        
        
# TODO: 单个邮箱+try except
# TODO: 增加是否开启正则匹配字段