# app/dao/oper_dao.py
from typing import List, Dict, Optional, Tuple, Any
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.attributes import InstrumentedAttribute
from app import db
from app.models.oper_group import OperGroup
from app.exceptions import ValidationError

class OperGroupDAO:
    @staticmethod
    def list_oper_groups(
        *,
        op_group: Optional[str] = None,
        owner: Optional[str] = None,
        backup_oper: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[Dict], int]:
        """
        分页查询业务组列表。
        - owner / backup_oper 为负责人姓名（支持中文），非系统用户名。
        - 模糊匹配使用 ilike（大小写不敏感）。
        返回 (业务组字典列表, 总数)
        """
        query = OperGroup.query

        if op_group:
            query = query.filter(OperGroup.op_group.ilike(f"%{op_group}%"))
        if owner:
            query = query.filter(OperGroup.owner.ilike(f"%{owner}%"))
        if backup_oper:
            query = query.filter(OperGroup.backup_oper.ilike(f"%{backup_oper}%"))

        total = query.count()
        items = query.paginate(page=page, per_page=per_page, error_out=False).items

        return [OperGroupDAO._serialize_oper_group(item) for item in items], total

    @staticmethod
    def get_by_gid(gid: int) -> Optional[Dict]:
        """根据 GID 获取业务组（负责人信息含中文）"""
        obj = OperGroup.query.get(gid)
        return OperGroupDAO._serialize_oper_group(obj) if obj else None
    
    @staticmethod
    def get_by_op_group(op_group: str) -> Optional[Dict]:
        """根据 op_group 精确查询（区分大小写？根据业务决定）"""
        obj = OperGroup.query.filter_by(op_group=op_group).first()
        return OperGroupDAO._serialize_oper_group(obj) if obj else None

    @staticmethod
    def exists_by_op_group(op_group: str) -> bool:
        """仅检查是否存在，性能更高"""
        return db.session.query(
            OperGroup.query.filter_by(op_group=op_group).exists()
        ).scalar()

    @staticmethod
    def create_oper_group(
        gid: int,
        op_group: str,
        owner: str,
        backup_oper: Optional[str] = None,
        description: Optional[str] = None
    ) -> Dict:
        """
        创建业务组。
        :param gid: 业务组唯一 ID（正整数）
        :param op_group: 业务组名称（如 "支付服务"）
        :param owner: 负责人姓名（支持中文，如 "张三"）
        :param backup_oper: 备岗负责人（可选，支持中文）
        :param description: 描述信息
        """
        obj = OperGroup(
            gid=gid,
            op_group=op_group,
            owner=owner,
            backup_oper=backup_oper,
            description=description
        )
        db.session.add(obj)
        db.session.commit()
        return OperGroupDAO._serialize_oper_group(obj)

    @staticmethod
    def update_oper_group(gid: int, update_data: Dict[str, Any]) -> Optional[Dict]:
        """
        安全更新业务组信息。
        仅允许更新以下字段（值由上层校验过）：
        - op_group: 业务组名
        - owner: 负责人姓名（支持中文）
        - backup_oper: 备岗负责人（支持中文）
        - description: 描述
        """
        obj = OperGroup.query.get(gid)
        if not obj:
            return None

        allowed_fields = {'op_group', 'owner', 'backup_oper', 'description'}
        for key, value in update_data.items():
            if key in allowed_fields and value is not None:
                setattr(obj, key, value)

        db.session.commit()
        return OperGroupDAO._serialize_oper_group(obj)

    @staticmethod
    def delete_by_gid(gid: int) -> Optional[Dict]:
        """删除指定 GID 的业务组"""
        obj = OperGroup.query.get(gid)
        if not obj:
            return None
        db.session.delete(obj)
        db.session.commit()
        return OperGroupDAO._serialize_oper_group(obj)

    # ------------------ 内部方法（返回 ORM 对象） ------------------

    @staticmethod
    def _get_model_by_gid(gid: int) -> Optional[OperGroup]:
        """供 Service 层调用，返回 ORM 对象（含中文负责人名）"""
        return OperGroup.query.get(gid)

    @staticmethod
    def _get_models_by_gids(gids: List[int]) -> List[OperGroup]:
        """批量获取 ORM 对象"""
        if not gids:
            return []
        return OperGroup.query.filter(OperGroup.gid.in_(gids)).all()

    # ------------------ 批量操作 ------------------

    @staticmethod
    def get_by_field_in(field: InstrumentedAttribute, values: List[Any]) -> List[Dict]:
        """按字段批量查询（如 gid in [...]）"""
        if not values:
            return []
        objs = OperGroup.query.filter(field.in_(values)).all()
        return [OperGroupDAO._serialize_oper_group(obj) for obj in objs]

    @staticmethod
    def bulk_insert(records: List[Dict[str, Any]]) -> bool:
        """
        批量插入业务组记录。
        每条记录必须包含：gid, op_group, owner
        可选：backup_oper（负责人姓名，支持中文）, description

        :raises ValidationError: 记录缺少必需字段（数据结构不合法）
        :return: True=插入成功；False=records 为空 或 数据库写入失败
        """
        if not records:
            return False

        # 入参校验必须放在 try **之外**：
        # 原实现把它写在 try 内 raise ValueError，却被下面的
        # `except (SQLAlchemyError, ValueError)` 一并吞掉转成 return False，
        # 调用方（OperGroupService.bulk_insert）永远收不到「缺字段」的信号，
        # 只能看到一个含义模糊的 False，无法区分「数据非法」与「DB 写失败」。
        for rec in records:
            if not all(k in rec for k in ['gid', 'op_group', 'owner']):
                raise ValidationError("Missing required fields: gid, op_group, owner")

        try:
            objects = [
                OperGroup(
                    gid=rec['gid'],
                    op_group=rec['op_group'],
                    owner=rec['owner'],
                    backup_oper=rec.get('backup_oper'),
                    description=rec.get('description')
                )
                for rec in records
            ]
            db.session.add_all(objects)
            db.session.commit()
            return True
        except SQLAlchemyError as e:
            # 仅吞数据库写入失败，保持原有的 bool 返回契约
            db.session.rollback()
            current_app.logger.error(f"Bulk insert failed: {e}")
            return False

    @staticmethod
    def bulk_delete_by_exact_match(records: List[Dict[str, Any]]) -> int:
        """
        精确匹配批量删除（AND 条件）。
        支持任意字段组合，包括中文负责人名。
        """
        if not records:
            return 0
        deleted_count = 0
        try:
            for record in records:
                filters = []
                for field_name, value in record.items():
                    if hasattr(OperGroup, field_name):
                        column = getattr(OperGroup, field_name)
                        filters.append(column == value)
                if filters:
                    deleted_count += OperGroup.query.filter(*filters).delete()
            db.session.commit()
            return deleted_count
        except SQLAlchemyError:
            db.session.rollback()
            raise

    # ------------------ 统一序列化 ------------------

    @staticmethod
    def _serialize_oper_group(obj: OperGroup) -> Dict:
        """序列化为字典，包含中文负责人信息"""
        if obj is None:
            return None  # type: ignore
        return {
            "gid": obj.gid,
            "op_group": obj.op_group,
            "owner": obj.owner,
            "backup_oper": obj.backup_oper,
            "description": obj.description,
        }