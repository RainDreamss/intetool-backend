"""task_runner 后台任务基建冒烟测试。

覆盖：后台线程执行 + app context 注入、(kind, dedup_key) 重复提交去重与
线程结束后的登记释放、fn 裸抛时 on_crash 兜底、recover_stale_tasks 崩溃
恢复（pending/running → failed）。不触真实云 API、不碰生产库。
"""
import threading
import time

import pytest
from sqlalchemy import Column, DateTime, Integer, String, Text

from app import db
from app.utils.task_runner import (
    TaskAlreadyRunning,
    recover_stale_tasks,
    register_task_entity,
    submit_task,
)


class _StubTask(db.Model):
    """测试专用任务实体：满足注册约定（status / error / finished_at 三列）。

    注册进 task_runner 后，本 pytest 进程内后续所有 create_app 的崩溃恢复
    钩子都会遍历到它（表由 create_all 建出、无行，恢复为空操作，无副作用）。
    """
    __tablename__ = 'pytest_stub_tasks'
    __bind_key__ = 'InteTool'

    id = Column(Integer, primary_key=True, autoincrement=True)
    status = Column(String(20), nullable=False, default='pending')
    error = Column(Text)
    finished_at = Column(DateTime)


def test_submit_task_runs_fn_in_app_context(app):
    done = threading.Event()
    seen = {}

    def fn(value=None):
        from flask import current_app
        seen['app_ok'] = current_app._get_current_object() is app
        seen['value'] = value
        done.set()

    with app.app_context():
        submit_task(fn, kind='pytest_ctx', fn_kwargs={'value': 42})

    assert done.wait(timeout=5), "task thread did not run in time"
    assert seen == {'app_ok': True, 'value': 42}


def test_submit_task_dedup_and_release(app):
    started = threading.Event()
    release = threading.Event()

    def blocking_fn():
        started.set()
        release.wait(timeout=10)

    def noop_fn():
        return None

    with app.app_context():
        submit_task(blocking_fn, kind='pytest_dedup', dedup_key='acct-a')
        assert started.wait(timeout=5)

        # 同 kind + dedup_key 在飞 → 拒绝
        with pytest.raises(TaskAlreadyRunning):
            submit_task(blocking_fn, kind='pytest_dedup', dedup_key='acct-a')

        # 同 kind 不同 dedup_key → 不冲突
        submit_task(noop_fn, kind='pytest_dedup', dedup_key='acct-b')

        # dedup_key 为 None → 不去重
        submit_task(noop_fn, kind='pytest_dedup')
        submit_task(noop_fn, kind='pytest_dedup')

    # 阻塞线程结束后，同 key 可再次提交（登记在 finally 中释放）
    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with app.app_context():
            try:
                submit_task(noop_fn, kind='pytest_dedup', dedup_key='acct-a')
                return  # 成功即通过
            except TaskAlreadyRunning:
                time.sleep(0.05)
    pytest.fail("dedup key not released after task thread finished")


def test_submit_task_crash_hook(app):
    crashed = threading.Event()

    def bad_fn():
        raise ValueError("boom")

    def on_crash():
        crashed.set()

    with app.app_context():
        submit_task(bad_fn, kind='pytest_crash', on_crash=on_crash)

    assert crashed.wait(timeout=5), "on_crash hook was not invoked"


def test_recover_stale_tasks_marks_interrupted_rows(app):
    register_task_entity(_StubTask)
    with app.app_context():
        db.session.add_all([
            _StubTask(status='running'),
            _StubTask(status='pending'),
            _StubTask(status='success'),
            _StubTask(status='failed', error='earlier failure'),
        ])
        db.session.commit()

        marked = recover_stale_tasks(app)
        assert marked == 2

        rows = db.session.execute(db.select(_StubTask)).scalars().all()
        by_status = sorted(r.status for r in rows)
        assert by_status == ['failed', 'failed', 'failed', 'success']

        interrupted = [r for r in rows if r.error == 'interrupted by service restart']
        assert len(interrupted) == 2
        assert all(r.finished_at is not None for r in interrupted)
        # 既有 failed 行不被改写
        earlier = [r for r in rows if r.error == 'earlier failure']
        assert len(earlier) == 1 and earlier[0].finished_at is None
