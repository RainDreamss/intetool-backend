import os
import pandas as pd
import random
import string

def generate_password(length=12, with_special=True):
    if length < 8:
        raise ValueError("密码长度建议至少为 8")

    # 定义字符集
    lower = string.ascii_lowercase
    upper = string.ascii_uppercase
    digits = string.digits
    special = "!@#$%^&*()_+-="

    char_sets = [lower, upper, digits]
    if with_special:
        char_sets.append(special)

    # 每个字符类至少选一个
    password = [
        random.choice(lower),
        random.choice(upper),
        random.choice(digits)
    ]
    if with_special:
        password.append(random.choice(special))

    # 补充剩余字符
    remaining = length - len(password)
    all_chars = ''.join(char_sets)
    password += [random.choice(all_chars) for _ in range(remaining)]

    # 打乱顺序
    random.shuffle(password)
    return ''.join(password)

def get_pivot_table(df, column):
    """生成带 Total 的频次统计表"""
    pivot = df[column].value_counts().to_frame(name='count').reset_index()
    total_row = pd.DataFrame({column: ["Total"], "count": [pivot["count"].sum()]})
    return pd.concat([pivot, total_row], ignore_index=True)

def check_mod_time_to_clear_files(directory, nowtime, days_old):
    """清理过期文件（保留最近 N 天）"""
    removed_files = []
    if not os.path.exists(directory):
        return removed_files

    filelist = os.listdir(directory)
    if len(filelist) >= 10:
        for filename in filelist:
            file_path = os.path.join(directory, filename)
            if os.path.isfile(file_path):
                mod_time = os.path.getmtime(file_path)
                if mod_time < nowtime - days_old * 86400:
                    try:
                        os.remove(file_path)
                        removed_files.append(file_path)
                    except OSError:
                        pass
    return removed_files