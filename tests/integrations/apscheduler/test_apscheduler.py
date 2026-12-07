import asyncio
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
)
from apscheduler.executors.pool import ProcessPoolExecutor, ThreadPoolExecutor
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

import sentry_sdk
from sentry_sdk.integrations.apscheduler import APSchedulerIntegration

DONE = EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED

# Tests run jobs right away with `next_run_time`. A schedule whose next slot is
# far off keeps a real slot from falling due during the test and running the
# job again.
MONTHLY = {"minute": 0, "hour": 3, "day": 1, "timezone": "UTC"}


def ok_job():
    pass


def failing_job():
    raise ValueError("oops")


def crashing_job():
    # Kills the process pool worker, so the executor fails rather than the job
    os._exit(1)


def _run_once(trigger, func=ok_job, executor="threadpool", **job_kwargs):
    """Run a job once through a real scheduler."""
    finished = threading.Event()

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_executor(executor, alias="default")
    scheduler.add_listener(lambda event: finished.set(), DONE)
    job_kwargs.setdefault("id", "my-job")
    # The scheduler runs in UTC
    job_kwargs.setdefault(
        "next_run_time", datetime.now(timezone.utc).replace(tzinfo=None)
    )
    job_kwargs.setdefault("misfire_grace_time", None)
    scheduler.add_job(func, trigger, **job_kwargs)
    scheduler.start()
    try:
        assert finished.wait(timeout=10)
    finally:
        scheduler.shutdown(wait=True)


@pytest.mark.parametrize("executor", ["debug", "threadpool"])
@pytest.mark.parametrize(
    "func,status", [(ok_job, "ok"), (failing_job, "error")], ids=["ok", "error"]
)
def test_check_ins(sentry_init, capture_items, executor, func, status):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(
        CronTrigger(**MONTHLY),
        func=func,
        executor=executor,
    )
    check_ins = [item.payload for item in items]

    assert len(check_ins) == 2
    in_progress, closing = check_ins

    assert in_progress["monitor_slug"] == "my-job"
    assert in_progress["status"] == "in_progress"
    assert in_progress["monitor_config"] == {
        "schedule": {"type": "crontab", "value": "0 3 1 * *"},
        "timezone": "UTC",
    }

    assert closing["monitor_slug"] == "my-job"
    assert closing["status"] == status
    assert closing["check_in_id"] == in_progress["check_in_id"]
    assert closing["monitor_config"] == in_progress["monitor_config"]
    assert closing["duration"] >= 0


