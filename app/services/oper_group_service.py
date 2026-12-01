# app/services/oper_group_service.py
from typing import List, Tuple
from sqlalchemy.orm.attributes import InstrumentedAttribute
from sqlalchemy.exc import IntegrityError
from app.dao.oper_group_dao import OperGroupDAO
from app.schemas.oper_group_schema import OperGroupResponse
from app.utils.audit_logger import log_user_action
from app.exceptions import ConflictError, ResourceNotFoundError


class OperGroupService:
    @staticmethod
    def list_oper_groups(
        *,
        op_group: str | None = None,
        owner: str | None = None,
        backup_oper: str | None = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[OperGroupResponse], int]:
        oper_dicts, total = OperGroupDAO.list_oper_groups(
            op_group=op_group,
            owner=owner,
            backup_oper=backup_oper,
            page=page,
            per_page=per_page
        )
        items = [OperGroupResponse(**item) for item in oper_dicts]
        return items, total

    @staticmethod
    def get_by_gid(gid: int) -> OperGroupResponse:
        data = OperGroupDAO.get_by_gid(gid)
        if not data:
            raise ResourceNotFoundError(resource_type="Oper Group", resource_id=gid)
        return OperGroupResponse(**data)

    @staticmethod
    def create_oper_group(
        operator_id: int,
        data: dict
    ) -> OperGroupResponse:
        gid = data.get('gid')
        op_group = data.get('op_group')

        if OperGroupDAO.get_by_gid(gid):
            error_msg = f"GID {gid} already exists"
            log_user_action(
                action='create_oper_group',
                operator_id=operator_id,
                status='failed',
                error=error_msg,
                details={'attempted_gid': gid, 'attempted_op_group': op_group}
            )
            raise ConflictError(error_msg)

        if OperGroupDAO.get_by_op_group(op_group):
            error_msg = f"OP Group '{op_group}' already exists"
            log_user_action(
                action='create_oper_group',
                operator_id=operator_id,
                status='failed',
                error=error_msg,
                details={'attempted_gid': gid, 'attempted_op_group': op_group}
            )
            raise ConflictError(error_msg)

        try:
            created = OperGroupDAO.create_oper_group(**data)
            response = OperGroupResponse(**created)
            log_user_action(
                action='create_oper_group',
                operator_id=operator_id,
                details={
                    'gid': response.gid,
                    'op_group': response.op_group,
                    'owner': response.owner,
                    'backup_oper': response.backup_oper
                }
            )
            return response
        except IntegrityError as e:
            # 并发创建导致的唯一约束冲突
            error_msg = "Database integrity violation during creation"
            log_user_action(
                action='create_oper_group',
                operator_id=operator_id,
                status='failed',
                error=error_msg,
                details={'attempted_gid': gid, 'attempted_op_group': op_group}
            )
            raise ConflictError("Oper group already exists") from e
        except Exception as e:
            log_user_action(
                action='create_oper_group',
                operator_id=operator_id,
                status='failed',
                error=str(e),
                details={'attempted_gid': gid, 'attempted_op_group': op_group}
            )
            raise

    @staticmethod
    def update_oper_group(
        operator_id: int,
        gid: int,
        update_data: dict
    ) -> OperGroupResponse:
        existing = OperGroupDAO.get_by_gid(gid)
        if not existing:
            log_user_action(
                action='update_oper_group',
                operator_id=operator_id,
                status='failed',
                error='Oper group not found',
                details={'gid': gid}
            )
            raise ResourceNotFoundError(resource_type="Oper Group", resource_id=gid)

        if 'op_group' in update_data:
            new_op_group = update_data['op_group']
            existing_with_same_name = OperGroupDAO.get_by_op_group(new_op_group)
            if existing_with_same_name and existing_with_same_name['gid'] != gid:
                error_msg = f"OP Group '{new_op_group}' is already used by another group"
                log_user_action(
                    action='update_oper_group',
                    operator_id=operator_id,
                    status='failed',
                    error=error_msg,
                    details={'gid': gid, 'attempted_op_group': new_op_group}
                )
                raise ConflictError(error_msg)

        try:
            updated = OperGroupDAO.update_oper_group(gid, update_data)
            if not updated:
                # 理论上不应发生，但防御性处理
                log_user_action(
                    action='update_oper_group',
                    operator_id=operator_id,
                    status='failed',
                    error='Update affected zero rows',
                    details={'gid': gid}
                )
                raise ResourceNotFoundError(resource_type="Oper Group", resource_id=gid)

            response = OperGroupResponse(**updated)
            log_user_action(
                action='update_oper_group',
                operator_id=operator_id,
                details={
                    'gid': gid,
                    'updated_fields': list(update_data.keys()),
                    'new_owner': update_data.get('owner'),
                    'new_backup_oper': update_data.get('backup_oper')
                }
            )
            return response

        except IntegrityError as e:
            error_msg = "Update caused a uniqueness conflict"
            log_user_action(
                action='update_oper_group',
                operator_id=operator_id,
                status='failed',
                error=error_msg,
                details={'gid': gid}
            )
            raise ConflictError("Oper group name already exists") from e

        except Exception as e:
            log_user_action(
                action='update_oper_group',
                operator_id=operator_id,
                status='failed',
                error=str(e),
                details={'gid': gid}
            )
            raise

    @staticmethod
    def delete_by_gid(
        operator_id: int,
        gid: int
    ) -> OperGroupResponse:
        existing = OperGroupDAO.get_by_gid(gid)
        if not existing:
            log_user_action(
                action='delete_oper_group',
                operator_id=operator_id,
                status='failed',
                error='Oper group not found',
                details={'gid': gid}
            )
            raise ResourceNotFoundError(resource_type="Oper Group", resource_id=gid)

        try:
            deleted = OperGroupDAO.delete_by_gid(gid)
            if not deleted:
                log_user_action(
                    action='delete_oper_group',
                    operator_id=operator_id,
                    status='failed',
                    error='Delete affected zero rows',
                    details={'gid': gid}
                )
                raise ResourceNotFoundError(resource_type="Oper Group", resource_id=gid)

            log_user_action(
                action='delete_oper_group',
                operator_id=operator_id,
                details={
                    'gid': gid,
                    'op_group': deleted['op_group'],
                    'owner': deleted['owner']
                }
            )
            return OperGroupResponse(**deleted)
        except Exception as e:
            log_user_action(
                action='delete_oper_group',
                operator_id=operator_id,
                status='failed',
                error=str(e),
                details={'gid': gid}
            )
            raise

    @staticmethod
    def get_by_field_in(field: InstrumentedAttribute, values: List) -> List[OperGroupResponse]:
        dicts = OperGroupDAO.get_by_field_in(field, values)
        return [OperGroupResponse(**d) for d in dicts]

    @staticmethod
    def bulk_insert(
        operator_id: int,
        records: List[dict]
    ) -> bool:
        try:
            success = OperGroupDAO.bulk_insert(records)
            log_user_action(
                action='bulk_insert_oper_groups',
                operator_id=operator_id,
                details={
                    'count': len(records),
                    'sample_op_groups': [r.get('op_group') for r in records[:3]]
                }
            )
            return success
        except IntegrityError as e:
            log_user_action(
                action='bulk_insert_oper_groups',
                operator_id=operator_id,
                status='failed',
                error="Bulk insert violated uniqueness constraint",
                details={'attempted_count': len(records)}
            )
            raise ConflictError("One or more records conflict with existing data") from e
        except Exception as e:
            log_user_action(
                action='bulk_insert_oper_groups',
                operator_id=operator_id,
                status='failed',
                error=str(e),
                details={'attempted_count': len(records)}
            )
            raise

    @staticmethod
    def bulk_delete_by_exact_match(
        operator_id: int,
        records: List[dict]
    ) -> int:
        try:
            deleted_count = OperGroupDAO.bulk_delete_by_exact_match(records)
            log_user_action(
                action='bulk_delete_oper_groups',
                operator_id=operator_id,
                details={
                    'deleted_count': deleted_count,
                    'attempted_count': len(records),
                    'sample_criteria': records[:2]
                }
            )
            return deleted_count
        except Exception as e:
            log_user_action(
                action='bulk_delete_oper_groups',
                operator_id=operator_id,
                status='failed',
                error=str(e),
                details={'attempted_count': len(records)}
            )
            raise