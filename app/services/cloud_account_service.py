# app/services/cloud_account_service.py
from typing import Optional, List, Tuple
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.dao.cloud_account_dao import CloudAccountDAO
from app.schemas.cloud_account_schema import (
    CloudAccountCreateRequest,
    CloudAccountUpdateRequest,
    CloudAccountResponse
)
from app.exceptions import ConflictError, ResourceNotFoundError
from app.utils.audit_logger import log_user_action

class CloudAccountService:
    @staticmethod
    def list_accounts(
        en_name: Optional[str] = None,
        cloud_provider: Optional[str] = None,
        page: int = 1,
        per_page: int = 20
    ) -> Tuple[List[CloudAccountResponse], int]:
        accounts, total = CloudAccountDAO.list_accounts(
            en_name=en_name,
            cloud_provider=cloud_provider,
            page=page,
            per_page=per_page
        )
        return [CloudAccountResponse(**CloudAccountDAO.serialize(a)) for a in accounts], total

    @staticmethod
    def get_account_by_id(account_id: int) -> CloudAccountResponse:
        account = CloudAccountDAO.get_by_id(account_id)
        if not account:
            raise ResourceNotFoundError("CloudAccount", account_id)
        return CloudAccountResponse(**CloudAccountDAO.serialize(account))

    @staticmethod
    def create_account(
        operator_id: int,
        request: CloudAccountCreateRequest
    ) -> CloudAccountResponse:
        try:
            account = CloudAccountDAO.create_account(
                cn_name=request.cn_name,
                en_name=request.en_name,
                ak=request.ak,
                sk=request.sk,
                cloud_provider=request.cloud_provider,
                allowed_roles=request.allowed_roles or ["admin"]
            )
        except IntegrityError:
            log_user_action(
                action='create_cloud_account',
                operator_id=operator_id,
                status='failed',
                error='en_name already exists'
            )
            raise ConflictError("Cloud account with this English name already exists")
        except SQLAlchemyError as e:
            log_user_action(
                action='create_cloud_account',
                operator_id=operator_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        log_user_action(
            action='create_cloud_account',
            operator_id=operator_id,
            target_type='cloud_account',
            target_id=account.id,
        )
        return CloudAccountResponse(**CloudAccountDAO.serialize(account))

    @staticmethod
    def update_account(
        operator_id: int,
        account_id: int,
        request: CloudAccountUpdateRequest
    ) -> CloudAccountResponse:
        account = CloudAccountDAO.get_by_id(account_id)
        if not account:
            raise ResourceNotFoundError("CloudAccount", account_id)

        update_data = request.model_dump(exclude_unset=True)
        clean_data = {k: v for k, v in update_data.items() if v is not None}

        if not clean_data:
            return CloudAccountResponse(**CloudAccountDAO.serialize(account))

        try:
            updated = CloudAccountDAO.update_account(account_id, clean_data)
        except IntegrityError:
            log_user_action(
                action='update_cloud_account',
                operator_id=operator_id,
                target_type='cloud_account',
                target_id=account_id,
                status='failed',
                error='Update caused uniqueness conflict'
            )
            raise ConflictError("Update conflicts with existing data")
        except SQLAlchemyError as e:
            log_user_action(
                action='update_cloud_account',
                operator_id=operator_id,
                target_type='cloud_account',
                target_id=account_id,
                status='failed',
                error=f'DB error: {str(e)}'
            )
            raise

        if not updated:
            raise ResourceNotFoundError("CloudAccount", account_id)

        log_user_action(
            action='update_cloud_account',
            operator_id=operator_id,
            target_type='cloud_account',
            target_id=account_id,
            details={'updated_fields': list(clean_data.keys())}
        )
        return CloudAccountResponse(**CloudAccountDAO.serialize(updated))

    @staticmethod
    def delete_account(
        operator_id: int,
        account_id: int
    ) -> CloudAccountResponse:
        account = CloudAccountDAO.get_by_id(account_id)
        if not account:
            raise ResourceNotFoundError("CloudAccount", account_id)

        CloudAccountDAO.delete_account(account_id)

        log_user_action(
            action='delete_cloud_account',
            operator_id=operator_id,
            target_type='cloud_account',
            target_id=account_id,
        )
        return CloudAccountResponse(**CloudAccountDAO.serialize(account))