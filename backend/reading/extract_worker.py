"""
Worker-process side of PIIPS's parallel extraction.

processor.py fans a run's files out to a small pool of worker processes so
several PDFs are extracted at the same time. PaddleOCR is CPU bound and not
thread-safe, so the parallelism is per PROCESS: each worker loads its own
OCREngine once (lazily, on its first file) and reuses it for every file it is
given. Everything here must stay importable without importing processor.py
(a spawned worker re-imports this module, nothing else of the app).
"""

import os

_engine = None
_progress_queue = None


def init_worker(ocr_threads, progress_queue=None):
    """Pool initializer: cap PaddleOCR's own thread count so N workers don't
    each grab every core (see ocr_engine.OCREngine.initialize), and remember
    the queue per-file progress is reported on.
    Sample: init_worker(2, queue)"""
    global _progress_queue
    os.environ["PIIPS_OCR_THREADS"] = str(max(1, min(5, int(ocr_threads))))
    _progress_queue = progress_queue


def extract_one(path, allow_scanned):
    """Extract one document in this worker. Returns ("ok", ocr_result) or
    ("err", message) - an exception is returned, not raised, so a bad file
    never poisons the pool and the message survives pickling intact.
    Sample: extract_one('D:/PIIPS/Input/PT/PART/Chennai/a.pdf', False)"""
    global _engine
    try:
        if _engine is None:
            from backend.reading.ocr_engine import OCREngine
            _engine = OCREngine()

        last = [None]

        def report(fraction):
            # Percent and the page being read ("page 2 of 22") for the label.
            pct = int(fraction * 100)
            pos = _engine.page_pos
            if _progress_queue is not None and (pct, pos) != last[0]:
                last[0] = (pct, pos)
                _progress_queue.put((path, pct, pos))

        return "ok", _engine.read_pdf(path, allow_scanned=allow_scanned, progress=report)
    except Exception as exc:  # noqa: BLE001 - reported back per file
        import traceback
        traceback.print_exc()
        return "err", str(exc)


def warm_ocr():
    """Load this worker's OCR engine AND PaddleOCR now, waiting for it (the
    Performance Settings speed test times reading only, not loading).
    Sample: warm_ocr() -> pid"""
    global _engine
    from backend.reading.ocr_engine import OCREngine
    if _engine is None:
        _engine = OCREngine()
    with OCREngine._ocr_lock:
        OCREngine.initialize()
    return os.getpid()


def warm():
    """Load this worker's OCR engine ahead of its first real file.
    Sample: warm() -> pid"""
    global _engine
    if _engine is None:
        from backend.reading.ocr_engine import OCREngine
        _engine = OCREngine()

        def _load_ocr():
            # PaddleOCR is loaded lazily (a born-digital page never needs it),
            # but load it in the background NOW so the first scanned file of a
            # run doesn't wait ~25 s for it. Same lock the page OCR takes, so
            # a scan arriving mid-load simply waits for this one load.
            try:
                with OCREngine._ocr_lock:
                    OCREngine.initialize()
            except Exception:  # noqa: BLE001 - it will be retried on first use
                pass

        import threading
        threading.Thread(target=_load_ocr, daemon=True).start()
    return os.getpid()
