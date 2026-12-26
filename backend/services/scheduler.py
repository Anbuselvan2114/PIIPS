"""Scheduler menu: timed background processing runs (Super Admin/Admin).

A schedule processes the files waiting in Input for its templates (every
user's uploads - each file is still taken by one run only), at set times of
day ("daily") or every N minutes ("interval", optionally only inside a
From-To window), on chosen weekdays. Its run is shown only to Super Admin and
Admin (see processor.JobManager.active_jobs); the batch it saves is shown to
everyone like any other batch.

A time missed while the service was stopped is run once when it is back,
then the timetable continues (user decision, 2026-12-17).
"""

import os
import threading
import time
import traceback
from datetime import datetime, timedelta

CHECK_SECONDS = 30          # how often the timetable is looked at
MIN_INTERVAL_MINUTES = 15   # shortest "every N minutes" allowed

_lock = threading.Lock()
_started = False


def _hm(text):
    """("13:05") -> (13, 5); None when not a valid HH:MM.
    Sample: _hm("13:05") -> (13, 5)"""
    try:
        h, m = str(text).strip().split(":")
        h, m = int(h), int(m)
        return (h, m) if 0 <= h < 24 and 0 <= m < 60 else None
    except (ValueError, AttributeError):
        return None


def validate(schedule):
    """A user-entered schedule's problem in plain words, or "" when fine.
    Sample: validate({"name": "x", "kind": "daily", "times": ["25:00"]}) -> 'Time "25:00" is not a valid HH:MM time.'"""
    if not str(schedule.get("name") or "").strip():
        return "Give the schedule a name."
    kind = schedule.get("kind")
    if kind == "daily":
        times = schedule.get("times") or []
        if not times:
            return "Add at least one time of day."
        for t in times:
            if not _hm(t):
                return f'Time "{t}" is not a valid HH:MM time.'
    elif kind == "interval":
        try:
            every = int(schedule.get("interval_minutes") or 0)
        except (TypeError, ValueError):
            every = 0
        if every < MIN_INTERVAL_MINUTES:
            return f"The shortest repeat is every {MIN_INTERVAL_MINUTES} minutes."
        a, b = schedule.get("window_from"), schedule.get("window_to")
        if bool(a) != bool(b):
            return "Give both a From and a To time, or neither."
        if a and (not _hm(a) or not _hm(b) or _hm(a) >= _hm(b)):
            return "The From time must be a valid HH:MM before the To time."
    else:
        return "Choose daily times or a repeat interval."
    for d in schedule.get("weekdays") or []:
        if d not in range(7):
            return "Weekdays must be 0 (Monday) to 6 (Sunday)."
    return ""


def _times_on(day, schedule):
    """Every run time of `schedule` on date `day`, in order.
    Sample: _times_on(date(2026,12,17), {"kind": "daily", "times": ["13:00"]}) -> [datetime(2026,12,17,13,0)]"""
    weekdays = schedule.get("weekdays") or []
    if weekdays and day.weekday() not in weekdays:
        return []
    base = datetime(day.year, day.month, day.day)
    if schedule.get("kind") == "daily":
        out = [base + timedelta(hours=h, minutes=m) for h, m in filter(None, map(_hm, schedule.get("times") or []))]
        return sorted(out)
    every = max(MIN_INTERVAL_MINUTES, int(schedule.get("interval_minutes") or 60))
    start, end = _hm(schedule.get("window_from")), _hm(schedule.get("window_to"))
    first = base + (timedelta(hours=start[0], minutes=start[1]) if start else timedelta())
    last = base + (timedelta(hours=end[0], minutes=end[1]) if end else timedelta(days=1) - timedelta(seconds=1))
    out, t = [], first
    while t <= last:
        out.append(t)
        t += timedelta(minutes=every)
    return out


def next_run(schedule, after):
    """The first run time of `schedule` strictly after `after` (None if it
    has none in the next 8 days).
    Sample: next_run({"kind": "daily", "times": ["13:00"]}, datetime(2026,12,17,13,0)) -> datetime(2026,12,18,13,0)"""
    for offset in range(0, 9):
        day = (after + timedelta(days=offset)).date()
        for t in _times_on(day, schedule):
            if t > after:
                return t
    return None


