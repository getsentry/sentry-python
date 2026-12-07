import re
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.crons import MonitorStatus, capture_checkin
from sentry_sdk.crons.utils import _get_interval_schedule, _get_timezone_name
from sentry_sdk.integrations import DidNotEnable, Integration, _check_minimum_version
from sentry_sdk.utils import (
    capture_internal_exceptions,
    logger,
    match_regex_list,
    now,
    package_version,
)

if TYPE_CHECKING:
    from typing import Any, Dict, List, Optional, Tuple

    from apscheduler.job import Job
    from apscheduler.triggers.base import BaseTrigger
    from apscheduler.triggers.cron.fields import BaseField

    from sentry_sdk._types import MonitorConfig

try:
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
    from apscheduler.executors.base import BaseExecutor
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.cron.expressions import AllExpression, RangeExpression
    from apscheduler.triggers.interval import IntervalTrigger
except ImportError:
    raise DidNotEnable("APScheduler is not installed, or is not version 3.x")


_GENERATED_JOB_ID = re.compile(r"[0-9a-f]{32}")


class APSchedulerIntegration(Integration):
    identifier = "apscheduler"

    def __init__(self, exclude_cron_jobs: "Optional[List[str]]" = None) -> None:
        self.exclude_cron_jobs = exclude_cron_jobs

    @staticmethod
    def setup_once() -> None:
        version = package_version("apscheduler")
        _check_minimum_version(APSchedulerIntegration, version)

        _patch_executor()


def _get_crontab_field(field: "BaseField") -> "Optional[str]":
    for expr in field.expressions:
        # Subclasses of AllExpression that aren't ranges are things like
        # "last" or "1st mon", which crontabs can't express
        if not (type(expr) is AllExpression or isinstance(expr, RangeExpression)):
            return None
    return str(field)


def _get_crontab_day_of_week(field: "BaseField") -> "Optional[str]":
    # APScheduler counts weekdays from Monday = 0, cron from Sunday = 0
    values = []
    for expr in field.expressions:
        if type(expr) is AllExpression:
            if expr.step is None:
                return "*"
            first, last, step = 0, 6, expr.step
        elif isinstance(expr, RangeExpression):
            first = expr.first
            last = 6 if expr.last is None else expr.last
            step = expr.step
        else:
            return None

        value = str(first + 1)
        if last != first:
            value += f"-{last + 1}"
        if step:
            value += f"/{step}"
        values.append(value)

    return ",".join(values)


def _get_crontab(trigger: "CronTrigger") -> "Optional[str]":
    fields = {field.name: field for field in trigger.fields}

    if str(fields["second"]) != "0":
        return None
    if str(fields["year"]) != "*" or str(fields["week"]) != "*":
        return None

    minute = _get_crontab_field(fields["minute"])
    if minute is None:
        return None

    hour = _get_crontab_field(fields["hour"])
    if hour is None:
        return None

    day = _get_crontab_field(fields["day"])
    if day is None:
        return None

    month = _get_crontab_field(fields["month"])
    if month is None:
        return None

    day_of_week = _get_crontab_day_of_week(fields["day_of_week"])
    if day_of_week is None:
        return None

    if day != "*" and day_of_week != "*":
        return None

    return f"{minute} {hour} {day} {month} {day_of_week}"


def _get_monitor_config(trigger: "BaseTrigger") -> "Optional[MonitorConfig]":
    if getattr(trigger, "end_date", None) is not None:
        return None

    # We can't really deal with jitter bigger than the 1 minute grace period
    # we have server-side
    jitter = getattr(trigger, "jitter", None)
    if jitter is not None and jitter > 60:
        return None

    if isinstance(trigger, CronTrigger):
        crontab = _get_crontab(trigger)
        timezone_name = _get_timezone_name(trigger.timezone)
        if crontab is None or timezone_name is None:
            return None
        return {
            "schedule": {"type": "crontab", "value": crontab},
            "timezone": timezone_name,
        }

    if isinstance(trigger, IntervalTrigger):
        schedule = _get_interval_schedule(trigger.interval.total_seconds())
        if schedule is None:
            return None
        return {"schedule": schedule}

    return None


