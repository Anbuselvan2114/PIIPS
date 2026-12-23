"""
Performance Settings menu (Super Admin): readers, OCR threads per reader and
the RAM budget PIIPS may use.

- plan(...)        what a combination really gives on THIS server (memory
                   caps the readers) and what it risks (CPU overload, memory)
- start_test(...)  a real, timed read of the same small set of already
                   processed PDFs with that combination, in its own readers
                   (the shared readers and the database are not touched)
- save(...)        writes config.json; processor.py reads it at every run
                   start, so it applies from the next run without a restart

Sample: perf_tuning.plan(3, 4, 8)
"""

import os
import threading
import time
import traceback
from datetime import datetime

from backend.db import config_store

SAMPLE_SCANNED = 4          # scanned bills in the test set (the slow kind)
SAMPLE_ORIGINAL = 6         # born-digital bills in the test set
_MAX_RESULTS = 30

_lock = threading.Lock()
_sample = []                # [(path, kind)] - the same files for every test
_test = None                # the test going now / last finished
_results = []               # finished tests, newest first


def _limits():
    from backend.services.processor import JobManager
    return {"max_readers": JobManager.MAX_READERS, "max_threads": JobManager.MAX_OCR_THREADS,
            "reader_gb": JobManager.READER_MEMORY_GB, "free_floor_gb": JobManager.FREE_MEMORY_FLOOR_GB}


def _ram():
    try:
        import psutil
        vm = psutil.virtual_memory()
        return vm.total / 1024 ** 3, vm.available / 1024 ** 3
    except Exception:  # noqa: BLE001
        return None, None