def test_executor_error(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    submitted = threading.Event()

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_executor(ProcessPoolExecutor(1), alias="default")
    scheduler.add_listener(lambda event: submitted.set(), EVENT_JOB_SUBMITTED)
    scheduler.add_job(
        crashing_job,
        CronTrigger(**MONTHLY),
        id="my-job",
        next_run_time=datetime.now(timezone.utc).replace(tzinfo=None),
        misfire_grace_time=None,
    )
    scheduler.start()
    try:
        assert submitted.wait(timeout=10)
    finally:
        # Waits for the pool to notice the dead worker and fail the run
        scheduler.shutdown(wait=True)

    check_ins = [item.payload for item in items]
    assert [c["status"] for c in check_ins] == ["in_progress", "error"]
    assert check_ins[0]["check_in_id"] == check_ins[1]["check_in_id"]


def test_async_check_ins(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    async def async_job():
        await asyncio.sleep(0)

    async def run():
        finished = asyncio.Event()
        scheduler = AsyncIOScheduler(timezone="UTC")
        scheduler.add_listener(lambda event: finished.set(), DONE)
        scheduler.add_job(
            async_job,
            IntervalTrigger(minutes=5, timezone="UTC"),
            id="my-job",
            next_run_time=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        scheduler.start()
        try:
            await asyncio.wait_for(finished.wait(), timeout=10)
        finally:
            scheduler.shutdown(wait=False)

    asyncio.run(run())

    check_ins = [item.payload for item in items]
    assert [c["status"] for c in check_ins] == ["in_progress", "ok"]
    assert check_ins[0]["check_in_id"] == check_ins[1]["check_in_id"]


@pytest.mark.parametrize(
    "trigger,schedule",
    [
        (
            CronTrigger(minute="*/5", timezone="UTC"),
            {"type": "crontab", "value": "*/5 * * * *"},
        ),
        (
            CronTrigger(minute=30, hour="9-17", day_of_week="mon-fri", timezone="UTC"),
            {"type": "crontab", "value": "30 9-17 * * 1-5"},
        ),
        (
            # APScheduler counts weekdays from Monday = 0.
            CronTrigger.from_crontab("0 0 * * 0,6", timezone="UTC"),
            {"type": "crontab", "value": "0 0 * * 1,7"},
        ),
        (
            CronTrigger(minute=0, hour=0, day_of_week="*/2", timezone="UTC"),
            {"type": "crontab", "value": "0 0 * * 1-7/2"},
        ),
        (
            CronTrigger(minute=0, hour=0, day="1,15", month="jan-jun", timezone="UTC"),
            {"type": "crontab", "value": "0 0 1,15 jan-jun *"},
        ),
        (
            IntervalTrigger(minutes=90, timezone="UTC"),
            {"type": "interval", "value": 90, "unit": "minute"},
        ),
        (
            IntervalTrigger(hours=2, timezone="UTC"),
            {"type": "interval", "value": 2, "unit": "hour"},
        ),
        (
            # Runs still land within Sentry's default check-in margin.
            IntervalTrigger(hours=2, jitter=60, timezone="UTC"),
            {"type": "interval", "value": 2, "unit": "hour"},
        ),
        (
            IntervalTrigger(days=1, timezone="UTC"),
            {"type": "interval", "value": 1, "unit": "day"},
        ),
    ],
)
def test_monitor_config(sentry_init, capture_items, trigger, schedule):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(trigger)
    check_ins = [item.payload for item in items]

    assert check_ins[0]["monitor_config"]["schedule"] == schedule


def test_monitor_config_timezone(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(CronTrigger(minute=0, hour=3, timezone="Europe/Vienna"))
    check_ins = [item.payload for item in items]

    assert check_ins[0]["monitor_config"]["timezone"] == "Europe/Vienna"


@pytest.mark.parametrize(
    "trigger",
    [
        CronTrigger(second="*/10", timezone="UTC"),
        CronTrigger(minute=0, hour=0, day="last", timezone="UTC"),
        CronTrigger(minute=0, hour=0, day="1st mon", timezone="UTC"),
        CronTrigger(minute=0, hour=0, year=2030, timezone="UTC"),
        # APScheduler requires both to match, cron either.
        CronTrigger(minute=0, hour=0, day=1, day_of_week="mon", timezone="UTC"),
        IntervalTrigger(seconds=30, timezone="UTC"),
        IntervalTrigger(seconds=90, timezone="UTC"),
        DateTrigger(),
        # Sentry schedules have no end.
        CronTrigger(minute="*/5", end_date="2999-01-01", timezone="UTC"),
        IntervalTrigger(minutes=5, end_date="2999-01-01", timezone="UTC"),
        # Runs would land after Sentry's default check-in margin.
        CronTrigger(minute="*/5", jitter=61, timezone="UTC"),
        IntervalTrigger(minutes=5, jitter=61, timezone="UTC"),
    ],
)
def test_unsupported_trigger(sentry_init, capture_items, trigger):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(trigger)

    assert items == []


def test_missed_run(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(
        IntervalTrigger(hours=1, timezone="UTC"),
        next_run_time=datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(minutes=1),
        misfire_grace_time=1,
    )

    assert items == []


def test_missed_while_waiting_for_worker(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    started = threading.Event()
    release = threading.Event()
    missed = threading.Event()

    def blocking_job():
        started.set()
        assert release.wait(timeout=10)

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_executor(ThreadPoolExecutor(1), alias="default")
    scheduler.add_listener(lambda event: missed.set(), EVENT_JOB_MISSED)
    scheduler.add_job(
        blocking_job,
        CronTrigger(**MONTHLY),
        id="blocker",
        next_run_time=datetime.now(timezone.utc).replace(tzinfo=None),
        misfire_grace_time=None,
    )
    scheduler.start()
    try:
        assert started.wait(timeout=10)
        # Waits behind the blocker in the only worker until it's past its grace
        # time, after `in_progress` was sent
        scheduler.add_job(
            ok_job,
            CronTrigger(**MONTHLY),
            id="my-job",
            next_run_time=datetime.now(timezone.utc).replace(tzinfo=None),
            misfire_grace_time=1,
        )
        time.sleep(1.5)
        release.set()
        assert missed.wait(timeout=10)
    finally:
        release.set()
        scheduler.shutdown(wait=True)

    check_ins = [
        item.payload for item in items if item.payload["monitor_slug"] == "my-job"
    ]
    assert [c["status"] for c in check_ins] == ["in_progress", "error"]
    assert check_ins[0]["check_in_id"] == check_ins[1]["check_in_id"]


@pytest.mark.parametrize(
    "misfire_grace_time",
    # With a grace time, the earlier run times are missed and only the last
    # one runs
    [None, 60],
)
def test_backlog(sentry_init, capture_items, misfire_grace_time):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    # Three run times are due, and without coalescing they're submitted together.
    _run_once(
        IntervalTrigger(minutes=1, timezone="UTC"),
        next_run_time=datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(minutes=2, seconds=30),
        coalesce=False,
        misfire_grace_time=misfire_grace_time,
    )
    check_ins = [item.payload for item in items]

    assert [c["status"] for c in check_ins] == ["in_progress", "ok"]
    assert check_ins[0]["check_in_id"] == check_ins[1]["check_in_id"]


def test_max_instances(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    started = threading.Event()
    release = threading.Event()
    skipped = threading.Event()
    finished = threading.Event()

    def blocking_job():
        started.set()
        assert release.wait(timeout=10)

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_executor(ThreadPoolExecutor(), alias="default")
    scheduler.add_listener(lambda event: skipped.set(), EVENT_JOB_MAX_INSTANCES)
    scheduler.add_listener(lambda event: finished.set(), EVENT_JOB_EXECUTED)
    scheduler.add_job(
        blocking_job,
        CronTrigger(**MONTHLY),
        id="my-job",
        next_run_time=datetime.now(timezone.utc).replace(tzinfo=None),
        misfire_grace_time=None,
        max_instances=1,
    )
    scheduler.start()
    try:
        assert started.wait(timeout=10)
        # Due again while the first run is still going.
        scheduler.modify_job(
            "my-job", next_run_time=datetime.now(timezone.utc).replace(tzinfo=None)
        )
        assert skipped.wait(timeout=10)
        release.set()
        assert finished.wait(timeout=10)
    finally:
        release.set()
        scheduler.shutdown(wait=True)

    # Only the first run checks in. The skipped one is reported as missed.
    check_ins = [item.payload for item in items]
    assert [c["status"] for c in check_ins] == ["in_progress", "ok"]
    assert check_ins[0]["check_in_id"] == check_ins[1]["check_in_id"]


def test_exclude_cron_jobs(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration(exclude_cron_jobs=["my-.*"])])
    items = capture_items("check_in")

    _run_once(CronTrigger(**MONTHLY))

    assert items == []


def test_monitor_decorated_job(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    @sentry_sdk.monitor(monitor_slug="decorated")
    def decorated_job():
        pass

    _run_once(CronTrigger(**MONTHLY), func=decorated_job)
    check_ins = [item.payload for item in items]

    assert {c["monitor_slug"] for c in check_ins} == {"decorated"}


def test_generated_job_id_uses_job_name(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration()])
    items = capture_items("check_in")

    _run_once(CronTrigger(**MONTHLY), id=None)
    check_ins = [item.payload for item in items]

    assert [c["monitor_slug"] for c in check_ins] == ["ok_job", "ok_job"]


def test_generated_job_id_excluded_by_name(sentry_init, capture_items):
    sentry_init(integrations=[APSchedulerIntegration(exclude_cron_jobs=["ok_.*"])])
    items = capture_items("check_in")

    _run_once(CronTrigger(**MONTHLY), id=None)

    assert items == []


def test_without_integration(sentry_init, capture_items):
    sentry_init()
    items = capture_items("check_in")

    _run_once(CronTrigger(**MONTHLY))

    assert items == []
