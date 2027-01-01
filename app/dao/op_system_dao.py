# app/dao/op_system_dao.py
from typing import List, Dict, Optional
from sqlalchemy import create_engine, text
from config import OP_SYSTEM_DB_URI
from sqlalchemy.exc import SQLAlchemyError
from app.schemas.op_system_schema import extract_ipv6_addresses
from settings import Settings

class OPSystemDAO:
    def __init__(self):
        self._engine = create_engine(
            OP_SYSTEM_DB_URI,
            pool_pre_ping=True,
            pool_recycle=Settings().db_pool_recycle_seconds,
            echo=False
        )

    @staticmethod
    def _decode_gbk_bytes(value: bytes) -> str:
        """
        专门用于解码 GBK 编码的字节串 (bytes)。
        常见于数据库 CHAR/BINARY 字段直接返回 bytes 且带有 \x00 填充的情况。
        
        :param value: 字节串
        :return: 解码后的字符串
        """
        if not isinstance(value, bytes):
            return str(value)
        
        try:
            # 去除末尾的空字节填充 (\x00)
            clean_bytes = value.rstrip(b'\x00')
            
            # 尝试按 GBK 解码 (国内老旧系统常用)
            return clean_bytes.decode('gbk')
        # except UnicodeDecodeError:
        #     # 如果 GBK 失败，尝试 UTF-8 作为备选
        #     try:
        #         return clean_bytes.decode('utf-8')
        except UnicodeDecodeError:
            # 都失败则返回原始内容的字符串表示，避免程序崩溃
            return f"<decode_error: {value}>"

    @staticmethod
    def _decode_misstored_gbk(value: str) -> str:
        if not value or not isinstance(value, str):
            return value
        try:
            return value.encode('latin1').decode('gbk')
        except (UnicodeEncodeError, UnicodeDecodeError):
            return value

    @staticmethod
    def _encode_for_db(value: str) -> str:
        """
        **写方向**的字符集转换，与上面的 _decode_misstored_gbk（读方向）配对。

        为什么需要：OP 系统库的列是 latin1（实测 Fdesc/Fhost_name/Fposition/Ftag
        的 collation 均为 latin1_swedish_ci），连接串也是 charset=latin1，
        但库里实际存的是 GBK 字节。因此把中文直接作为查询参数传给 PyMySQL 时，
        它会尝试用 latin1 编码中文而失败：
            UnicodeEncodeError: 'charmap' codec can't encode characters ...
        这正是 /hosts/by-desc 用中文关键词搜索时一直报 400 的根因。

        做法：先按 GBK 编成字节，再用 latin1 解码成「伪字符」。这样 PyMySQL
        以 latin1 编码时得到的正是原始 GBK 字节序列，能与库中数据正确匹配。
        实测「网关」可匹配 239 条、「测试」2032 条。

        注意：SQL 里的 LOWER(Fdesc) 不会破坏这种匹配 —— 因为列是 _ci（大小写
        不敏感）collation，即便 LOWER 改写了 GBK 第二字节（该字节可能落在
        A-Z 区间，CJK 区共有 3016 个这类汉字），ci 比较仍视其为等价。
        已用库中真实风险字符「璟」(GBK ad5a) 验证：带/不带 LOWER 结果一致。
        """
        if not value or not isinstance(value, str):
            return value
        try:
            return value.encode('gbk').decode('latin1')
        except (UnicodeEncodeError, UnicodeDecodeError):
            # 非中文（纯 ASCII）或 GBK 无法表示的字符，原样返回
            return value

    # 所有主机查询共用的 SELECT 列（与 _build_host_dict 配套，加列时两处同步改）
    _HOST_COLUMNS = """
                Id, Fhost_name, Flan_ip, Fwide_ip, Fdesc,
                Fposition, Ftag, Fhost_alias, Flast_name,
                Fos_type, Fstatus, Frun_status, Fgroup_id,
                Fseries, Fdevicd_type, Fnote_id
    """

    def _build_host_dict(self, row) -> Dict:
        """
        将 t_host_info 的一行转换为标准 dict。
        顺序要求：先做 GBK 乱码解码，再从解码后的文本提取 IPv6。
        """
        fwide_ip = row.Fwide_ip
        # 先解码 GBK 乱码，再从解码后的文本提取 IPv6（避免乱码字节干扰匹配）
        fdesc = self._decode_misstored_gbk(row.Fdesc)
        ipv6_list = list(set(
            extract_ipv6_addresses(fwide_ip) + extract_ipv6_addresses(fdesc)
        ))
        return {
            "id": row.Id,
            "Fhost_name": row.Fhost_name,
            "Flan_ip": row.Flan_ip,
            "Fwide_ip": fwide_ip,
            "Fdesc": fdesc,
            "Fposition": self._decode_misstored_gbk(row.Fposition),
            "Ftag": self._decode_misstored_gbk(row.Ftag),
            "Fhost_alias": self._decode_misstored_gbk(row.Fhost_alias),
            "Flast_name": self._decode_misstored_gbk(row.Flast_name),
            "Fos_type": row.Fos_type,
            "Fstatus": row.Fstatus,
            "Frun_status": row.Frun_status,
            "Fgroup_id": row.Fgroup_id,
            "Fseries": row.Fseries,
            "Fdevicd_type": row.Fdevicd_type,
            "Fnote_id": row.Fnote_id,
            "Fipv6_address": ipv6_list,
        }

    def query_host_info_by_hostnames(self, hostnames: List[str]) -> List[Dict]:
        """返回 dict 列表，与现有 DAO 风格一致"""
        if not hostnames:
            return []

        placeholders = ",".join([f":host_{i}" for i in range(len(hostnames))])
        query_sql = f"""
            SELECT
                {self._HOST_COLUMNS}
            FROM t_host_info
            WHERE Fhost_name IN ({placeholders})
        """
        params = {f"host_{i}": name for i, name in enumerate(hostnames)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return [self._build_host_dict(row) for row in result]
        except SQLAlchemyError as e:
            # 让上层捕获并转换为统一异常
            raise e

    def query_host_info_by_public_ips(self, public_ips: List[str]) -> List[Dict]:
        """
        根据公网 IP 批量查询主机（Fwide_ip 为空格分隔的多 IP 字段）。

        实现：所有 IP 合并进一条 SQL，单次扫描（实测 100 IP ≈ 740ms，1 IP ≈ 135ms），
        只回传命中行 —— 替代旧版"全表拉取 6900 行到应用侧再匹配"的方案。

        边界正确性：CONCAT(' ', Fwide_ip, ' ') LIKE '% ip %' 在字段两侧补空格后
        做整词匹配，与原 split() 分词语义一致，不会出现 11.2.3.45 命中 1.2.3.4 的误报。

        返回结果按输入 IP 顺序分组，每条带 Query_IP 标注命中的查询 IP（一主机命中
        多个查询 IP 时会出现多次，与旧版行为一致）。
        """
        if not public_ips:
            return []

        # 清洗输入（保持输入顺序，去空）
        cleaned_ips = []
        for ip in public_ips:
            ip_clean = ip.strip()
            if ip_clean and ip_clean not in cleaned_ips:
                cleaned_ips.append(ip_clean)
        if not cleaned_ips:
            return []

        # 单条 SQL：每个 IP 一个 CONCAT+LIKE 条件，OR 连接 → 数据库只扫一遍表
        conds = " OR ".join(
            [f"CONCAT(' ', Fwide_ip, ' ') LIKE :p{i}" for i in range(len(cleaned_ips))]
        )
        # LIKE 参数中的 % 和 _ 需要转义，防止 IP 串里的特殊字符改变匹配语义
        def _escape_like(s: str) -> str:
            return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

        params = {f"p{i}": f"% {_escape_like(ip)} %" for i, ip in enumerate(cleaned_ips)}

        query_sql = f"""
            SELECT
                {self._HOST_COLUMNS}
            FROM t_host_info
            WHERE {conds}
        """

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)

                # 命中行在应用侧做精确归因：该行 Fwide_ip 分词后包含哪些查询 IP
                # （LIKE 大小写不敏感，归因比较也统一小写，兼容 IPv6 十六进制大小写）
                ip_lookup = {}  # lower(ip) -> 原始查询 ip
                for ip in cleaned_ips:
                    ip_lookup.setdefault(ip.lower(), ip)

                hosts_by_ip = {ip: [] for ip in cleaned_ips}
                for row in result:
                    host = self._build_host_dict(row)
                    tokens = {t.lower() for t in (row.Fwide_ip or "").split()}
                    for token in tokens:
                        matched_ip = ip_lookup.get(token)
                        if matched_ip:
                            entry = dict(host)
                            entry["Query_IP"] = matched_ip
                            hosts_by_ip[matched_ip].append(entry)

                # 按输入 IP 顺序展平（与旧版返回顺序一致）
                results = []
                for ip in cleaned_ips:
                    results.extend(hosts_by_ip[ip])
                return results

        except SQLAlchemyError as e:
            raise e

    def query_host_info_by_series(self, series_list: List[str]) -> List[Dict]:
        """
        根据设备序列号 (Fseries) 批量查询主机信息
        :param series_list: 序列号列表
        :return: 字典列表
        """
        if not series_list:
            return []

        # 生成占位符 :series_0, :series_1, ...
        placeholders = ",".join([f":series_{i}" for i in range(len(series_list))])

        query_sql = f"""
            SELECT
                {self._HOST_COLUMNS}
            FROM t_host_info
            WHERE Fseries IN ({placeholders})
        """

        params = {f"series_{i}": s for i, s in enumerate(series_list)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return [self._build_host_dict(row) for row in result]
        except SQLAlchemyError as e:
            raise e

    def query_group_names_by_ids(self, group_ids: List[int]) -> Dict[int, Dict]:
        """
        根据 group_id 列表查询组信息 (from ccuser.t_group_info)
        :param group_ids: 组ID列表
        :return: {group_id: {"name": 组名, "workline_id": 业务线ID}} 字典
        """
        if not group_ids:
            return {}

        # 去重并过滤掉 0 或 None
        unique_ids = list(set(gid for gid in group_ids if gid))
        if not unique_ids:
            return {}

        placeholders = ",".join([f":gid_{i}" for i in range(len(unique_ids))])

        query_sql = f"""
            SELECT Id, f_name, f_workline_id
            FROM ccuser.t_group_info
            WHERE Id IN ({placeholders})
        """

        params = {f"gid_{i}": gid for i, gid in enumerate(unique_ids)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return {
                    row.Id: {
                        "name": self._decode_misstored_gbk(row.f_name),
                        "workline_id": row.f_workline_id,
                    }
                    for row in result
                }
        except SQLAlchemyError as e:
            # 如果分组表查询失败，不阻断主流程，返回空字典，上层会显示 ID 或 None
            return {}

    def query_workline_names_by_ids(self, workline_ids: List[int]) -> Dict[int, str]:
        """
        根据业务线ID列表查询业务线名称 (from ccuser.t_work_line, 仅24行小表, 主键IN查询)
        :return: {workline_id: name}
        """
        unique_ids = list(set(wid for wid in workline_ids if wid))
        if not unique_ids:
            return {}

        placeholders = ",".join([f":wid_{i}" for i in range(len(unique_ids))])
        query_sql = f"""
            SELECT Id, f_name
            FROM ccuser.t_work_line
            WHERE Id IN ({placeholders})
        """
        params = {f"wid_{i}": wid for i, wid in enumerate(unique_ids)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return {
                    row.Id: self._decode_misstored_gbk(row.f_name)
                    for row in result
                }
        except SQLAlchemyError:
            return {}

    def query_device_type_names_by_ids(self, type_ids: List[int]) -> Dict[int, Dict]:
        """
        根据设备类型ID列表查询设备型号信息 (from device.t_device_type)
        :param type_ids: 类型ID列表
        :return: {id: {"name": 型号名, "ftype": 资源大类编码}} 字典
        """
        if not type_ids:
            return {}

        # 去重并过滤掉 0 或 None
        unique_ids = list(set(tid for tid in type_ids if tid))
        if not unique_ids:
            return {}

        placeholders = ",".join([f":tid_{i}" for i in range(len(unique_ids))])
        query_sql = f"""
            SELECT Id, Fname, Ftype
            FROM device.t_device_type
            WHERE Id IN ({placeholders})
        """

        params = {f"tid_{i}": tid for i, tid in enumerate(unique_ids)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return {
                    row.Id: {
                        "name": self._decode_gbk_bytes(row.Fname),
                        "ftype": row.Ftype,
                    }
                    for row in result
                }
        except SQLAlchemyError as e:
            # 失败不阻断，返回空字典
            return {}

    def query_os_names_by_ids(self, os_ids: List[int]) -> Dict[int, str]:
        """
        根据操作系统ID列表查询OS名称 (from device.t_os_info, 仅66行小表, 主键IN查询)
        :return: {os_id: name}
        """
        unique_ids = list(set(oid for oid in os_ids if oid))
        if not unique_ids:
            return {}

        placeholders = ",".join([f":oid_{i}" for i in range(len(unique_ids))])
        query_sql = f"""
            SELECT Id, Fname
            FROM device.t_os_info
            WHERE Id IN ({placeholders})
        """
        params = {f"oid_{i}": oid for i, oid in enumerate(unique_ids)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return {
                    row.Id: self._decode_misstored_gbk(row.Fname)
                    for row in result
                }
        except SQLAlchemyError:
            return {}

    def query_node_info_by_ids(self, node_ids: List[int]) -> Dict[int, Dict]:
        """
        根据节点ID列表查询节点信息 (from device.t_node_info, 仅99行小表, 主键IN查询)
        :return: {node_id: {"name": 节点名, "ftype": 节点类型}}
        """
        unique_ids = list(set(nid for nid in node_ids if nid))
        if not unique_ids:
            return {}

        placeholders = ",".join([f":nid_{i}" for i in range(len(unique_ids))])
        query_sql = f"""
            SELECT Id, Fname, Ftype
            FROM device.t_node_info
            WHERE Id IN ({placeholders})
        """
        params = {f"nid_{i}": nid for i, nid in enumerate(unique_ids)}

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql), params)
                return {
                    row.Id: {
                        "name": self._decode_misstored_gbk(row.Fname),
                        "ftype": row.Ftype,
                    }
                    for row in result
                }
        except SQLAlchemyError:
            return {}

    def query_all_nodes(self) -> List[Dict]:
        """
        查询全部节点列表 (t_node_info 仅99行小字典表，供前端节点选择器使用)
        :return: [{"Id":, "Fname":, "Ftype":, "Faddr":}, ...]
        """
        query_sql = """
            SELECT Id, Fname, Ftype, Faddr
            FROM device.t_node_info
            ORDER BY Ftype, Id
        """
        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(query_sql))
                return [
                    {
                        "Id": row.Id,
                        "Fname": self._decode_misstored_gbk(row.Fname),
                        "Ftype": row.Ftype,
                        "Faddr": self._decode_misstored_gbk(row.Faddr),
                    }
                    for row in result
                ]
        except SQLAlchemyError as e:
            raise e

    def query_host_info_by_node_id(self, node_id: int, page: int = 1, per_page: int = 20) -> Dict:
        """
        按节点ID分页查询主机资产。
        性能说明: t_host_info 仅 ~8万行/10.8MB (MyISAM)，Fnote_id 无索引，
        COUNT + LIMIT 两条语句实测合计 ~300ms，且每页最多返回50行，压力可控。
        :return: {'results': [...], 'total':, 'page':, 'per_page':, 'total_pages':}
        """
        try:
            with self._engine.connect() as conn:
                # 1. 统计该节点的主机总数
                total_count = conn.execute(
                    text("SELECT COUNT(*) FROM t_host_info WHERE Fnote_id = :nid"),
                    {"nid": node_id}
                ).scalar() or 0

                total_pages = (total_count + per_page - 1) // per_page
                if total_count == 0:
                    return {'results': [], 'total': 0, 'page': page,
                            'per_page': per_page, 'total_pages': 0}

                # 2. 分页取当前页数据（LIMIT/OFFSET，按主键排序保证稳定分页）
                offset = (page - 1) * per_page
                query_sql = f"""
                    SELECT
                        {self._HOST_COLUMNS}
                    FROM t_host_info
                    WHERE Fnote_id = :nid
                    ORDER BY Id
                    LIMIT :limit OFFSET :offset
                """
                result = conn.execute(text(query_sql), {
                    "nid": node_id, "limit": per_page, "offset": offset
                })
                rows = [self._build_host_dict(row) for row in result]

                return {
                    'results': rows,
                    'total': total_count,
                    'page': page,
                    'per_page': per_page,
                    'total_pages': total_pages
                }
        except SQLAlchemyError as e:
            raise e

    def query_host_info_by_ipv6_addresses(self, ipv6_addresses: List[str]) -> List[Dict]:
        """
        根据 IPv6 地址列表查询主机信息（在 Fwide_ip 和 Fdesc 字段中模糊匹配）
        :param ipv6_addresses: IPv6 地址列表
        :return: 字典列表
        """
        if not ipv6_addresses:
            return []

        results = []
        try:
            with self._engine.connect() as conn:
                for ipv6 in ipv6_addresses:
                    ipv6_clean = ipv6.strip().lower()
                    if not ipv6_clean:
                        continue

                    # 在 Fwide_ip 和 Fdesc 中进行 LIKE 模糊匹配
                    query_sql = f"""
                        SELECT
                            {self._HOST_COLUMNS}
                        FROM t_host_info
                        WHERE
                            LOWER(Fwide_ip) LIKE :pattern OR
                            LOWER(Fdesc) LIKE :pattern
                    """
                    pattern = f"%{ipv6_clean}%"
                    params = {"pattern": pattern}

                    result = conn.execute(text(query_sql), params)
                    for row in result:
                        host = self._build_host_dict(row)
                        host["Query_IPv6"] = ipv6_clean
                        results.append(host)
            return results
        except SQLAlchemyError as e:
            raise e

    def query_host_info_by_desc_keywords(self, keywords: List[str], page: int = 1, per_page: int = 20) -> Dict:
        """
        根据用途字段（Fdesc）关键词模糊搜索主机信息（支持分页）
        :param keywords: 模糊搜索关键词列表
        :param page: 页码
        :param per_page: 每页数量
        :return: {'results': List[Dict], 'total': int, 'page': int, 'per_page': int, 'total_pages': int}
        """
        if not keywords:
            return {'results': [], 'total': 0, 'page': page, 'per_page': per_page, 'total_pages': 0}

        results = []
        total_count = 0
        try:
            with self._engine.connect() as conn:
                # 1. 先获取所有匹配的记录（使用 DISTINCT 去重）
                all_matched_ids = set()
                match_details = {}  # 保存每条记录匹配的关键词

                for keyword in keywords:
                    keyword_clean = keyword.strip()
                    if not keyword_clean:
                        continue

                    # 先查询匹配的ID（用于去重和统计总数）
                    query_ids = """
                        SELECT DISTINCT Id
                        FROM t_host_info
                        WHERE LOWER(Fdesc) LIKE :pattern
                    """
                    # 中文关键词必须做写方向转换，否则 latin1 连接会抛
                    # UnicodeEncodeError（详见 _encode_for_db 的说明）。
                    # 注意 match_details 里存的是**原始**中文，供前端展示匹配词。
                    pattern = self._encode_for_db(f"%{keyword_clean}%")
                    params = {"pattern": pattern}

                    result = conn.execute(text(query_ids), params)
                    for row in result:
                        host_id = row.Id
                        all_matched_ids.add(host_id)
                        if host_id not in match_details:
                            match_details[host_id] = {'keywords': []}
                        match_details[host_id]['keywords'].append(keyword_clean)

                total_count = len(all_matched_ids)

                # 2. 分页获取详细数据
                if total_count > 0:
                    # 分页计算
                    offset = (page - 1) * per_page
                    paginated_ids = list(all_matched_ids)[offset:offset + per_page]

                    if paginated_ids:
                        # 批量查询详细信息
                        placeholders = ",".join([f":id_{i}" for i in range(len(paginated_ids))])
                        query_details = f"""
                            SELECT
                                {self._HOST_COLUMNS}
                            FROM t_host_info
                            WHERE Id IN ({placeholders})
                            ORDER BY Id
                        """
                        params = {f"id_{i}": host_id for i, host_id in enumerate(paginated_ids)}

                        result = conn.execute(text(query_details), params)
                        for row in result:
                            host_data = self._build_host_dict(row)
                            host_data["Match_Keywords"] = (
                                match_details[row.Id]['keywords']
                                if row.Id in match_details else []
                            )
                            results.append(host_data)

                total_pages = (total_count + per_page - 1) // per_page
                return {
                    'results': results,
                    'total': total_count,
                    'page': page,
                    'per_page': per_page,
                    'total_pages': total_pages
                }
        except SQLAlchemyError as e:
            raise e

    # Like 查询
    # def query_host_info_by_public_ips(self, public_ips: List[str]) -> List[Dict]:
    #     if not public_ips:
    #         return []

    #     results = []
    #     with self._engine.connect() as conn:
    #         for ip in public_ips:
    #             ip_clean = ip.strip()
    #             if not ip_clean:
    #                 continue

    #             # 构造安全的 LIKE 模式（防止边界匹配错误）
    #             query = """
    #                 SELECT 
    #                     Id, Fhost_name, Flan_ip, Fwide_ip, Fdesc,
    #                     Fposition, Ftag, Fhost_alias, Flast_name,
    #                     Fos_type, Fstatus, Frun_status, Fgroup_id
    #                 FROM t_host_info
    #                 WHERE 
    #                     Fwide_ip = :ip OR
    #                     Fwide_ip LIKE :start OR
    #                     Fwide_ip LIKE :end OR
    #                     Fwide_ip LIKE :middle
    #             """
    #             params = {
    #                 "ip": ip_clean,
    #                 "start": f"{ip_clean} %",      # 开头匹配
    #                 "end": f"% {ip_clean}",        # 结尾匹配
    #                 "middle": f"% {ip_clean} %"    # 中间匹配
    #             }

    #             try:
    #                 result = conn.execute(text(query), params)
    #                 matched = False
    #                 for row in result:
    #                     results.append({
    #                         "Query_IP": ip_clean,
    #                         "id": row.Id,
    #                         "Fhost_name": row.Fhost_name,
    #                         "Flan_ip": row.Flan_ip,
    #                         "Fwide_ip": row.Fwide_ip,
    #                         "Fdesc": self._decode_misstored_gbk(row.Fdesc),
    #                         "Fposition": self._decode_misstored_gbk(row.Fposition),
    #                         "Ftag": self._decode_misstored_gbk(row.Ftag),
    #                         "Fhost_alias": self._decode_misstored_gbk(row.Fhost_alias),
    #                         "Flast_name": self._decode_misstored_gbk(row.Flast_name),
    #                         "Fos_type": row.Fos_type,
    #                         "Fstatus": row.Fstatus,
    #                         "Frun_status": row.Frun_status,
    #                         "Fgroup_id": row.Fgroup_id,
    #                     })
    #                     matched = True
                    
    #                 # 可选：记录未匹配的 IP
    #                 # if not matched:
    #                 #     results.append({
    #                 #         "Query_IP": ip_clean,
    #                 #         "id": None,
    #                 #         "Fhost_name": None,
    #                 #         # ... 其他字段为 None
    #                 #     })

    #             except SQLAlchemyError as e:
    #                 # 记录日志（略）
    #                 raise e

    #     return results
    
    
# | 字段名 | 类型 | 长度 | 允许空 | 默认值 | 推测注释含义 (基于乱码还原) | 业务用途推测 |
# | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
# | Id | int | - | NO | - | (主键ID) | 唯一标识 |
# | Fdevice_id | varchar | 11 | YES | - | 设备编号 (关联 t_device_info) | 外键关联 |
# | Fnote_id | int | - | YES | - | 节点编号 (关联 t_note_info) | 外键关联 |
# | Fposition | varchar | 255 | YES | - | 网关密码 / 位置? (乱码: Íø¹ØÑÚÂë) | 可能是位置或认证信息 |
# | Ftag | varchar | 255 | YES | - | 机柜标签 (乱码: »ú¹ñ±êÇ©) | 物理位置标识 |
# | Fhost_name | varchar | 255 | YES | - | 主机名称 (如 pub5, tj3) | 服务器 hostname |
# | Fhost_alias | text | 65535 | YES | - | 主机描述 | 详细说明 |
# | Fos_type | int | - | YES | - | 操作系统类型 | 0:Linux, 1:Windows等 |
# | Flan_ip | varchar | 250 | YES | - | 内网 IP | 内部通信地址 |
# | Fmanage_domain| varchar | 255 | YES | - | 管理域名 | 域名管理 |
# | Fwide_ip | varchar | 2048 | YES | `0.0.0.0` | (无注释) | 外网IP或多IP列表 |
# | Fseries | varchar | 255 | YES | - | 设备编号/序列号 | 硬件序列号 |
# | Fdevicd_type | int | - | YES | `0` | 设备类型 (来自设备类型表) | 分类标识 |
# | Fhd_num | int | - | YES | `0` | 硬盘的个数 | 硬件配置 |
# | Fmem_size | int | - | YES | `0` | 内存的大小 (单位可能是MB/GB) | 硬件配置 |
# | Fcpu_num | int | - | YES | `0` | CPU的个数 | 硬件配置 |
# | Fdesc | varchar | 255 | YES | - | 主机用途 | 业务角色描述 |
# | Flast_time | datetime | - | YES | - | 最后更新时间 | 审计字段 |
# | Flast_name | varchar | 255 | YES | - | 最近更新人员 | 审计字段 |
# | Fbuy_date | varchar | 255 | YES | - | 购买日期 | 资产管理 |
# | Fuse_date | varchar | 255 | YES | - | 使用日期 | 资产管理 |
# | Frun_id | int | - | YES | `0` | 运营人员编号 | 责任人 |
# | Fhd_info | varchar | 255 | YES | - | 硬盘信息 | 详细配置字符串 |
# | Fgroup_id | int | - | YES | `0` | (分组ID) | 逻辑分组 |
# | Fstatus | int | - | YES | `0` | (状态) | 0:正常, 1:停用等 |
# | Frun_status | int | - | YES | `0` | (运行状态) | 在线/离线监控状态 |
# | Fpwd_level | int | - | YES | `0` | (密码等级) | 安全级别 |
# | Fcompany | int | - | YES | `0` | (所属公司ID) | 多租户或归属 |

