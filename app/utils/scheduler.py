# app/utils/scheduler.py
"""进程内定时任务调度基建（gunicorn 单 worker 部署前提专用）。

与 task_runner 的分工：
- task_runner：按需触发的「分钟级长任务」（HTTP 提交、任务实体行、进度/取消/去重/崩溃恢复）；
- 本模块：常驻周期任务（邮件轮询秒级频率、定时扫描到点触发等），**不建任务行**。
  定时扫描只由本模块到点触发，执行仍走 task_runner.submit_task（长任务纪律不变，
  TaskAlreadyRunning 视为跳过本轮：定时/手动天然互斥）。

两条纪律（对齐 task_runner）：
- 唯一收口：所有 job 的注册/改期/暂停经本模块，业务代码不直接触碰 scheduler 对象；
  将来多 worker 形态本模块整体替换为 Celery beat + worker。
- 门禁：SCHEDULER_ENABLED=false 一律不启动；APP_PROFILE=test 默认不启动，但
  env/.env 显式 SCHEDULER_ENABLED=true 视为 opt-in 覆盖（本地测试机跑真实邮件
  轮询验证用）。pytest 由 conftest 注入 SCHEDULER_ENABLED=false 锁死，不受
  本机 .env 影响（隔离红线：测试进程不得拉调度线程连真实 IMAP/云 API）。

停机恢复语义（2026-12-09 拍板：恢复立即重跑）：job_defaults 设 coalesce=True +
misfire_grace_time=None，停机期错过的触发点不逐个回放、合并为恢复时立即补跑一次；
job 注册一律带 next_run_time=now（进程起来即跑一轮）。邮件不丢：未读标记在邮件
服务器上，停机期堆积恢复后首轮全部拉走。

APScheduler 锁 3.x（BackgroundScheduler API，见 requirements.txt）；4.x 为不兼容重写。
"""
import logging
import threading

logger = logging.getLogger("app.scheduler")

# 邮件轮询 job 句柄（create_app 经 register_email_poll_job 注册，PUT 配置可补注册/改期）
EMAIL_POLL_JOB_ID = "email_poll"

# 定时扫描 tick job（固定检查粒度，不可配；扫描计划本身存 scan_schedules 表）
SCAN_TICK_JOB_ID = "scan_schedule_tick"
SCAN_TICK_SECONDS = 60

_scheduler = None       # BackgroundScheduler 单例（单 worker 部署，每进程只有一个 app 实例）
_lock = threading.Lock()


def init_scheduler(app) -> bool:
    """创建并启动进程内调度器（幂等）。返回是否实际启动。

    三种情况不启动（都记日志说明原因）：配置开关关闭、test profile、已在运行。
    调度器空转无害：各业务 job 由各自模块的注册入口挂上来。
    """
    global _scheduler
    if not app.config.get("SCHEDULER_ENABLED", True):
        logger.info("scheduler not started: SCHEDULER_ENABLED=false")
        return False
    if app.config.get("APP_PROFILE") == "test" and not app.config.get(
            "SCHEDULER_ENABLED_EXPLICIT", False):
        logger.info("scheduler not started: APP_PROFILE=test "
                    "(set SCHEDULER_ENABLED=true explicitly to opt in)")
        return False
    with _lock:
        if _scheduler is not None and _scheduler.running:
            logger.warning("scheduler already running; skip re-init")
            return False
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(
            timezone="UTC",  # 与库内 naive-UTC 时间契约一致，不受本机时区/DST 影响；
            # 必须大写 "UTC"：zoneinfo 无小写 "utc" 键，会抛 ZoneInfoNotFoundError
            job_defaults={
                "coalesce": True,           # 停机期错过的多次触发合并为一次补跑
                "max_instances": 1,         # 上一轮未完则本轮触发跳过（不并发、不堆积）
                "misfire_grace_time": None, # 错过的触发永不过期作废（配合 coalesce 实现恢复即补跑）
            },
        )
        sched.start()
        _scheduler = sched
        app.extensions["scheduler"] = sched
    logger.info("in-process scheduler started (APScheduler BackgroundScheduler)")
    return True


def shutdown_scheduler() -> None:
    """关闭调度器（幂等；进程优雅退出或显式停用场景）。"""
    global _scheduler
    with _lock:
        sched, _scheduler = _scheduler, None
    if sched is not None:
        try:
            sched.shutdown(wait=False)
            logger.info("in-process scheduler shut down")
        except Exception:
            logger.exception("scheduler shutdown failed")


def is_scheduler_running() -> bool:
    return _scheduler is not None and _scheduler.running


