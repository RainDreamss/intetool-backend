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
- 门禁：SCHEDULER_ENABLED=false 或 APP_PROFILE=test 不启动（pytest 隔离红线：
  测试进程不得拉调度线程连真实 IMAP/云 API）。

停机恢复语义（2026-12-09 拍板：恢复立即重跑）：job_defaults 设 coalesce=True +
misfire_grace_time=None，停机期错过的触发点不逐个回放、合并为恢复时立即补跑一次；
job 注册一律带 next_run_time=now（进程起来即跑一轮）。邮件不丢：未读标记在邮件
服务器上，停机期堆积恢复后首轮全部拉走。

APScheduler 锁 3.x（BackgroundScheduler API，见 requirements.txt）；4.x 为不兼容重写。
"""
import logging
import threading

logger = logging.getLogger("app.scheduler")

# 邮件轮询 job 句柄（email_poll_service 落地后注册）
EMAIL_POLL_JOB_ID = "email_poll"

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
    if app.config.get("APP_PROFILE") == "test":
        logger.info("scheduler not started: APP_PROFILE=test")
        return False
    with _lock:
        if _scheduler is not None and _scheduler.running:
            logger.warning("scheduler already running; skip re-init")
            return False
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(
            timezone="utc",  # 与库内 naive-UTC 时间契约一致，不受本机时区/DST 影响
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


def apply_email_poll_settings(enabled: bool, interval_seconds: int) -> None:
    """应用邮件轮询配置（scheduler_service 更新配置行提交后调用）。

    任何调度器状态下调用都安全：
    - 调度器未运行（test / 开关关闭）或 job 尚未注册：只记日志，配置在下次
      注册/启动时生效（注册方读取库内配置行）；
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
        logger.debug("email poll job not registered yet; settings (enabled=%s, interval=%ss) "
                     "will be honored at registration", enabled, interval_seconds)
        return
    if not enabled:
        job.pause()
        logger.info("email poll job paused via settings")
        return
    if job.next_run_time is None:      # 暂停态：先恢复再改期（resume 按旧 interval 算下次触发，随即被 reschedule 覆盖）
        job.resume()
    _scheduler.reschedule_job(EMAIL_POLL_JOB_ID, trigger="interval", seconds=interval_seconds)
    logger.info("email poll job rescheduled: every %ss", interval_seconds)