def _open_check_ins(
    integration: "APSchedulerIntegration",
    executor: "BaseExecutor",
    job: "Job",
    run_times: "List[datetime]",
) -> None:
    if getattr(job.func, "_sentry_monitored", False):
        return

    # The generated id changes on every restart
    has_generated_id = _GENERATED_JOB_ID.fullmatch(job.id) is not None
    monitor_slug = job.name if has_generated_id else job.id
    if match_regex_list(monitor_slug, integration.exclude_cron_jobs):
        return

    run_time = run_times[-1]

    grace_time = job.misfire_grace_time
    if grace_time is not None and datetime.now(timezone.utc) - run_time > timedelta(
        seconds=grace_time
    ):
        return

    if getattr(executor, "_instances", {}).get(job.id, 0) >= job.max_instances:
        return

    monitor_config = _get_monitor_config(job.trigger)
    if monitor_config is None:
        logger.debug(
            "Not monitoring APScheduler job %r: Sentry Crons can't express its "
            "trigger %r.",
            job.id,
            job.trigger,
        )
        return

    if has_generated_id:
        logger.debug(
            "APScheduler job %r has no explicit `id`, so its name is used as its "
            "monitor slug, and jobs with the same name share a monitor. Pass `id` "
            "to `add_job` to give it its own monitor.",
            job.name,
        )

    if not hasattr(executor, "_sentry_check_ins"):
        executor._sentry_check_ins = {}

    check_in_id = capture_checkin(
        monitor_slug=monitor_slug,
        monitor_config=monitor_config,
        status=MonitorStatus.IN_PROGRESS,
    )
    if check_in_id is not None:
        executor._sentry_check_ins[(job.id, run_time)] = (
            monitor_slug,
            check_in_id,
            monitor_config,
            now(),
        )


def _close_check_in(
    executor: "BaseExecutor", job_id: str, run_time: "datetime", status: str
) -> None:
    check_ins: "Dict[Tuple[str, datetime], Tuple[str, str, MonitorConfig, float]]" = (
        getattr(executor, "_sentry_check_ins", {})
    )
    pending = check_ins.pop((job_id, run_time), None)
    if pending is None:
        return

    monitor_slug, check_in_id, monitor_config, start = pending
    capture_checkin(
        monitor_slug=monitor_slug,
        monitor_config=monitor_config,
        check_in_id=check_in_id,
        status=status,
        duration=now() - start,
    )


def _patch_executor() -> None:
    old_submit_job = BaseExecutor.submit_job
    old_run_job_success = BaseExecutor._run_job_success
    old_run_job_error = BaseExecutor._run_job_error

    @wraps(old_submit_job)
    def sentry_submit_job(
        self: "BaseExecutor",
        job: "Job",
        run_times: "List[datetime]",
        *args: "Any",
        **kwargs: "Any",
    ) -> None:
        integration = sentry_sdk.get_client().get_integration(APSchedulerIntegration)
        if integration is None:
            return old_submit_job(self, job, run_times, *args, **kwargs)

        with capture_internal_exceptions():
            _open_check_ins(integration, self, job, run_times)

        try:
            return old_submit_job(self, job, run_times, *args, **kwargs)
        except BaseException:
            with capture_internal_exceptions():
                _close_check_in(self, job.id, run_times[-1], MonitorStatus.ERROR)
            raise

    @wraps(old_run_job_success)
    def sentry_run_job_success(
        self: "BaseExecutor",
        job_id: str,
        events: "List[Any]",
        *args: "Any",
        **kwargs: "Any",
    ) -> None:
        with capture_internal_exceptions():
            if events:
                failed = events[-1].code != EVENT_JOB_EXECUTED or any(
                    event.code == EVENT_JOB_ERROR for event in events
                )
                _close_check_in(
                    self,
                    job_id,
                    events[-1].scheduled_run_time,
                    MonitorStatus.ERROR if failed else MonitorStatus.OK,
                )

        return old_run_job_success(self, job_id, events, *args, **kwargs)

    @wraps(old_run_job_error)
    def sentry_run_job_error(
        self: "BaseExecutor", job_id: str, *args: "Any", **kwargs: "Any"
    ) -> None:
        # Called when the executor itself fails to run the job, e.g. when a
        # process pool worker dies
        with capture_internal_exceptions():
            check_ins = getattr(self, "_sentry_check_ins", {})
            # We don't get the run time here, so close the oldest open run
            run_time = next(
                (key[1] for key in list(check_ins) if key[0] == job_id), None
            )
            if run_time is not None:
                _close_check_in(self, job_id, run_time, MonitorStatus.ERROR)

        return old_run_job_error(self, job_id, *args, **kwargs)

    BaseExecutor.submit_job = sentry_submit_job
    BaseExecutor._run_job_success = sentry_run_job_success
    BaseExecutor._run_job_error = sentry_run_job_error