def _add_email_poll_job(app, fn, interval_seconds: int) -> None:
    """挂载邮件轮询 interval job（幂等 replace_existing）。

    next_run_time=now 实现「进程启动即跑一轮 / 停机恢复立即重跑」（2026-12-09
    拍板）；任务函数在独立 app context 内运行（调度线程无 Flask 上下文）。
    """
    from datetime import datetime, timezone

    def _job():
        with app.app_context():
            fn()

    _scheduler.add_job(
        _job,
        trigger="interval",
        seconds=interval_seconds,
        id=EMAIL_POLL_JOB_ID,
        name="email poll",
        next_run_time=datetime.now(timezone.utc),
        replace_existing=True,
    )
    logger.info("email poll job registered: every %ss", interval_seconds)


def register_email_poll_job(app) -> bool:
    """create_app 在 init_scheduler 之后调用：按库内配置注册邮件轮询 job。

    读 scheduler_settings 单行（无行用出厂默认）：enabled=false 或调度器未启动
    则不注册（后续 PUT 开启时由 apply_email_poll_settings 补注册）。
    返回是否实际注册。
    """
    if not is_scheduler_running():
        return False
    from app.dao.scheduler_dao import SchedulerSettingsDAO
    from app.services.email_poll_service import run_email_poll_cycle
    with app.app_context():
        row = SchedulerSettingsDAO.get_settings()
    if row is None:
        enabled, interval = True, app.config.get("EMAIL_POLL_DEFAULT_INTERVAL_SECONDS", 60)
    else:
        enabled, interval = bool(row.email_poll_enabled), int(row.email_poll_interval_seconds)
    if not enabled:
        logger.info("email poll job not registered: disabled in scheduler_settings")
        return False
    _add_email_poll_job(app, run_email_poll_cycle, interval)
    return True


def register_scan_tick_job(app) -> bool:
    """create_app 在 init_scheduler 之后调用：注册定时扫描 tick job（幂等）。

    固定每 SCAN_TICK_SECONDS 一拍，每拍调 AlarmScanService.run_due_schedules()
    遍历 scan_schedules 表，把到期计划逐个交给 start_scan（在飞的按冲突跳过；
    last_run_at 每次到期尝试都更新，防 tick 重试风暴）。tick 间隔不开放配置：
    它是检查粒度而非业务周期，业务周期在每条计划的 interval_minutes
    （前端经 /api/scan-schedules 配置，见 docs/alarm_scan_api.md）。
    """
    if not is_scheduler_running():
        return False
    from datetime import datetime, timezone

    def _job():
        # 惰性 import：注册期不依赖 service 模块的导入顺序
        from app.services.alarm_scan_service import AlarmScanService
        with app.app_context():
            AlarmScanService.run_due_schedules()

    _scheduler.add_job(
        _job,
        trigger="interval",
        seconds=SCAN_TICK_SECONDS,
        id=SCAN_TICK_JOB_ID,
        name="scan schedule tick",
        next_run_time=datetime.now(timezone.utc),
        replace_existing=True,
    )
    logger.info("scan schedule tick job registered: every %ss", SCAN_TICK_SECONDS)
    return True


def apply_email_poll_settings(enabled: bool, interval_seconds: int) -> None:
    """应用邮件轮询配置（scheduler_service 更新配置行提交后调用）。

    任何调度器状态下调用都安全：
    - 调度器未运行（test / 开关关闭）：只记日志，配置在下次启动注册时生效；
    - job 未注册且 enabled=true：按给定值补注册（覆盖「启动时关闭、运行期 PUT
      开启」场景，即时生效无需重启）；
    - enabled=false：暂停 job；
    - enabled=true：interval 改期为 interval_seconds 并确保恢复运行
      （reschedule_job 即时生效，无需重启进程）。
    """
    if not is_scheduler_running():
        logger.debug("scheduler not running; email poll settings (enabled=%s, interval=%ss) "
                     "take effect on next scheduler start", enabled, interval_seconds)
        return
    job = _scheduler.get_job(EMAIL_POLL_JOB_ID)
    if job is None:
        if enabled:
            from flask import current_app
            from app.services.email_poll_service import run_email_poll_cycle
            _add_email_poll_job(current_app._get_current_object(),
                                run_email_poll_cycle, interval_seconds)
        else:
            logger.debug("email poll job not registered and disabled; nothing to do")
        return
    if not enabled:
        job.pause()
        logger.info("email poll job paused via settings")
        return
    if job.next_run_time is None:      # 暂停态：先恢复再改期（resume 按旧 interval 算下次触发，随即被 reschedule 覆盖）
        job.resume()
    _scheduler.reschedule_job(EMAIL_POLL_JOB_ID, trigger="interval", seconds=interval_seconds)
    logger.info("email poll job rescheduled: every %ss", interval_seconds)
