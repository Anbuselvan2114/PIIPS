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
