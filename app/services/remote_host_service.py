import paramiko
import io
import re
import math
import shlex
from typing import Optional, Dict, Any, List, Tuple
from contextlib import contextmanager

from flask import current_app

from app.dao.remote_hosts_dao import RemoteHostDAO
from app.utils.hosts_parser import is_valid_ipv4, parse_hosts_content, parse_hosts_input
from app.utils.audit_logger import log_user_action
from app.exceptions import (
    SSHAuthError, SSHConnectionError, ConflictError,
    ResourceNotFoundError, ValidationError
)

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.schemas.remote_host_schema import (
    RemoteHostCreateRequest,
    RemoteHostUpdateRequest,
    RemoteHostResponse
)
from app import db

# def _escape_awk_string(s: str) -> str:
#     """将字符串安全转义，用于 awk 中的字符串字面量（避免注入）"""
#     if not isinstance(s, str):
#         return ""
#     # 转义反斜杠和双引号
#     return s.replace("\\", "\\\\").replace('"', '\\"')


class RemoteHostService:

    # ==================== SSH 工具方法 ====================
    @staticmethod
    @contextmanager
    def _ssh_connection_from_id(host_id: int):
        """
        根据 host_id 建立 SSH 连接（自动从 DB 获取凭证）

        异常语义（重要，勿改回单个 try）：
          - **建连阶段**的 paramiko / 网络故障 -> SSHAuthError(400) / SSHConnectionError(503)
          - **with 块体内**抛出的一切异常（ResourceNotFoundError、ConflictError、
            hosts 解析错误、以及真正的代码 bug）原样穿透，不被包装。

        原实现把 `yield ssh` 放在 try 内部，并配了一个 `except Exception` 兜底，
        导致体内异常全部被伪装成 SSHConnectionError("Unexpected connection error")
        —— 真实的 404/409 在客户端看起来变成「SSH 连接失败」，代码 bug 也被掩盖。
        因此这里拆成两个独立 try：第一个只包 ssh.connect()，第二个只配 finally 做释放。
        """
        remote = RemoteHostDAO._get_remote_host_model_by_id(host_id)
        if not remote:
            raise ResourceNotFoundError("RemoteHost", host_id)

        # 认证参数在建连前准备完毕：密钥解析失败属业务校验错误（400），
        # 不应落入下方建连阶段的 paramiko 异常映射。
        connect_kwargs = {
            "hostname": remote.host,
            "username": remote.username,
            "port": remote.port or 22,
            "timeout": current_app.config["SSH_CONNECT_TIMEOUT_SECONDS"],
        }
        if (remote.auth_type or 'password') == 'key':
            connect_kwargs["pkey"] = RemoteHostService._load_private_key(remote.private_key)
        else:
            connect_kwargs["password"] = remote.password

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        # 第一个 try：只负责建连，把 paramiko/网络异常映射为业务异常
        try:
            ssh.connect(**connect_kwargs)
        except paramiko.AuthenticationException as e:
            ssh.close()
            raise SSHAuthError("Invalid username or password (stored credential may be outdated)") from e
        except (paramiko.SSHException, OSError, TimeoutError) as e:
            ssh.close()
            raise SSHConnectionError(f"Connection failed: {str(e)}") from e

        # 第二个 try：负责释放，并把「命令执行阶段」的网络故障映射为 SSHConnectionError。
        #
        # 关键：这里只捕获 paramiko / OSError，**绝不能**写成 except Exception ——
        # 原实现正是因为用了 except Exception 兜底，才把 with 块体内的业务异常
        # （ResourceNotFoundError 404 / ConflictError 409 / ValidationError 400）
        # 和真正的代码 bug 一起伪装成「SSH 连接失败」。
        # 业务异常均继承 BusinessLogicError -> Exception，与 OSError 无继承关系，
        # 因此会正常穿透，由全局 handler 渲染为正确的状态码。
        try:
            yield ssh
        except (paramiko.SSHException, OSError, TimeoutError) as e:
            raise SSHConnectionError(f"SSH command execution failed: {str(e)}") from e
        finally:
            ssh.close()

    @staticmethod
    def _load_private_key(text: Optional[str]) -> paramiko.PKey:
        """把 PEM 文本解析为 paramiko 私钥对象（支持 RSA / Ed25519 / ECDSA）。

        带口令的私钥不在支持范围内（from_private_key 未提供 passphrase，
        会抛 SSHException），最终归入「私钥格式无法识别」。
        """
        if not text:
            raise ValidationError("该主机配置为密钥认证但私钥为空")

        for key_cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
            try:
                return key_cls.from_private_key(io.StringIO(text))
            except (paramiko.SSHException, ValueError):
                continue
        raise ValidationError(
            "私钥格式无法识别（支持 RSA / Ed25519 / ECDSA，不支持带口令私钥）"
        )

    @staticmethod
    def _build_write_command(plain_cmd: str, remote) -> str:
        """为非 root 用户的写命令套上 sudo；root 用户保持原命令不变。

        仅用于写命令（echo >> /etc/hosts、sed -i）。读命令（grep / sed -n）
        对 /etc/hosts 世界可读，不加 sudo。
        """
        if remote.username == 'root':
            return plain_cmd
        quoted = f"sh -c {shlex.quote(plain_cmd)}"
        if (remote.auth_type or 'password') == 'key':
            # 密钥认证无法向 sudo 提供密码，要求目标机配置 NOPASSWD
            return f"sudo -n -p '' {quoted}"
        return f"sudo -S -p '' {quoted}"

    @staticmethod
    def _exec_write_command(ssh: paramiko.SSHClient, plain_cmd: str, remote) -> Tuple[int, str]:
        """执行写命令，返回 (exit_code, stderr_text)。

        非 root + 密码认证时经 stdin 把密码喂给 sudo -S（不走命令行，避免进 ps）。
        """
        cmd = RemoteHostService._build_write_command(plain_cmd, remote)
        stdin, stdout, stderr = ssh.exec_command(cmd)
        if remote.username != 'root' and (remote.auth_type or 'password') == 'password':
            stdin.write((remote.password or '') + '\n')
            stdin.flush()
        exit_code = stdout.channel.recv_exit_status()
        err = stderr.read().decode('utf-8').strip()
        return exit_code, err

    @staticmethod
    def _write_failure_reason(err: str, default: str) -> str:
        if 'sudo' in err.lower():
            return (
                "sudo 执行失败：密钥认证的非 root 用户需在目标机配置 NOPASSWD sudo；"
                "密码用户请确认该用户有 sudo 权限"
            )
        return err or default

    @staticmethod
    def _record_exists(ssh: paramiko.SSHClient, ip: str, hostname: str) -> bool:
        """检查指定 IP + Hostname 是否已存在于远程 /etc/hosts 中"""
        pattern = f'^[[:space:]]*{re.escape(ip)}[[:space:]]+{re.escape(hostname)}([[:space:]]|$)'
        cmd = f"grep -qE '{pattern}' /etc/hosts"
        _, stdout, stderr = ssh.exec_command(cmd)
        return stdout.channel.recv_exit_status() == 0

    # ==================== 远程 hosts 操作 ====================
    @staticmethod
    def read_hosts(
        host_id: int,
        page: int = 1,
        per_page: int = 100,
        operator_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        MAX_PAGE_SIZE = 500
        page = max(1, page)
        per_page = min(max(1, per_page), MAX_PAGE_SIZE)

        host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_info:
            raise ResourceNotFoundError("RemoteHost", host_id)

        try:
            with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
                count_cmd = "grep -v '^[[:space:]]*#' /etc/hosts | grep -v '^[[:space:]]*$' | wc -l"
                _, stdout, _ = ssh.exec_command(count_cmd)
                total_lines_str = stdout.read().decode('utf-8').strip()
                total_lines = int(total_lines_str) if total_lines_str.isdigit() else 0

                start_line = (page - 1) * per_page + 1
                end_line = start_line + per_page - 1

                if start_line > total_lines:
                    records = []
                else:
                    sed_cmd = f"sed -n '{start_line},{end_line}p' /etc/hosts"
                    _, stdout, _ = ssh.exec_command(sed_cmd)
                    content = stdout.read().decode('utf-8')
                    records = parse_hosts_content(content)

                total_pages = math.ceil(total_lines / per_page) if per_page > 0 else 0

                if operator_id is not None:
                    log_user_action(
                        action='read_remote_hosts',
                        operator_id=operator_id,
                        details={
                            'host_id': host_id,
                            'host': host_info['host'],
                            'username': host_info['username'],
                            'page': page,
                            'per_page': per_page
                        }
                    )

                return {
                    "items": records,
                    "pagination": {
                        "page": page,
                        "per_page": per_page,
                        "total": total_lines,
                        "total_pages": total_pages
                    }
                }

        except Exception as e:
            if operator_id is not None:
                log_user_action(
                    action='read_remote_hosts',
                    operator_id=operator_id,
                    status='failed',
                    error=str(e),
                    details={
                        'host_id': host_id,
                        'host': host_info['host'],
                        'username': host_info['username']
                    }
                )
            raise

    @staticmethod
    def add_hosts(
        host_id: int,
        raw_data: str,
        base_domain: Optional[str] = None,
        operator_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        try:
            input_records = parse_hosts_input(raw_data, base_domain)
        except Exception as e:
            raise ValidationError(f"解析输入数据失败: {e}") from e

        if not input_records:
            raise ValidationError("未解析到有效记录")

        host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_info:
            raise ResourceNotFoundError("RemoteHost", host_id)
        remote = RemoteHostDAO._get_remote_host_model_by_id(host_id)

        try:
            with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
                results = []

                for rec in input_records:
                    ip, hostname = rec['ip'], rec['hostname']
                    if not is_valid_ipv4(ip):
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "failed", "reason": "IP 格式无效"
                        })
                        continue

                    if RemoteHostService._record_exists(ssh, ip, hostname):
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "skipped", "reason": "记录已存在"
                        })
                        continue

                    cmd = f'echo {shlex.quote(ip)} {shlex.quote(hostname)} >> /etc/hosts'
                    exit_code, err = RemoteHostService._exec_write_command(ssh, cmd, remote)
                    if exit_code == 0:
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "success", "reason": ""
                        })
                    else:
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "failed",
                            "reason": RemoteHostService._write_failure_reason(err, "写入失败")
                        })

                success_count = len([r for r in results if r['status'] == 'success'])
                if operator_id is not None:
                    added_records = [
                        {"ip": r["ip"], "hostname": r["hostname"]}
                        for r in results if r["status"] == "success"
                    ]
                    log_user_action(
                        action='add_remote_hosts',
                        operator_id=operator_id,
                        details={
                            'host_id': host_id,
                            'host': host_info['host'],
                            'username': host_info['username'],
                            'record_count': success_count,
                            'records': added_records,
                        }
                    )

                return results

        except Exception as e:
            if operator_id is not None:
                log_user_action(
                    action='add_remote_hosts',
                    operator_id=operator_id,
                    status='failed',
                    error=str(e),
                    details={
                        'host_id': host_id,
                        'host': host_info['host'],
                        'username': host_info['username']
                    }
                )
            raise

    @staticmethod
    def delete_hosts(
        host_id: int,
        raw_data: str,
        base_domain: Optional[str] = None,
        operator_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        try:
            input_records = parse_hosts_input(raw_data, base_domain)
        except Exception as e:
            raise ValidationError(f"解析输入数据失败: {e}") from e

        if not input_records:
            raise ValidationError("未解析到有效记录")

        host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_info:
            raise ResourceNotFoundError("RemoteHost", host_id)
        remote = RemoteHostDAO._get_remote_host_model_by_id(host_id)

        try:
            with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
                results = []

                for rec in input_records:
                    ip, hostname = rec['ip'], rec['hostname']
                    if not is_valid_ipv4(ip):
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "failed", "reason": "IP 格式无效"
                        })
                        continue

                    if not RemoteHostService._record_exists(ssh, ip, hostname):
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "skipped", "reason": "记录不存在"
                        })
                        continue

                    ip_esc = re.escape(ip)
                    host_esc = re.escape(hostname)
                    pattern = f'^[[:space:]]*{ip_esc}[[:space:]]+{host_esc}([[:space:]]|$)'
                    cmd = f"sed -i -E '/{pattern}/d' /etc/hosts"
                    exit_code, err = RemoteHostService._exec_write_command(ssh, cmd, remote)
                    if exit_code == 0:
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "success", "reason": ""
                        })
                    else:
                        results.append({
                            "ip": ip, "hostname": hostname,
                            "status": "failed",
                            "reason": RemoteHostService._write_failure_reason(err, "Delete 失败")
                        })

                success_count = len([r for r in results if r['status'] == 'success'])
                if operator_id is not None:
                    deleted_records = [
                        {"ip": r["ip"], "hostname": r["hostname"]}
                        for r in results if r["status"] == "success"
                    ]
                    log_user_action(
                        action='delete_remote_hosts',
                        operator_id=operator_id,
                        details={
                            'host_id': host_id,
                            'host': host_info['host'],
                            'username': host_info['username'],
                            'record_count': success_count,
                            'records': deleted_records  # ← 新增详细记录
                        }
                    )

                return results

        except Exception as e:
            if operator_id is not None:
                log_user_action(
                    action='delete_remote_hosts',
                    operator_id=operator_id,
                    status='failed',
                    error=str(e),
                    details={
                        'host_id': host_id,
                        'host': host_info['host'],
                        'username': host_info['username']
                    }
                )
            raise

    @staticmethod
    def search_hosts(
        host_id: int,
        ip: Optional[str] = None,
        hostname: Optional[str] = None,
        base_domain: Optional[str] = None,
        fuzzy: bool = False,
        page: int = 1,
        per_page: int = 100,
        operator_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        MAX_PAGE_SIZE = 500
        page = max(1, page)
        per_page = min(max(1, per_page), MAX_PAGE_SIZE)

        if not ip and not hostname:
            raise ValidationError("Please provide at least one of 'ip' or 'hostname' as a query condition")

        host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_info:
            raise ResourceNotFoundError("RemoteHost", host_id)

        try:
            with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
                get_valid_lines_cmd = "grep -v '^[[:space:]]*#' /etc/hosts | grep -v '^[[:space:]]*$'"
                _, stdout, _ = ssh.exec_command(get_valid_lines_cmd)
                all_lines_raw = stdout.read().decode('utf-8')
                all_lines = [line for line in all_lines_raw.splitlines() if line.strip()]


                target_hostnames = set()
                if hostname:
                    hostname = hostname.strip()
                    if base_domain:
                        target_hostnames.add(f"{hostname}.{base_domain}")
                    else:
                        target_hostnames.add(hostname)
                matched_lines = []
                for line in all_lines:
                    parts = line.split()
                    if not parts:
                        continue
                    line_ip = parts[0]
                    line_hostnames = parts[1:] if len(parts) > 1 else []
                    ip_match = True
                    if ip:
                        if fuzzy:
                            ip_match = line_ip.startswith(ip)
                        else:
                            ip_match = (line_ip == ip)
                    if not ip_match:
                        continue

                    host_match = False
                    if not hostname:
                        host_match = True
                    elif line_hostnames:
                        if fuzzy:
                            for target in target_hostnames:
                                if any(target in hf for hf in line_hostnames):
                                    host_match = True
                                    break
                        else:
                            host_match = any(hf in target_hostnames for hf in line_hostnames)

                    if host_match:
                        matched_lines.append(line)

                total_lines = len(matched_lines)
                start_idx = (page - 1) * per_page
                end_idx = start_idx + per_page
                paginated_lines = matched_lines[start_idx:end_idx]

                records = parse_hosts_content('\n'.join(paginated_lines))
                total_pages = math.ceil(total_lines / per_page) if per_page > 0 else 0

                if operator_id is not None:
                    log_user_action(
                        action='search_remote_hosts',
                        operator_id=operator_id,
                        details={
                            'host_id': host_id,
                            'host': host_info['host'],
                            'username': host_info['username'],
                            'ip': ip,
                            'hostname': hostname,
                            'base_domain': base_domain,
                            'fuzzy': fuzzy,
                            'page': page,
                            'per_page': per_page
                        }
                    )

                return {
                    "items": records,
                    "pagination": {
                        "page": page,
                        "per_page": per_page,
                        "total": total_lines,
                        "total_pages": total_pages
                    }
                }

        except Exception as e:
            if operator_id is not None:
                log_user_action(
                    action='search_remote_hosts',
                    operator_id=operator_id,
                    status='failed',
                    error=str(e),
                    details={
                        'host_id': host_id,
                        'host': host_info['host'],
                        'username': host_info['username'],
                        'ip': ip,
                        'hostname': hostname,
                        'base_domain': base_domain,
                        'fuzzy': fuzzy
                    }
                )
            raise
    
    # 方案二：让远端查询，然后返回结果，但这样不适合批量查询
    # @staticmethod
    # def search_hosts(
    #     host_id: int,
    #     ip: Optional[str] = None,
    #     hostname: Optional[str] = None,
    #     base_domain: Optional[str] = None,
    #     fuzzy: bool = False,
    #     page: int = 1,
    #     page_size: int = 100,
    #     operator_id: Optional[int] = None,
    #     operator_username: Optional[str] = None
    # ) -> Dict[str, Any]:
    #     MAX_PAGE_SIZE = 500
    #     page = max(1, page)
    #     page_size = min(max(1, page_size), MAX_PAGE_SIZE)

    #     if not ip and not hostname:
    #         raise ValueError("Please provide at least one of 'ip' or 'hostname' as a query condition")

    #     host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
    #     if not host_info:
    #         raise ResourceNotFoundError("RemoteHost", host_id)

    #     # 构建目标主机名（用于匹配）
    #     target_hostname = None
    #     if hostname:
    #         hostname = hostname.strip()
    #         if base_domain:
    #             target_hostname = f"{hostname}.{base_domain}"
    #         else:
    #             target_hostname = hostname

    #     try:
    #         with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
    #             # === 第一步：构建基础 awk 条件 ===
    #             awk_conditions = []

    #             # IP 条件
    #             if ip:
    #                 ip_clean = ip.strip()
    #                 if not re.match(r'^[\d.:a-fA-F\-_]+$', ip_clean):  # 简单校验（允许 IPv4/IPv6 字符）
    #                     raise ValueError("Invalid IP format")
    #                 if fuzzy:
    #                     # 模糊：IP 字段以该字符串开头（注意点号需转义）
    #                     escaped_ip = ip_clean.replace('.', r'\.')
    #                     awk_conditions.append(f'$1 ~ /^{escaped_ip}/')
    #                 else:
    #                     awk_conditions.append(f'$1 == "{_escape_awk_string(ip_clean)}"')

    #             # Hostname 条件
    #             if target_hostname:
    #                 hn_clean = target_hostname.strip()
    #                 if not re.match(r'^[a-zA-Z0-9._\-]+$', hn_clean):
    #                     raise ValueError("Invalid hostname format")
    #                 escaped_hn = _escape_awk_string(hn_clean)
    #                 if fuzzy:
    #                     # 检查字段 2~NF 是否包含子串
    #                     awk_conditions.append(
    #                         f'{{ matched=0; for(i=2;i<=NF;i++) if(index($i, "{escaped_hn}") > 0) {{ matched=1; break; }} }} matched'
    #                     )
    #                 else:
    #                     # 检查字段 2~NF 是否有完全匹配
    #                     awk_conditions.append(
    #                         f'{{ matched=0; for(i=2;i<=NF;i++) if($i == "{escaped_hn}") {{ matched=1; break; }} }} matched'
    #                     )

    #             if not awk_conditions:
    #                 raise ValueError("No valid search condition generated")

    #             # 合并条件
    #             if len(awk_conditions) == 1:
    #                 awk_cond = awk_conditions[0]
    #             else:
    #                 # IP 条件（位置0）是标量，hostname 条件（位置1）是块，需特殊处理
    #                 # 我们把 hostname 块提取出来，IP 作为前置条件
    #                 ip_part = awk_conditions[0]
    #                 host_part = awk_conditions[1]
    #                 awk_cond = f'{ip_part} && ({host_part})'

    #             # 基础命令：去注释 + 去空行
    #             base_cmd = "grep -v '^[[:space:]]*#' /etc/hosts | grep -v '^[[:space:]]*$'"

    #             # 完整过滤命令
    #             filter_cmd = f"{base_cmd} | awk '{awk_cond}'"

    #             # === 第二步：获取总匹配行数 ===
    #             count_cmd = f"{filter_cmd} | wc -l"
    #             _, count_stdout, _ = ssh.exec_command(count_cmd)
    #             total_lines_str = count_stdout.read().decode('utf-8').strip()
    #             total_lines = int(total_lines_str) if total_lines_str.isdigit() else 0

    #             # === 第三步：获取分页数据 ===
    #             if total_lines > 0:
    #                 start_line = (page - 1) * page_size + 1
    #                 # 使用 tail + head 实现分页（注意：tail -n +N 表示从第 N 行开始）
    #                 paged_cmd = f"{filter_cmd} | tail -n +{start_line} | head -n {page_size}"
    #                 _, data_stdout, _ = ssh.exec_command(paged_cmd)
    #                 matched_raw = data_stdout.read().decode('utf-8')
    #                 paginated_lines = [line.strip() for line in matched_raw.splitlines() if line.strip()]
    #             else:
    #                 paginated_lines = []

    #             # 解析为结构化记录
    #             records = parse_hosts_content('\n'.join(paginated_lines))
    #             total_pages = math.ceil(total_lines / page_size) if page_size > 0 else 0

    #             # 记录成功日志
    #             if operator_id is not None:
    #                 log_user_action(
    #                     action='search_remote_hosts',
    #                     operator_id=operator_id,
    #                     operator_username=operator_username,
    #                     details={
    #                         'host_id': host_id,
    #                         'host': host_info['host'],
    #                         'username': host_info['username'],
    #                         'ip': ip,
    #                         'hostname': hostname,
    #                         'base_domain': base_domain,
    #                         'fuzzy': fuzzy,
    #                         'page': page,
    #                         'page_size': page_size
    #                     }
    #                 )

    #             return {
    #                 "records": records,
    #                 "pagination": {
    #                     "page": page,
    #                     "page_size": page_size,
    #                     "total_lines": total_lines,
    #                     "total_pages": total_pages
    #                 }
    #             }

    #     except Exception as e:
    #         if operator_id is not None:
    #             log_user_action(
    #                 action='search_remote_hosts',
    #                 operator_id=operator_id,
    #                 operator_username=operator_username,
    #                 status='failed',
    #                 error=str(e),
    #                 details={
    #                     'host_id': host_id,
    #                     'host': host_info['host'],
    #                     'username': host_info['username'],
    #                     'ip': ip,
    #                     'hostname': hostname,
    #                     'base_domain': base_domain,
    #                     'fuzzy': fuzzy
    #                 }
    #             )
    #         raise


    @staticmethod
    def batch_search_hosts(
        host_id: int,
        ip_list: Optional[List[str]] = None,
        hostname_list: Optional[List[str]] = None,
        base_domain: Optional[str] = None,
        fuzzy: bool = False,
        page: int = 1,
        per_page: int = 100,
        operator_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        MAX_PAGE_SIZE = 500
        page = max(1, page)
        per_page = min(max(1, per_page), MAX_PAGE_SIZE)

        if not ip_list and not hostname_list:
            raise ValidationError("At least one of 'ip_list' or 'hostname_list' must be provided")

        # 预处理 hostname_list with base_domain
        target_hostnames = set()
        if hostname_list:
            for hn in hostname_list:
                hn = hn.strip()
                if not hn:
                    continue
                if base_domain:
                    target_hostnames.add(f"{hn}.{base_domain}")
                else:
                    target_hostnames.add(hn)

        # 标准化并校验 IP 列表（仅基础格式，不严格验证 IPv4/IPv6）
        target_ips = set()
        if ip_list:
            for ip in ip_list:
                ip = ip.strip()
                if ip:
                    target_ips.add(ip)

        host_info = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_info:
            raise ResourceNotFoundError("RemoteHost", host_id)

        try:
            with RemoteHostService._ssh_connection_from_id(host_id) as ssh:
                # 获取所有非注释、非空行
                get_valid_lines_cmd = "grep -v '^[[:space:]]*#' /etc/hosts | grep -v '^[[:space:]]*$'"
                _, stdout, _ = ssh.exec_command(get_valid_lines_cmd)
                all_lines_raw = stdout.read().decode('utf-8')
                all_lines = [line for line in all_lines_raw.splitlines() if line.strip()]

                matched_lines = []

                for line in all_lines:
                    parts = line.split()
                    if not parts:
                        continue
                    line_ip = parts[0]
                    line_hostnames = parts[1:] if len(parts) > 1 else []

                    # IP 匹配逻辑
                    ip_match = True
                    if target_ips:
                        ip_match = False
                        for target_ip in target_ips:
                            if fuzzy:
                                if line_ip.startswith(target_ip):
                                    ip_match = True
                                    break
                            else:
                                if line_ip == target_ip:
                                    ip_match = True
                                    break

                    if not ip_match:
                        continue

                    # Hostname 匹配逻辑
                    host_match = True
                    if target_hostnames:
                        host_match = False
                        for target_hn in target_hostnames:
                            if fuzzy:
                                if any(target_hn in hf for hf in line_hostnames):
                                    host_match = True
                                    break
                            else:
                                if any(hf == target_hn for hf in line_hostnames):
                                    host_match = True
                                    break

                    if host_match:
                        matched_lines.append(line)

                total_lines = len(matched_lines)
                start_idx = (page - 1) * per_page
                end_idx = start_idx + per_page
                paginated_lines = matched_lines[start_idx:end_idx]

                records = parse_hosts_content('\n'.join(paginated_lines))
                total_pages = math.ceil(total_lines / per_page) if per_page > 0 else 0

                if operator_id is not None:
                    log_user_action(
                        action='batch_search_remote_hosts',
                        operator_id=operator_id,
                        details={
                            'host_id': host_id,
                            'host': host_info['host'],
                            'username': host_info['username'],
                            'ip_list': list(target_ips),
                            'hostname_list': list(target_hostnames),
                            'base_domain': base_domain,
                            'fuzzy': fuzzy,
                            'page': page,
                            'per_page': per_page
                        }
                    )

                return {
                    "items": records,
                    "pagination": {
                        "page": page,
                        "per_page": per_page,
                        "total": total_lines,
                        "total_pages": total_pages
                    }
                }

        except Exception as e:
            if operator_id is not None:
                log_user_action(
                    action='batch_search_remote_hosts',
                    operator_id=operator_id,
                    status='failed',
                    error=str(e),
                    details={
                        'host_id': host_id,
                        'host': host_info['host'],
                        'username': host_info['username'],
                        'ip_list': list(target_ips) if 'target_ips' in locals() else [],
                        'hostname_list': list(target_hostnames) if 'target_hostnames' in locals() else [],
                        'base_domain': base_domain,
                        'fuzzy': fuzzy
                    }
                )
            raise

    # ==================== CRUD for RemoteHost metadata ====================
    @staticmethod
    def list_remote_hosts(
        host: Optional[str] = None,
        username: Optional[str] = None,
        remark: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[RemoteHostResponse], int]:
        """分页查询远程主机列表"""
        host_dicts, total = RemoteHostDAO.list_remote_hosts(
            host=host,
            username=username,
            remark=remark,
            page=page,
            per_page=per_page
        )
        hosts = [RemoteHostResponse(**d) for d in host_dicts]
        return hosts, total

    @staticmethod
    def get_remote_host_by_id(host_id: int) -> RemoteHostResponse:
        """根据 ID 获取远程主机信息"""
        host_dict = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not host_dict:
            raise ResourceNotFoundError("RemoteHost", host_id)
        return RemoteHostResponse(**host_dict)

    @staticmethod
    def create_remote_host(
        operator_id: int,
        request: RemoteHostCreateRequest
    ) -> RemoteHostResponse:
        """创建远程主机记录 —— 依赖 DB 唯一约束（host + username）防重"""
        try:
            host_dict = RemoteHostDAO.create_remote_host(
                host=request.host,
                username=request.username,
                password=request.password or None,
                remark=request.remark,
                port=request.port,
                auth_type=request.auth_type,
                private_key=request.private_key or None
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            log_user_action(
                action='create_remote_host',
                operator_id=operator_id,
                details={
                    'host': request.host,
                    'username': request.username,
                    'port': request.port,
                    'auth_type': request.auth_type,
                },
                status='failed',
                error='Host and username combination already exists'
            )
            raise ConflictError("A remote host with this host and username already exists")
        except SQLAlchemyError as e:
            db.session.rollback()
            log_user_action(
                action='create_remote_host',
                operator_id=operator_id,
                details={
                    'host': request.host,
                    'username': request.username,
                    'port': request.port,
                    'auth_type': request.auth_type,
                },
                status='failed',
                error=f'Database error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_remote_host',
            operator_id=operator_id,
            details={
                'host': request.host,
                'username': request.username,
                'port': request.port,
                'auth_type': request.auth_type,
            },
            target_type='remote_host',
            target_id=host_dict['id'],
        )
        return RemoteHostResponse(**host_dict)

    @staticmethod
    def update_remote_host(
        operator_id: int,
        host_id: int,
        request: RemoteHostUpdateRequest
    ) -> RemoteHostResponse:
        """更新远程主机信息"""
        existing = RemoteHostDAO.get_remote_host_by_id(host_id)
        if not existing:
            log_user_action(
                action='update_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                status='failed',
                error='Remote host not found'
            )
            raise ResourceNotFoundError("RemoteHost", host_id)

        update_data = request.model_dump(exclude_unset=True)
        clean_data = {k: v for k, v in update_data.items() if v is not None}
        # 空字符串私钥视为未提供，避免把空值加密入库
        if 'private_key' in clean_data and not (clean_data['private_key'] or '').strip():
            clean_data.pop('private_key')

        if not clean_data:
            log_user_action(
                action='update_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                details={'updated_fields': []}
            )
            return RemoteHostResponse(**existing)

        # 跨字段完整性只能在此判断（schema 拿不到库内已有凭证）
        remote = RemoteHostDAO._get_remote_host_model_by_id(host_id)
        target_auth_type = clean_data.get('auth_type') or existing.get('auth_type') or 'password'
        if target_auth_type == 'key':
            if not clean_data.get('private_key') and not remote._private_key:
                raise ValidationError("切换到密钥认证需要提供私钥")
        else:
            if not clean_data.get('password') and not remote._password:
                raise ValidationError("切换到密码认证需要提供密码")

        try:
            updated_dict = RemoteHostDAO.update_remote_host(host_id, clean_data)
            if not updated_dict:
                db.session.rollback()
                raise ResourceNotFoundError("RemoteHost", host_id)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            log_user_action(
                action='update_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                status='failed',
                error='Update caused uniqueness conflict (e.g., duplicate host+username)'
            )
            raise ConflictError("Update conflicts with existing remote host")
        except SQLAlchemyError as e:
            db.session.rollback()
            log_user_action(
                action='update_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='update_remote_host',
            operator_id=operator_id,
            target_type='remote_host',
            target_id=host_id,
            details={
                'updated_fields': list(clean_data.keys()),
                'port': updated_dict.get('port'),
                'auth_type': updated_dict.get('auth_type'),
            }
        )
        return RemoteHostResponse(**updated_dict)

    @staticmethod
    def delete_remote_host(
        operator_id: int,
        host_id: int
    ) -> RemoteHostResponse:
        """删除远程主机记录（硬删除）"""
        deleted_dict = RemoteHostDAO.delete_remote_host(host_id)
        if not deleted_dict:
            log_user_action(
                action='delete_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                status='failed',
                error='Remote host not found or already deleted'
            )
            raise ResourceNotFoundError("RemoteHost", host_id)

        try:
            db.session.commit()
        except SQLAlchemyError as e:
            db.session.rollback()
            log_user_action(
                action='delete_remote_host',
                operator_id=operator_id,
                target_type='remote_host',
                target_id=host_id,
                status='failed',
                error=f'DB error during delete: {str(e)}'
            )
            raise

        log_user_action(
            action='delete_remote_host',
            operator_id=operator_id,
            target_type='remote_host',
            target_id=host_id,
            details={'host': deleted_dict['host'], 'username': deleted_dict['username']}
        )
        return RemoteHostResponse(**deleted_dict)