def _anchor(schedule):
    """The moment the timetable counts from: its last run, or when it was
    created / last edited or switched on, whichever is latest."""
    marks = [m for m in (schedule.get("last_run_at"), schedule.get("modified_at"),
                         schedule.get("created_at")) if m]
    return max(marks) if marks else datetime.now()


def due_time(schedule):
    """The run time this schedule is waiting for (may be in the past = due now)."""
    return next_run(schedule, _anchor(schedule))


def _waiting_files(input_dir, template_keys, job_manager):
    """Files in Input of these templates (all when empty) that no run has taken."""
    from backend.db import database
    taken = job_manager.claimed_paths() | job_manager.finished_paths()
    count = 0
    for root, _dirs, files in os.walk(input_dir):
        for f in files:
            if not f.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")):
                continue
            path = os.path.join(root, f)
            rel = os.path.relpath(path, input_dir)
            if template_keys and database.template_key_from_rel(rel) not in template_keys:
                continue
            if os.path.normcase(os.path.abspath(path)) not in taken:
                count += 1
    return count


def run_schedule(schedule, job_manager, folders, now=None):
    """Start one run of `schedule` now (or record why not). Returns the
    result line. Sample: run_schedule(s, job_manager, folders) -> "Started: 12 files" """
    from backend.db import database
    from backend.db import template_store
    now = now or datetime.now()
    active = {k for k, v in template_store.load()["Static_Values"].items() if v.get("IsActive", True)}
    keys = [k for k in schedule.get("template_keys") or [] if k in active]
    if schedule.get("template_keys") and not keys:
        result = "Skipped: its templates are switched off."
        database.mark_schedule_run(schedule["id"], None, result, now)
        return result
    waiting = _waiting_files(folders["input"], keys, job_manager)
    if not waiting:
        result = "No files waiting."
        database.mark_schedule_run(schedule["id"], None, result, now)
        return result
    job, error = job_manager.start(
        folders["input"], folders["output"], folders["new_format"], mode="process",
        started_by=schedule.get("created_by"), template_keys=keys or None, schedule_id=schedule["id"])
    if error:
        result = f"Not started: {error}"
        database.mark_schedule_run(schedule["id"], None, result, now)
        return result
    result = f"Running: {waiting} file{'s' if waiting != 1 else ''}."
    database.mark_schedule_run(schedule["id"], job.job_id, result, now)
    return result


def _finish_results(schedules, job_manager):
    """A schedule whose last run has ended gets its final result line."""
    from backend.db import database
    for s in schedules:
        if not s.get("last_job_id") or not str(s.get("last_result") or "").startswith("Running"):
            continue
        job = job_manager.get(s["last_job_id"])
        if job is None:
            database.mark_schedule_run(s["id"], result="Stopped: the service restarted during the run.")
        elif job.status not in ("pending", "running"):
            files = len(job.results)
            batches = sorted(job.finished_batches) if getattr(job, "finished_batches", None) else []
            text = (f"Done: {files} file{'s' if files != 1 else ''}"
                    + (f", batch {', '.join(batches)}" if batches else "") + "."
                    if job.status == "completed" else f"Failed: {job.error or job.status}")
            database.mark_schedule_run(s["id"], result=text)


def tick(job_manager, folders_fn, now=None):
    """One look at the timetable: start every schedule that is due."""
    from backend.db import database
    now = now or datetime.now()
    with _lock:
        schedules = database.list_schedules()
        _finish_results(schedules, job_manager)
        folders = None
        for s in schedules:
            if not s["active"]:
                continue
            due = due_time(s)
            if due is None or due > now:
                continue
            folders = folders or folders_fn()
            if not folders:
                database.mark_schedule_run(s["id"], None, "Not started: folders are not configured.", now)
                continue
            run_schedule(s, job_manager, folders, now)


def start(job_manager, folders_fn):
    """Start the background timetable loop once (app startup)."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        time.sleep(20)          # let the service finish starting first
        while True:
            try:
                from backend.db import config_store
                if (config_store.load_config().get("db_connection") or "").strip():
                    tick(job_manager, folders_fn)
            except Exception:  # noqa: BLE001 - one bad look never stops the timetable
                traceback.print_exc()
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=loop, daemon=True, name="piips-scheduler").start()
