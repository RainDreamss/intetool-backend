# app/models/alarm_rule.py
"""告警规则模型（2026-12 告警扫描平台化 Phase 2）。

存储哲学（与资产表不同）：规则与关联展开是**扫描的输入数据**，没有资产级
历史保留需求——per 账号 delete-and-replace（同一成功同步事务内整替），
alarm_rule_syncs 行保留计数与 scope 分布供趋势/排查。

scope 统一枚举见 app/services/cid_data_service.py 模块头（INSTANCE / ALL /
TAG / GROUP / GLOBAL_DIMENSION / PARSE_ERROR），各云差异全部在适配层消化：
- 阿里/腾讯：CID 原生 scope 直通
- 华为：关联行补 INSTANCE；ALL_INSTANCE / RESOURCE_GROUP 规则需回读规则表
  合成 scope 行（Phase 5，否则海量误报——华为展开表左表是资源侧，无关联
  资源的规则整行消失）
- 火山：resource_id 非空行补 INSTANCE；NaN 行（全局规则）标
  GLOBAL_DIMENSION（扫描判定忽略）；⚠️ CID 火山展开表无 alarm_id 列，
  规则 ID 在原生 id 列，适配层负责映射
"""
from datetime import datetime, timezone

from sqlalchemy import (Boolean, Column, Index, Integer, String,
                        Text, UniqueConstraint)

from app import db
from app.models.base import DateTime6
from app.utils.task_runner import register_task_entity


def _utcnow() -> datetime:
    """库内 naive UTC 契约（docs/development.md）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AlarmRuleSync(db.Model):
    """告警规则同步运行记录 = 后台任务行（规则清单 + 关联展开两阶段）。"""
    __tablename__ = 'alarm_rule_syncs'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False, index=True)
    provider = Column(String(20), nullable=False)

    # --- 任务状态机（task_runner 崩溃恢复依赖 status/error/finished_at）---
    status = Column(String(20), nullable=False, default='pending')
    # pending / running / success / failed（规则侧无独立概览计数，无 partial）
    phase = Column(String(20))                    # fetch / persist
    progress = Column(Integer, default=0)
    error = Column(Text)
    # 非致命警示（如"0 规则可能是权限静默失败"、"N 行 PARSE_ERROR"）——
    # status=success 时也可能有值，前端应展示
    warning = Column(Text)
    cancel_requested = Column(Boolean, nullable=False, default=False)

    # --- 结果计数（趋势数据源）---
    rule_count = Column(Integer, default=0)
    assoc_count = Column(Integer, default=0)
    scope_counts_json = Column(Text)              # {"INSTANCE": n, "ALL": n, ...}

    created_by = Column(Integer)
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    started_at = Column(DateTime6)
    finished_at = Column(DateTime6)

    def __repr__(self):
        return f"<AlarmRuleSync(id={self.id}, account='{self.account_en_name}', status='{self.status}')>"


class AlarmRule(db.Model):
    """现役告警规则（per 账号 delete-and-replace，归一化列 + raw_json 原生全量）。"""
    __tablename__ = 'alarm_rules'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        UniqueConstraint('account_en_name', 'alarm_id', name='uq_alarm_rule_account_alarm'),
        Index('ix_alarm_rule_acct_ns', 'account_en_name', 'namespace'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False)
    provider = Column(String(20), nullable=False)
    sync_id = Column(Integer, nullable=False)     # 写入本行的同步运行
    alarm_id = Column(String(255), nullable=False)  # 云原生规则 ID（str cast；火山由 id 列映射）
    alarm_name = Column(String(512))
    namespace = Column(String(128))               # ALL 覆盖判定键（阿里 acs_ecs_dashboard / 腾讯 QCE.CVM / 华为 SYS.ECS / 火山 namespace）
    product_category = Column(String(64))         # 阿里特有（ecs 等），其余云 NULL
    enabled = Column(Boolean)                     # 归一化启停（NULL=云侧无此概念或无法识别）
    rule_type_raw = Column(String(64))            # 云原生类型（华为 type 枚举含 ALL_INSTANCE——Phase 5 合成 scope 行的依据；阿里 SourceType 等）
    regions_json = Column(Text)                   # 规则覆盖地域 list：华为 [alarm_region_id] / 腾讯策略 Region 数组 / 阿里、火山空
    raw_json = Column(Text)

    def __repr__(self):
        return f"<AlarmRule(id={self.id}, alarm_id='{self.alarm_id}', ns='{self.namespace}')>"


class AlarmRuleResource(db.Model):
    """规则×资源关联展开行（per 账号 delete-and-replace）。

    resource_id 可空：ALL/TAG/GROUP/PARSE_ERROR/GLOBAL_DIMENSION 行没有具体
    资源 ID——**不能统一 WHERE resource_id IS NOT NULL**，那会把 ALL 覆盖
    语义整层丢掉（扫描判定必须按 scope 分流）。
    """
    __tablename__ = 'alarm_rule_resources'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        Index('ix_alarm_res_acct_scope_rid', 'account_en_name', 'scope', 'resource_id'),
        Index('ix_alarm_res_acct_alarm', 'account_en_name', 'alarm_id'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False)
    provider = Column(String(20), nullable=False)
    sync_id = Column(Integer, nullable=False)
    alarm_id = Column(String(255), nullable=False)
    resource_id = Column(String(255))             # 仅 INSTANCE 行非空
    scope = Column(String(20), nullable=False)    # cid_data_service 统一枚举
    namespace = Column(String(128))               # 反规范化：ALL/TAG/GROUP 判定免 join 规则表
    # 腾讯 TAG/GROUP 形态附加列（其余云 NULL）：
    tag_key = Column(String(256))
    tag_value = Column(String(512))
    instance_group_id = Column(String(64))
    # 腾讯绑定对象地域（CID 展开表小写 region 列——与大写 Region 策略数组
    # 同表冲突，MySQL 大小写不敏感，落库前必须改名）：
    object_region = Column(String(64))
    # 腾讯策略覆盖地域数组（CID 展开表大写 Region 列，ALL 判定的地域条件）：
    policy_regions_json = Column(Text)
    raw_json = Column(Text)                       # 仅非规范列有值的云存（腾讯），阿里为省体量不存

    def __repr__(self):
        return f"<AlarmRuleResource(id={self.id}, alarm='{self.alarm_id}', rid='{self.resource_id}', scope='{self.scope}')>"


# 崩溃恢复注册
register_task_entity(AlarmRuleSync)
