# app/models/scheduler.py
"""调度器配置模型：scheduler_settings 为单行配置表（恒一行 id=1）。

运行期配置以库内为准；表无行时接口层返回 settings.py 中的
EMAIL_POLL_DEFAULT_INTERVAL_SECONDS 出厂默认（GET 不落库）。
不是任务实体，不要调用 register_task_entity。
"""
from datetime import datetime, timezone

from app import db
from app.models.base import DateTime6


def utcnow():
    """库内 naive UTC 契约：aware now 剥离 tzinfo（与 DateTime6 列语义一致）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SchedulerSettings(db.Model):
    """单行配置表：恒一行 id=1，保存邮件轮询开关、间隔与错误通知机器人。"""
    __tablename__ = 'scheduler_settings'
    __bind_key__ = 'InteTool'

    id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    email_poll_enabled = db.Column(
        db.Boolean, nullable=False, default=True, comment='邮件轮询总开关')
    email_poll_interval_seconds = db.Column(
        db.Integer, nullable=False, default=60,
        comment='邮件轮询间隔（秒），接口校验下限5上限3600')
    error_notify_bot_id = db.Column(
        db.Integer, nullable=True,
        comment='错误通知机器人 ID（notification_bots.id）；null=仅记日志不外发')
    updated_at = db.Column(
        DateTime6, nullable=False, default=utcnow, comment='最近修改时间')

    def __repr__(self):
        return (f"<SchedulerSettings(id={self.id}, enabled={self.email_poll_enabled}, "
                f"interval={self.email_poll_interval_seconds})>")