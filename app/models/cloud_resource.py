# app/models/cloud_resource.py
"""云资产清单模型（2026-12 告警扫描平台化 Phase 1）。

存储哲学（与交接文档"快照版本化"不同，按用户产品方向修正）：
- cloud_resources 是**现役资产表**：per 账号唯一 (account_en_name, resource_id)，
  每次刷新 upsert；本轮未见到的行标记 status='gone'（软删，保留 first/last_seen，
  为后期资产管理的趋势/diff 留数据）。资源数据是持久化资产，不是一次性快照。
- resource_syncs 是每次刷新的运行记录，同时充当后台任务状态机行
  （status/error/finished_at 约定见 app/utils/task_runner.py）。
"""
from datetime import datetime, timezone

from sqlalchemy import (Boolean, Column, Index, Integer, String,
                        Text, UniqueConstraint)

from app import db
from app.models.base import DateTime6
from app.utils.task_runner import register_task_entity


def _utcnow() -> datetime:
    """库内 naive UTC 契约（docs/development.md）：aware now 剥离 tzinfo。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ResourceSync(db.Model):
    """云资产刷新运行记录 = 后台任务行。"""
    __tablename__ = 'resource_syncs'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False, index=True)
    provider = Column(String(20), nullable=False)

    # --- 任务状态机（task_runner 崩溃恢复依赖 status/error/finished_at 三列）---
    status = Column(String(20), nullable=False, default='pending')
    # pending / running / success / partial / failed
    phase = Column(String(20))                    # counts / details（进度展示）
    progress = Column(Integer, default=0)         # 0-100
    error = Column(Text)
    cancel_requested = Column(Boolean, nullable=False, default=False)

    # --- 一致性校验（双保险：strict 下 CIDError 显式失败，防云侧成功返回假 0/偏少）---
    expected_total = Column(Integer)              # 概览计数合计
    fetched_total = Column(Integer)               # 本轮明细拉取行数
    upserted_count = Column(Integer, default=0)   # 落库新增/更新行数
    gone_count = Column(Integer, default=0)       # 本轮标记消失行数

    # --- 概览计数（原样 JSON 保存，资产页概览与趋势数据源）---
    summary_by_type = Column(Text)                # [{"group_name": ..., "count": ...}]
    summary_by_region = Column(Text)

    created_by = Column(Integer)                  # user id
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    started_at = Column(DateTime6)
    finished_at = Column(DateTime6)

    def __repr__(self):
        return f"<ResourceSync(id={self.id}, account='{self.account_en_name}', status='{self.status}')>"


class CloudResource(db.Model):
    """现役云资产行（各云原生字段经 cid_data_service 归一化后落库）。

    归一化约定：
    - resource_id / alarm 关联键一律 str cast（CID 无 dtype 保证，可能混 int/NaN）
    - resource_type：华为 `provider.type`（如 ecs.cloudservers）、火山 `service.resource_type`、
      阿里 `ACS::ECS::Instance` 原样、腾讯 `qcs::cvm::instance` 原样
    - resource_name：腾讯无 ResourceName，取 ResourceAlias
    - 云原生字段全量进 raw_json，归一化列只挑资产页/扫描需要的
    """
    __tablename__ = 'cloud_resources'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        UniqueConstraint('account_en_name', 'resource_id', name='uq_cloud_resource_account_rid'),
        Index('ix_cloud_resource_acct_type', 'account_en_name', 'resource_type'),
        Index('ix_cloud_resource_acct_region', 'account_en_name', 'region'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False)
    provider = Column(String(20), nullable=False)
    resource_id = Column(String(255), nullable=False)
    resource_name = Column(String(512))
    resource_type = Column(String(128))
    region = Column(String(64))
    zone = Column(String(64))
    # 云原生状态（华为 provisioning_state 等，profile 状态排除用）；多数云为 NULL
    status_native = Column(String(64))
    # 资源创建时间：各云格式尽力解析为 naive UTC，解析失败置 NULL（原文保留在 raw_json）
    created_at_resource = Column(DateTime6)
    tags_json = Column(Text)                      # [{"key": ..., "value": ...}] 归一小写键
    raw_json = Column(Text)                       # 云原生字段全量

    status = Column(String(16), nullable=False, default='active')  # active / gone
    first_seen_sync_id = Column(Integer)
    last_seen_sync_id = Column(Integer)
    first_seen_at = Column(DateTime6, nullable=False, default=_utcnow)
    last_seen_at = Column(DateTime6, nullable=False, default=_utcnow)

    def __repr__(self):
        return f"<CloudResource(id={self.id}, rid='{self.resource_id}', type='{self.resource_type}', status='{self.status}')>"


# 崩溃恢复注册：create_app 启动时把遗留 pending/running 的同步任务标记 failed
register_task_entity(ResourceSync)
