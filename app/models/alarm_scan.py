# app/models/alarm_scan.py
"""告警扫描模型（2026-12 告警扫描平台化 Phase 3）。

六张表：
- scan_profiles：老脚本硬编码业务过滤规则的 profile 化（per 云+账号 JSON 配置，
  种子数据经 API 录入不入仓库——内含真实资源 ID，脱敏红线）
- scans：扫描任务行（状态机列约定见 app/utils/task_runner.py）+ 结果统计
- scan_findings：扫描结果行（**复制**资源字段——资产表是现役态会被后续同步
  覆盖，finding 复制后扫描结果永久可复现）
- alarm_ns_type_maps：告警 Namespace ↔ 资源类型映射元数据（ALL/TAG/GROUP
  覆盖判定的依据；种子 JSON 随代码入仓库——公开元数据，启动时幂等灌入）
- scan_schedules：每账号一条的定时扫描计划（调度器 tick 到点触发，不建任务行）
- scan_shields：真豁免监控的资源屏蔽（处置闭环：报表派生 disposition，
  资源释放自动失效，到期重新浮出复核）
"""
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, Column, Index, Integer, String,
                        Text, UniqueConstraint)

from app import db
from app.models.base import DateTime6
from app.utils.task_runner import register_task_entity


def _utcnow() -> datetime:
    """库内 naive UTC 契约（docs/development.md）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ScanProfile(db.Model):
    """扫描过滤配置（per 云 + 账号；account_en_name 为 NULL = 云级默认）。

    config_json 结构见 app/schemas/alarm_scan_schema.py::ScanProfileConfig
    （与老脚本业务规则一一对应：类型黑/白名单、地域排除、标签子串排除、
    状态排除、ID 排除、"视为已监控"白名单（支持通配）、名称前缀排除、
    全局规则覆盖类型、规则启停开关、展示截断）。
    """
    __tablename__ = 'scan_profiles'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        UniqueConstraint('provider', 'account_en_name', 'name',
                         name='uq_scan_profile_provider_account_name'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)
    provider = Column(String(20), nullable=False)
    account_en_name = Column(String(100))          # NULL = 云级默认 profile
    config_json = Column(Text, nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_by = Column(Integer)
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    updated_at = Column(DateTime6, nullable=False, default=_utcnow, onupdate=_utcnow)

    def __repr__(self):
        return f"<ScanProfile(id={self.id}, name='{self.name}', provider='{self.provider}', account='{self.account_en_name}')>"


class Scan(db.Model):
    """扫描任务行 + 结果统计。"""
    __tablename__ = 'scans'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False, index=True)
    provider = Column(String(20), nullable=False)

    # 数据基线（发起时解析的最近可用同步；结果可追溯，但不支持对旧基线重算）
    resource_sync_id = Column(Integer, nullable=False)
    alarm_sync_id = Column(Integer, nullable=False)
    profile_id = Column(Integer)                    # 实际生效的 profile（自动解析后回填）
    scope_json = Column(Text, nullable=False)       # {mode: all|filtered|selected, ...}

    # --- 任务状态机 ---
    status = Column(String(20), nullable=False, default='pending')
    # pending / running / success / failed（扫描是纯库内计算，无 partial）
    phase = Column(String(20))                      # compute / persist
    progress = Column(Integer, default=0)
    error = Column(Text)
    warning = Column(Text)
    cancel_requested = Column(Boolean, nullable=False, default=False)

    stats_json = Column(Text)                       # 分类计数 + 按类型分组（见 service）

    created_by = Column(Integer)
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    started_at = Column(DateTime6)
    finished_at = Column(DateTime6)

    def __repr__(self):
        return f"<Scan(id={self.id}, account='{self.account_en_name}', status='{self.status}')>"


class ScanFinding(db.Model):
    """扫描结果行（仅记录"有问题"的资源；被覆盖的资源只进统计不落行）。

    finding_type:
    - UNCOVERED：未配任何告警规则
    - SUSPECTED_COVERED：仅被 TAG/GROUP 绑定规则覆盖（疑似已覆盖，单独分组）
    """
    __tablename__ = 'scan_findings'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        Index('ix_scan_finding_scan_type', 'scan_id', 'finding_type'),
        Index('ix_scan_finding_scan_restype', 'scan_id', 'resource_type'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    scan_id = Column(Integer, nullable=False)
    # 资源字段复制（非外键）：资产表是现役态，复制保证扫描结果永久可复现
    resource_id = Column(String(255), nullable=False)
    resource_name = Column(String(512))
    resource_type = Column(String(128))
    region = Column(String(64))
    finding_type = Column(String(24), nullable=False)
    suspect_reason = Column(Text)   # SUSPECTED_COVERED 时记录 [{alarm_id, scope, tag_key, ...}]

    def __repr__(self):
        return f"<ScanFinding(id={self.id}, scan_id={self.scan_id}, rid='{self.resource_id}', type='{self.finding_type}')>"


class AlarmNsTypeMap(db.Model):
    """告警 Namespace ↔ 资源类型 LIKE 模式映射（ALL/TAG/GROUP 覆盖判定元数据）。

    resource_type_pattern 用 SQL LIKE 通配（% 任意串、_ 单字符），判定时等价
    转换为 fnmatch（% → *、_ → ?）。种子数据 app/data/alarm_ns_type_map_seed.json
    启动幂等灌入；运维可经管理接口增改（新资源类型上线自助补充）。
    """
    __tablename__ = 'alarm_ns_type_maps'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        UniqueConstraint('provider', 'namespace', 'resource_type_pattern',
                         name='uq_ns_type_map'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    provider = Column(String(20), nullable=False)
    namespace = Column(String(128), nullable=False)
    resource_type_pattern = Column(String(256), nullable=False)
    note = Column(String(512))

    def __repr__(self):
        return f"<AlarmNsTypeMap(id={self.id}, {self.provider}:{self.namespace} -> {self.resource_type_pattern})>"


class ScanSchedule(db.Model):
    """定时扫描计划（每账号一条，account_en_name 唯一）。

    不是任务实体：不由 task_runner 管理、不建扫描任务行。调度器 tick job 每
    60s 调 AlarmScanService.run_due_schedules()，到点后复用 start_scan 发起
    普通扫描任务（定时/手动天然互斥：运行中触发记为 skipped_in_flight）。

    last_run_at 是「最近一次到期**尝试**」时间（含冲突跳过/失败），用于计算
    下次到期与防止 tick 重试风暴；last_status 取值 triggered / skipped_in_flight
    / error。
    """
    __tablename__ = 'scan_schedules'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False, unique=True)
    enabled = Column(Boolean, nullable=False, default=True)
    interval_minutes = Column(Integer, nullable=False)
    profile_id = Column(Integer)                    # NULL = 触发时自动解析
    scope = Column(JSON)                            # NULL = 默认 ScanScope（mode=all）
    last_run_at = Column(DateTime6)                 # 最近一次到期尝试（含跳过/失败）
    last_status = Column(String(32))                # triggered / skipped_in_flight / error
    last_error = Column(Text)                       # 错误摘要（≤500 字符，成功触发清空）
    created_by = Column(Integer)
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    updated_at = Column(DateTime6, nullable=False, default=_utcnow, onupdate=_utcnow)

    def __repr__(self):
        return f"<ScanSchedule(id={self.id}, account='{self.account_en_name}', interval={self.interval_minutes}m, enabled={self.enabled})>"


class ScanShield(db.Model):
    """扫描屏蔽（真豁免监控的资源，处置闭环）。

    键为 (account_en_name, resource_id)：account_en_name 全局唯一、一账号一厂商，
    因此同一张表天然支持多云/多账号，不需要额外 provider 列。

    status 是**库内**状态，取值 active / released / revoked：
    - active：屏蔽生效中（可能已到期，见下）
    - released：资源已从当前资产清单消失，扫描开始时自动失效（系统动作）
    - revoked：用户手动解除

    「已到期」不落库，是读取时派生态：status='active' 且 expires_at 非空且
    <= now。到期行仍保持 active，报表侧派生为 expired 重新浮出作为复核提示；
    用户续期（PUT expires_at）即可恢复 shielded。expires_at 为 NULL 表示永久。
    """
    __tablename__ = 'scan_shields'
    __bind_key__ = 'InteTool'
    __table_args__ = (
        UniqueConstraint('account_en_name', 'resource_id',
                         name='uq_scan_shield_account_resource'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_en_name = Column(String(100), nullable=False)
    resource_id = Column(String(255), nullable=False)
    # 入库时快照，仅展示用，不参与匹配（匹配键只有 account_en_name + resource_id）
    resource_name = Column(String(512))
    reason = Column(Text, nullable=False)
    expires_at = Column(DateTime6)                  # NULL = 永久屏蔽
    status = Column(String(16), nullable=False, default='active')
    created_by = Column(Integer)
    created_at = Column(DateTime6, nullable=False, default=_utcnow)
    updated_at = Column(DateTime6, nullable=False, default=_utcnow, onupdate=_utcnow)

    def __repr__(self):
        return (f"<ScanShield(id={self.id}, account='{self.account_en_name}', "
                f"rid='{self.resource_id}', status='{self.status}')>")


# 崩溃恢复注册
register_task_entity(Scan)