def _num(value, kind=int):
    try:
        return kind(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def saved_settings():
    """What config.json holds now (None = automatic)."""
    cfg = config_store.load_config()
    return {"readers": _num(cfg.get("parallel_workers")),
            "threads": _num(cfg.get("ocr_threads")),
            "memory_gb": _num(cfg.get("piips_memory_gb"), float)}


def plan(readers, threads, memory_gb):
    """What a combination gives on this server, and its warnings.
    Sample: plan(3, 4, 8) -> {"readers": 3, "threads": 4, "peak_ram_gb": 6, ...}"""
    from backend.services.processor import JobManager
    lim = _limits()
    cores = os.cpu_count() or 2
    total, free = _ram()
    # Memory PIIPS's own readers hold now is theirs to reuse, not "used".
    running = JobManager.pool_info()
    if free is not None and running:
        free += running.get("ram_gb") or 0
    auto_memory = memory_gb in (None, "")
    budget = 0.3 * total if (auto_memory and total) else (float(memory_gb) if not auto_memory else 4.0)
    budget = max(budget, lim["reader_gb"])
    asked = readers if readers else min(8, cores)
    by_memory = max(1, int(budget // lim["reader_gb"]))
    eff_readers = max(1, min(asked, by_memory, lim["max_readers"]))
    eff_threads = threads if threads else cores // eff_readers
    eff_threads = max(1, min(eff_threads, lim["max_threads"]))
    peak = eff_readers * lim["reader_gb"]
    used_threads = eff_readers * eff_threads

    notes, warnings = [], []
    if eff_readers < asked:
        why = "the RAM budget" if by_memory < min(asked, lim["max_readers"]) else f"the ceiling of {lim['max_readers']}"
        notes.append(f"{asked} readers asked, {eff_readers} will run: limited by {why}.")
    if used_threads > cores:
        warnings.append(f"{eff_readers} readers x {eff_threads} threads = {used_threads} threads on "
                        f"this machine's {cores} CPU cores: the readers wait for each other, so it is "
                        f"not faster, and other programs on this machine slow down.")
    elif used_threads < cores // 2:
        notes.append(f"Only {used_threads} of this machine's {cores} CPU cores used: scans could be read faster.")
    if total and budget > 0.5 * total:
        warnings.append(f"RAM budget {budget:.1f} GB is over half of this machine's {total:.1f} GB RAM: "
                        f"other programs on this machine may run short of memory.")
    if free is not None and peak > max(0.0, free - 1):
        who = "A reader" if eff_readers == 1 else f"{eff_readers} readers"
        warnings.append(f"{who} can use up to {peak} GB; this machine has {free:.1f} GB free, which would "
                        f"leave only {max(0.0, free - peak):.1f} GB for other programs (1 GB needed): "
                        f"large scans may fail.")
    return {"readers": eff_readers, "threads": eff_threads, "asked_readers": asked,
            "memory_budget_gb": round(budget, 1), "memory_auto": auto_memory,
            "peak_ram_gb": peak, "threads_total": used_threads, "cores": cores,
            "notes": notes, "warnings": warnings}


def server_info(job_manager):
    """Server facts + saved settings + what is running now."""
    from backend.services.processor import JobManager
    total, free = _ram()
    s = saved_settings()
    return {"cores": os.cpu_count() or 2,
            "ram_total_gb": round(total, 1) if total else None,
            "ram_free_gb": round(free, 1) if free else None,
            "limits": _limits(), "saved": s,
            "saved_plan": plan(s["readers"], s["threads"], s["memory_gb"]),
            "running_now": JobManager.pool_info(),
            "run_going": bool(job_manager.active_jobs("process", see_all=True)),
            "sample": [{"name": os.path.basename(p), "kind": k} for p, k in _sample]}


def save(readers, threads, memory_gb):
    """Write the settings to config.json (None = automatic). Applies from
    the next run; readers already running are rebuilt when they are free."""
    lim = _limits()
    for name, value, top in (("Readers", readers, lim["max_readers"]), ("Threads", threads, lim["max_threads"])):
        if value is not None and not 1 <= int(value) <= top:
            raise ValueError(f"{name} must be between 1 and {top}.")
    total, _free = _ram()
    if memory_gb is not None:
        if memory_gb < lim["reader_gb"]:
            raise ValueError(f"RAM budget must be at least {lim['reader_gb']} GB (one reader).")
        if total and memory_gb > total * 0.9:
            raise ValueError(f"RAM budget can't be more than 90% of this server's {total:.1f} GB.")
    config_store.save_config({"parallel_workers": "" if readers is None else int(readers),
                              "ocr_threads": "" if threads is None else int(threads),
                              "piips_memory_gb": "" if memory_gb is None else float(memory_gb)})


# ---- speed test -------------------------------------------------------------

def _pick_sample(fresh=False):
    """The same few already-processed PDFs for every test, so the times
    compare: scanned + born-digital, taken from the status folders (never
    Input, so no user's waiting file is touched - files are only read)."""
    global _sample
    if _sample and not fresh and all(os.path.exists(p) for p, _k in _sample):
        return _sample
    from backend.reading.ocr_engine import OCREngine
    folders = config_store.folders(create=False) or {}
    base = folders.get("base")
    skip = {os.path.normcase(os.path.abspath(folders.get(k) or "")) for k in ("input", "new_format")}
    found = []
    if base and os.path.isdir(base):
        for root, dirs, files in os.walk(base):
            if os.path.normcase(os.path.abspath(root)) in skip:
                dirs[:] = []
                continue
            dirs.sort()
            found += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(".pdf")]
    if fresh and found:
        import random
        random.shuffle(found)
    engine = OCREngine()
    scanned, original = [], []
    for path in found:
        if len(scanned) >= SAMPLE_SCANNED and len(original) >= SAMPLE_ORIGINAL:
            break
        try:
            kind = engine.classify_file(path)
        except Exception:  # noqa: BLE001
            continue
        if kind == OCREngine.KIND_ORIGINAL:
            if len(original) < SAMPLE_ORIGINAL:
                original.append((path, "original"))
        elif len(scanned) < SAMPLE_SCANNED:
            scanned.append((path, "scanned"))
    _sample = scanned + original
    return _sample


def test_status():
    with _lock:
        return {"test": dict(_test) if _test else None, "results": list(_results)}


def start_test(job_manager, readers, threads, memory_gb, user_name, fresh_sample=False):
    """Start a timed speed test of one combination in the background.
    Returns None, or why it can't start."""
    global _test
    with _lock:
        if _test and _test["state"] in ("preparing", "loading", "reading"):
            return "A speed test is already going."
        if job_manager.active_jobs("process", see_all=True):
            return "A processing run is going: test when no run is going, so the times are fair."
        p = plan(readers, threads, memory_gb)
        _test = {"id": datetime.now().strftime("%H%M%S"), "state": "preparing",
                 "message": "Choosing the test files", "readers": p["readers"], "threads": p["threads"],
                 "memory_budget_gb": p["memory_budget_gb"], "memory_auto": p["memory_auto"],
                 "warnings": p["warnings"], "done": 0, "total": 0, "by": user_name,
                 "started_at": datetime.now().isoformat(timespec="seconds")}
    threading.Thread(target=_run_test, args=(job_manager, p, fresh_sample), daemon=True).start()
    return None


def _set(**kw):
    with _lock:
        _test.update(kw)


def _run_test(job_manager, p, fresh_sample):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from backend.reading import extract_worker
    pool = None
    try:
        import psutil
    except Exception:  # noqa: BLE001
        psutil = None
    try:
        sample = _pick_sample(fresh_sample)
        if not sample:
            _set(state="failed", message="No processed PDFs found in the status folders to test with.")
            return
        readers, threads = p["readers"], p["threads"]
        # Idle PIIPS readers would hold memory beside the test's own readers.
        from backend.services.processor import JobManager
        JobManager.close_idle_pool()
        _set(state="loading", total=len(sample),
             message=f"Starting {readers} reader(s) and loading OCR (not timed)")
        pool = ProcessPoolExecutor(max_workers=readers, mp_context=multiprocessing.get_context("spawn"),
                                   initializer=extract_worker.init_worker, initargs=(threads, None))
        for f in [pool.submit(extract_worker.warm_ocr) for _ in range(readers)]:
            f.result()

        _set(state="reading", message="Reading the test files (timed)")
        peak_rss, min_free, cpu, disturbed = 0.0, None, [], False
        if psutil:
            psutil.cpu_percent(interval=None)
        start = time.perf_counter()
        futures = [pool.submit(extract_worker.extract_one, path, True) for path, _k in sample]
        pending = set(futures)
        errors = []
        while pending:
            done_now = {f for f in pending if f.done()}
            pending -= done_now
            for f in done_now:
                try:
                    status, value = f.result()
                    if status != "ok":
                        errors.append(str(value)[:200])
                except Exception as exc:  # noqa: BLE001 - a reader died (memory?)
                    errors.append(f"{type(exc).__name__}: {exc}"[:200])
            _set(done=len(futures) - len(pending))
            if psutil:
                try:
                    rss = 0
                    for proc in list((getattr(pool, "_processes", None) or {}).values()):
                        try:
                            rss += psutil.Process(proc.pid).memory_info().rss
                        except Exception:  # noqa: BLE001
                            pass
                    peak_rss = max(peak_rss, rss / 1024 ** 3)
                    free = psutil.virtual_memory().available / 1024 ** 3
                    min_free = free if min_free is None else min(min_free, free)
                    cpu.append(psutil.cpu_percent(interval=None))
                except Exception:  # noqa: BLE001
                    pass
            if job_manager.active_jobs("process", see_all=True):
                disturbed = True
            if pending:
                time.sleep(0.5)
        seconds = time.perf_counter() - start
        n = len(sample)
        scanned = sum(1 for _p, k in sample if k == "scanned")
        notes = []
        if disturbed:
            notes.append("A processing run started during the test - the time is slower than real.")
        if errors:
            notes.append(f"{len(errors)} file(s) failed: {errors[0]}")
        result = {"id": _test["id"], "readers": readers, "threads": threads,
                  "memory_budget_gb": p["memory_budget_gb"], "memory_auto": p["memory_auto"],
                  "files": n, "scanned": scanned, "original": n - scanned,
                  "seconds": round(seconds, 1),
                  "files_per_min": round(n / seconds * 60, 1) if seconds else None,
                  "per_100_files_min": round(seconds / n * 100 / 60, 1) if n else None,
                  "peak_ram_gb": round(peak_rss, 2), "min_free_ram_gb": round(min_free, 1) if min_free else None,
                  "cpu_avg": round(sum(cpu) / len(cpu)) if cpu else None,
                  "errors": len(errors), "warnings": p["warnings"], "notes": notes,
                  "fair": not disturbed and not errors, "by": _test.get("by"),
                  "at": datetime.now().isoformat(timespec="minutes")}
        with _lock:
            _results.insert(0, result)
            del _results[_MAX_RESULTS:]
        _set(state="done", message=f"Done: {n} files in {seconds:.1f} s", done=n)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _set(state="failed", message=f"Test failed: {exc}")
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)


# ---- SQL Server memory (read-only) -----------------------------------------
# Every database and every query by RAM, highest first on the SQL Server PIIPS
# connects to. Reads SQL Server's own statistics views only (needs the
# VIEW SERVER STATE permission) - nothing is changed. The server is shared,
# so other applications' databases show here too.

_SQL_TOP_DATABASES = """
SELECT ISNULL(DB_NAME(database_id), 'Internal'), COUNT_BIG(*) * 8 / 1024.0
FROM sys.dm_os_buffer_descriptors
GROUP BY database_id
ORDER BY 2 DESC"""

_SQL_RUNNING = """
SELECT DB_NAME(r.database_id), g.session_id, s.login_name, s.host_name,
       g.granted_memory_kb / 1024.0, g.requested_memory_kb / 1024.0,
       DATEDIFF(SECOND, g.request_time, GETDATE()),
       SUBSTRING(t.text, 1, 4000)
FROM sys.dm_exec_query_memory_grants g
LEFT JOIN sys.dm_exec_requests r ON r.session_id = g.session_id AND r.request_id = g.request_id
LEFT JOIN sys.dm_exec_sessions s ON s.session_id = g.session_id
OUTER APPLY sys.dm_exec_sql_text(g.sql_handle) t
WHERE g.session_id <> @@SPID
ORDER BY ISNULL(g.granted_memory_kb, g.requested_memory_kb) DESC"""

_SQL_TOP_QUERIES = """
SELECT DB_NAME(CONVERT(INT, pa.value)),
       qs.max_grant_kb / 1024.0, qs.last_grant_kb / 1024.0, qs.max_used_grant_kb / 1024.0,
       qs.execution_count, qs.last_execution_time,
       SUBSTRING(st.text, (qs.statement_start_offset / 2) + 1,
                 ((CASE qs.statement_end_offset WHEN -1 THEN DATALENGTH(st.text)
                   ELSE qs.statement_end_offset END - qs.statement_start_offset) / 2) + 1),
       OBJECT_SCHEMA_NAME(st.objectid, st.dbid), OBJECT_NAME(st.objectid, st.dbid),
       qs.max_spills, qs.max_dop, qs.total_logical_reads / NULLIF(qs.execution_count, 0), qs.max_rows,
       (SELECT query_plan FROM sys.dm_exec_text_query_plan(
            qs.plan_handle, qs.statement_start_offset, qs.statement_end_offset))
FROM sys.dm_exec_query_stats qs
CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
CROSS APPLY sys.dm_exec_plan_attributes(qs.plan_handle) pa
WHERE pa.attribute = 'dbid' AND qs.max_grant_kb > 0
ORDER BY qs.last_execution_time DESC, qs.max_grant_kb DESC"""


def _gb_or_mb(mb_value):
    return f"{mb_value / 1024:.1f} GB" if mb_value >= 1024 else f"{mb_value:.0f} MB"


def _memory_reasons(max_mb, used_mb, spills, dop, reads_per_run, rows, text, plan):
    """Plain-language reasons a query reserved a lot of memory, from its
    statistics and its cached plan (SQL Server's own warnings).
    Sample: _memory_reasons(1993, 34, 0, 1, 6391, 2, "SELECT DISTINCT ...", "<ShowPlanXML ...>")"""
    import re
    from collections import Counter
    plan = plan or ""
    reasons = []
    if max_mb and used_mb is not None and used_mb < max_mb * 0.25:
        reasons.append(f"Over-estimated: reserved {_gb_or_mb(max_mb)} but needed only {_gb_or_mb(used_mb)} "
                       f"- SQL Server expected far more rows than it got"
                       + (f" (only {rows} row{'s' if rows != 1 else ''} returned)" if rows is not None and rows < 1000 else ""))
    converts = re.findall(r'<PlanAffectingConvert ConvertIssue="([^"]+)" Expression="([^"]+)"', plan)
    if converts:
        expr = converts[0][1].replace("&gt;", ">").replace("&lt;", "<")
        reasons.append(f"Data type conversion ({expr}) - {converts[0][0].lower()} goes wrong"
                       + (f", {len(converts)} places" if len(converts) > 1 else ""))
    missing = re.findall(r'<MissingIndexGroup Impact="([\d.]+)"', plan)
    if missing:
        tables = re.findall(r'<MissingIndex Database="[^"]*" Schema="[^"]*" Table="\[([^\]]+)\]"', plan)
        reasons.append(f"Missing index (SQL Server suggests one, {float(max(missing, key=float)):.0f}% gain)"
                       + (f" on {', '.join(dict.fromkeys(tables))}" if tables else ""))
    if spills:
        reasons.append(f"Spilled to tempdb ({spills} pages) - memory given was still too small")
    ops = Counter(re.findall(r'PhysicalOp="([^"]+)"', plan))
    scans = ops.get("Clustered Index Scan", 0) + ops.get("Table Scan", 0) + ops.get("Index Scan", 0)
    if scans >= 5:
        reasons.append(f"Reads whole tables {scans} times (index/table scans)")
    memory_ops = []
    if ops.get("Sort"):
        memory_ops.append(f"{ops['Sort']} sort{'s' if ops['Sort'] > 1 else ''}")
    if ops.get("Hash Match"):
        memory_ops.append(f"{ops['Hash Match']} hash join/group{'s' if ops['Hash Match'] > 1 else ''}")
    if memory_ops:
        cause = [w for w in ("DISTINCT", "ORDER BY", "GROUP BY", "UNION") if w in (text or "").upper()]
        reasons.append(f"{' and '.join(memory_ops)} need working memory"
                       + (f" ({', '.join(cause)})" if cause else ""))
    if ops.get("Table Spool") or ops.get("Index Spool"):
        reasons.append("Builds temporary spools of rows in memory")
    if reads_per_run and reads_per_run * 8 / 1024 >= 100:
        reasons.append(f"Reads about {_gb_or_mb(reads_per_run * 8 / 1024)} of data per run")
    if dop and dop > 1:
        reasons.append(f"Runs in parallel ({dop} threads), which multiplies memory")
    if re.search(r'<Warnings[^>]*NoJoinPredicate="true"', plan):
        reasons.append("A join has no join condition")
    return reasons or ["Large rows or many rows in sorts/joins - no specific warning in the plan"]


def _mb(v):
    return round(float(v), 1) if v is not None else None


def _sql_text(v):
    return " ".join(str(v or "").split())


def sql_memory():
    """Every database (highest RAM first) and every query (latest run first) on the SQL Server.
    Sample: sql_memory() -> {"server": {...}, "databases": [...], "running": [...], "queries": [...]}"""
    from backend.db import database
    conn = database.get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE')")
        if not cur.fetchone()[0]:
            return {"error": "The PIIPS SQL login has no VIEW SERVER STATE permission, "
                             "so SQL Server memory can't be read."}
        cur.execute("SELECT @@SERVERNAME, physical_memory_in_use_kb / 1024.0 FROM sys.dm_os_process_memory")
        name, used_mb = cur.fetchone()
        cur.execute("SELECT total_physical_memory_kb / 1024.0, available_physical_memory_kb / 1024.0 "
                    "FROM sys.dm_os_sys_memory")
        total_mb, free_mb = cur.fetchone()
        cur.execute("SELECT CONVERT(BIGINT, value_in_use) FROM sys.configurations "
                    "WHERE name = 'max server memory (MB)'")
        max_mb = cur.fetchone()[0]
        server = {
            "name": name,
            "ram_total_gb": round(float(total_mb) / 1024, 1),
            "ram_free_gb": round(float(free_mb) / 1024, 1),
            "sql_used_gb": round(float(used_mb) / 1024, 1),
            # 2147483647 = SQL Server's default "no limit".
            "max_server_memory_gb": None if max_mb >= 2147483647 else round(max_mb / 1024, 1),
        }

        cur.execute(_SQL_TOP_DATABASES)
        databases = [{"database": r[0], "ram_mb": _mb(r[1])} for r in cur.fetchall()]

        cur.execute(_SQL_RUNNING)
        running = [{"database": r[0], "session_id": r[1], "login": r[2], "host": r[3],
                    "granted_mb": _mb(r[4]), "requested_mb": _mb(r[5]), "waiting_s": r[6],
                    "query": _sql_text(r[7])} for r in cur.fetchall()]

        cur.execute(_SQL_TOP_QUERIES)
        queries = []
        for r in cur.fetchall():
            max_mb, used_mb = _mb(r[1]), _mb(r[3])
            queries.append({
                "database": r[0], "max_mb": max_mb, "last_mb": _mb(r[2]), "used_mb": used_mb,
                "runs": r[4], "last_run": r[5].strftime("%d-%m-%Y %H:%M") if r[5] else "",
                "last_run_sort": r[5].strftime("%Y%m%d%H%M%S") if r[5] else "",
                "query": _sql_text(r[6]),
                "procedure": f"{r[7]}.{r[8]}" if r[8] else "",
                "reasons": _memory_reasons(max_mb or 0, used_mb, r[9], r[10], r[11], r[12], r[6], r[13]),
            })
        return {"server": server, "databases": databases, "running": running, "queries": queries,
                "at": datetime.now().strftime("%d-%m-%Y %H:%M:%S")}
    finally:
        conn.close()


def sql_memory_excel(out_path):
    """Write the SQL Server memory report (same data as the panel) to an
    .xlsx: Summary, Databases, Running now, Queries (full query text and
    reasons). Returns out_path. Sample: sql_memory_excel("C:/temp/sql_memory.xlsx")"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    data = sql_memory()
    if data.get("error"):
        raise ValueError(data["error"])

    font, bold = Font(name="Arial", size=10), Font(name="Arial", size=10, bold=True)
    head_fill = PatternFill("solid", fgColor="DDE7F3")
    wrap = Alignment(wrap_text=True, vertical="top")
    top = Alignment(vertical="top")
    cell_max = 32000  # Excel holds up to 32,767 characters in a cell

    def sheet(ws, headers, rows, widths, wrap_cols=()):
        ws.append(headers)
        for c in ws[1]:
            c.font, c.fill = bold, head_fill
        for r in rows:
            ws.append([v[:cell_max] if isinstance(v, str) else v for v in r])
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.font = font
                c.alignment = wrap if c.column in wrap_cols else top
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
        ws.freeze_panes = "A2"

    wb = Workbook()
    s = data["server"]
    ws = wb.active
    ws.title = "Summary"
    sheet(ws, ["Item", "Value"], [
        ["Report taken at", data["at"]],
        ["SQL Server", s["name"]],
        ["Server RAM (GB)", s["ram_total_gb"]],
        ["Free now (GB)", s["ram_free_gb"]],
        ["Used by SQL Server (GB)", s["sql_used_gb"]],
        ["SQL Server memory limit (GB)",
         "No limit" if s["max_server_memory_gb"] is None else s["max_server_memory_gb"]],
        ["Note", "Read-only report from SQL Server's own statistics. The server is shared, so other "
                 "applications' databases are included. Query statistics count since SQL Server last "
                 "cleared them (restart or plan cache clear)."],
    ], [32, 90], wrap_cols=(2,))

    sheet(wb.create_sheet("Databases"), ["#", "Database", "RAM (MB, cached data)"],
          [[i, d["database"], d["ram_mb"]] for i, d in enumerate(data["databases"], 1)], [6, 34, 22])

    sheet(wb.create_sheet("Running now"),
          ["Database", "Session", "Login", "Host", "Granted (MB)", "Requested (MB)", "Running for (s)", "Query"],
          [[r["database"], r["session_id"], r["login"], r["host"], r["granted_mb"], r["requested_mb"],
            r["waiting_s"], r["query"]] for r in data["running"]] or [["No query is holding memory right now."]],
          [20, 9, 20, 20, 13, 15, 15, 100], wrap_cols=(8,))

    sheet(wb.create_sheet("Queries"),
          ["#", "Database", "Procedure", "Max RAM (MB)", "Really used (MB)", "Last run (MB)", "Runs",
           "Last run at", "Why so much RAM", "Query"],
          [[i, q["database"], q["procedure"] or "Ad hoc query", q["max_mb"], q["used_mb"], q["last_mb"],
            q["runs"], q["last_run"], "\n".join(f"- {x}" for x in q["reasons"]), q["query"]]
           for i, q in enumerate(data["queries"], 1)],
          [5, 16, 40, 13, 15, 13, 8, 17, 70, 100], wrap_cols=(9, 10))

    wb.save(out_path)
    return out_path
