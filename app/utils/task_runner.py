# app/utils/task_runner.py
"""进程内后台任务执行基建（gunicorn 单 worker 部署前提专用）。

为什么需要：云数据同步与扫描是分钟级任务（火山万级资源全量拉取 3-4 分钟起步，
华为/腾讯的规则关联 N+1 展开随规则数线性增长），gunicorn timeout=120s 不允许
在请求内同步完成。当前部署（script/intetool.service）为 1 worker × 8 threads，
任务状态持久化在业务实体自身的状态列上，进程内 daemon 线程即可满足；
将来容器化若改多 worker，本模块是唯一收口，整体替换为 Celery/RQ（见
backup/plan/alarm_scan_implementation.md 1.2 节，本地文件）。

约定：
- 任务实体表（如 resource_syncs / alarm_rule_syncs / scans）必须具备
  status / error / finished_at 三列，并在模型模块 import 时调用
  register_task_entity() 注册——create_app 末尾的 recover_stale_tasks
  据此把上次进程重启遗留的 pending/running 行标记为 failed（崩溃恢复）。
- 任务函数 fn 自行负责实体状态流转（running → success/partial/failed）
  与分段落库（每页一个小事务，进度对查询接口可见）；fn 内部应捕获预期
  异常并落状态，on_crash 只是线程级兜底（fn 裸抛时至少能把实体标 failed）。
- 协作式取消：daemon 线程无法安全强杀，实体表留 cancel_requested 列，
  fn 在分页循环里自查提前收尾（取消检查闭包由 service 层组装进 fn_kwargs）。
- 重复提交防护：进程内 (kind, dedup_key) 同时只允许一个存活线程
  （TaskAlreadyRunning）；service 层提交前应另查 DB 状态，双保险覆盖
  「线程已死但 DB 状态未更新」等边界。
"""
import logging
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from flask import current_app

logger = logging.getLogger("app.task_runner")

# 已注册的任务实体模型（model 模块 import 时注册；recover_stale_tasks 遍历）
_TASK_ENTITIES: list = []

# 进程内在飞任务登记表：f"{kind}::{dedup_key}" -> Thread
_INFLIGHT: dict = {}
_LOCK = threading.Lock()


class TaskAlreadyRunning(RuntimeError):
    """同 kind + dedup_key 的任务已在本进程运行（service 层转 ConflictError）。"""


def register_task_entity(model_cls) -> None:
    """注册任务实体模型（幂等）。要求模型具备 status / error / finished_at 列。"""
    if model_cls not in _TASK_ENTITIES:
        _TASK_ENTITIES.append(model_cls)


def submit_task(
    fn: Callable,
    *,
    kind: str,
    dedup_key: Optional[str] = None,
    fn_kwargs: Optional[dict] = None,
    on_crash: Optional[Callable[[], None]] = None,
) -> threading.Thread:
    """把 fn 提交到后台 daemon 线程执行（必须在 Flask app context 内调用）。

    Args:
        fn: 任务函数，以 fn(**fn_kwargs) 调用；在独立线程的 app context 内运行。
        kind: 任务类型标识（如 'resource_sync'），用于去重与线程命名。
        dedup_key: 去重键（如账号 en_name）；None 表示不去重。
        fn_kwargs: fn 的关键字参数。
        on_crash: fn 裸抛异常时的兜底回调（在新 app context 内调用），
                  典型实现是把任务实体标记 failed；回调自身异常只记日志。

    Raises:
        TaskAlreadyRunning: 同 (kind, dedup_key) 的线程仍存活。
        RuntimeError: 不在 app context 内调用。
    """
    app = current_app._get_current_object()
    key = f"{kind}::{dedup_key}" if dedup_key is not None else None
    kwargs = dict(fn_kwargs or {})

    with _LOCK:
        if key is not None:
            existing = _INFLIGHT.get(key)
            if existing is not None and existing.is_alive():
                raise TaskAlreadyRunning(f"background task '{key}' is already running")
        thread = threading.Thread(
            target=_run_in_thread,
            args=(app, fn, kwargs, key, on_crash),
            name=f"task-{kind}" + (f"-{dedup_key}" if dedup_key else ""),
            daemon=True,
        )
        if key is not None:
            _INFLIGHT[key] = thread
    thread.start()
    logger.info("background task submitted: %s", key or f"{kind} (no dedup)")
    return thread


def _run_in_thread(app, fn: Callable, fn_kwargs: dict, key: Optional[str],
                   on_crash: Optional[Callable[[], None]]) -> None:
    try:
        with app.app_context():
            fn(**fn_kwargs)
    except Exception:
        logger.exception("background task crashed: %s", key or fn)
        if on_crash is not None:
            try:
                with app.app_context():
                    on_crash()
            except Exception:
                logger.exception("on_crash hook failed for task: %s", key)
    finally:
        with _LOCK:
            # 只清理自己那一格：同 key 的新任务可能已在排队登记
            if key is not None and _INFLIGHT.get(key) is threading.current_thread():
                _INFLIGHT.pop(key, None)


def recover_stale_tasks(app) -> int:
    """崩溃恢复：把上次进程遗留的 pending/running 任务行标记为 failed。

    在 create_app() 末尾调用（模型已全部 import、表已建好）。单 worker 部署下
    调用时不存在其他进程仍在跑任务，直接整表 UPDATE 是安全的；多 worker 形态
    禁用本函数（届时任务框架整体替换，见模块 docstring）。

    Returns:
        标记的行数（跨所有已注册任务实体）。
    """
    from app import db  # 延迟导入：app/__init__ 定义 db 之前 utils 可能已被引用

    total = 0
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # 库内 naive UTC 契约
    with app.app_context():
        for model in _TASK_ENTITIES:
            try:
                result = db.session.execute(
                    db.update(model)
                    .where(model.status.in_(("pending", "running")))
                    .values(
                        status="failed",
                        error="interrupted by service restart",
                        finished_at=now,
                    )
                )
                total += result.rowcount or 0
            except Exception:
                db.session.rollback()
                logger.exception("failed to recover stale tasks for %s",
                                 getattr(model, "__tablename__", model))
        db.session.commit()
    if total:
        logger.info("marked %d interrupted background task(s) as failed on startup", total)
    return total
