"""
Background invoice-processing jobs for PIIPS.

A job scans the configured PDF folder, runs each PDF through the OCR
engine, maps the result into the downstream invoice schema and writes
one <pdf>.json per file. Progress is tracked in memory so the frontend
can poll it and drive a live progress bar.

Processing runs on a worker thread (only one job per mode at a time). The
per-file extraction itself is fanned out to a small pool of worker
PROCESSES (PaddleOCR is CPU bound and not thread-safe, so the parallelism is
per process - see extract_worker.py); everything after extraction (format
match, duplicate check, Service First sync, DB save) stays sequential and in
file order so results are deterministic.

Progress is measured in steps: one per file, plus - in process mode - one
final step for the Service First sync / DB save. A 100-file run therefore
reports 101 steps and only reads 100% once that last step is done.
"""

import json
import multiprocessing
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import FIRST_COMPLETED, CancelledError, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime, timedelta

from backend.reading import extract_worker
from backend.reading.ocr_engine import OCREngine
from backend.reading.invoice_schema import (
    build_invoice_json, resolve_payment_terms, add_days_to_date, _normalize_date,
)
from backend.reading.format_model import FormatModel
from backend.db import template_store
from backend.services import service_api
from backend.reading import proof
from backend.reading import vendor_code
from backend.reading import buyer_order
from backend.reading import gl_code as gl_code_lib

# On a scanned/OCR'd page, a missing PDF-sourced field is normally left as
# DATA MISMATCH (see _save_batch_to_db) - far more likely this one
# document's own numbers being misread than the template itself needing
# work. These particular fields are the exception: each one comes off a
# whole table column or address block (not a single OCR'd character), so a
# blank here means that column/block wasn't picked up from the page at
# all - a template gap training can fix, not scattered OCR noise. Routed
# to NEW TEMPLATE instead in that case, same as a born-digital page.
SCANNED_CRITICAL_PDF_FIELDS = {
    "Buy-from Address", "Pay-to Address", "GST Order Address State", "State",
    "Quantity", "Direct Unit Cost", "Line Amount", "GST Base Amount",
}


class ProcessingJob:

    def __init__(
        self,
        job_id,
        source_folder,
        output_folder,
        unknown_folder="",
        mirror_folder="",
        trained_folder="",
        mode="process",
        started_by=None,
        template_keys=None,
    ):

        self.job_id = job_id
        # Dashboard template dropdown: only these templates' PDFs are
        # processed (empty = every template).
        self.template_keys = set(template_keys or ())
        self.source_folder = source_folder
        self.output_folder = output_folder
        self.unknown_folder = unknown_folder
        self.mirror_folder = mirror_folder   # server New_Format (training src)
        self.trained_folder = trained_folder  # archive after training
        self.mode = mode                 # process | train
        self.export_file = ""            # generated Excel (process mode)
        self.db_saved = {}               # {table: rows_inserted} (process mode)
        self.batch_name = ""             # batch saved to the DB (process mode)
        self.batches_saved = 0           # template batches saved so far in this run
        # Batches saved in part (a template still has chunks to go): kept
        # out of the batch list until the template is done.
        self.unfinished_batches = set()
        # Template of every file, for a colour per template on the bar.
        self.file_template = {}
        self.template_names = []
        self.finished_batches = set()
        # Purchase-tracker attribution: who clicked Start, and when.
        self.started_by = started_by
        self.started_by_name = ""        # shown to every other user watching this run
        # Id of the Scheduler entry that started this run (None = a user's
        # Start click). A scheduled run is shown only to Super Admin/Admin.
        self.schedule_id = None
        self.started_at = datetime.now()
        self.finished_at = None          # set when the run completes or fails
        # Files of this run's templates that another run had already taken
        # when this one started: [{"template", "count", "by"}] - shown on the
        # progress so a user knows why their run has fewer files.
        self.taken_by_others = []

        self.status = "pending"          # pending | running | completed | failed
        # Steps (each drawn as one piece of the progress bar): in process mode
        # a leading "preparing" piece, one per file, and a final Service First
        # sync / save piece; in train mode just one per file. Process mode
        # starts at 1 so the bar exists the instant Start is clicked.
        self.total = 1 if mode == "process" else 0
        self.prep_progress = 0           # 0..100 of the leading "preparing" piece
        self.scanned = False             # Input folder scanned -> file pieces known
        self.file_kind = {}              # path -> 0 original / 1 scanned / 2 photo
        self.file_total = 0              # files only
        self.file_order = []             # source paths, in the order the pieces are drawn
        self.file_progress = {}          # path -> 0..100 (that file's own bar)
        self.file_page = {}              # path -> (page being read, pages in the file)
        self.sync_progress = 0           # 0..100 of the final Service First sync / save piece
        self.processed = 0
        self.current_file = ""
        self.stage = ""                  # Extracting | Syncing | Processing (per file)
        self.error = None
        self.results = []                # per-file result records
        self.errors = []                 # validation errors (shown on dashboard)

        self._lock = threading.Lock()

    # -- progress snapshots ------------------------------------------------

    def _segments(self):
        """Per-piece progress, 0..100 each: one per file in order, then (process
        mode) the final sync piece. Caller holds the lock."""
        if self.file_order:
            segs = [self.file_progress.get(p, 0) for p in self.file_order]
        else:
            # Files are known (Input folder scanned) but still being sorted
            # into original / scanned / photo: draw the full set of pieces
            # already, all empty, so the bar is split from the very start.
            segs = [0] * self.file_total
        if self.mode == "process":
            segs.insert(0, self.prep_progress)
            if self.file_total or self.scanned:
                segs.append(self.sync_progress)
        return segs

    def _percent(self):
        if self.total <= 0:
            return 0
        segs = self._segments()
        if segs and len(segs) == self.total:
            # Overall progress is the average of every piece's own bar, so it
            # moves smoothly while several files extract at once - and stays
            # under 100 until the run is really finished.
            pct = round(sum(segs) / len(segs), 2)
            return 100 if self.status == "completed" else min(pct, 99)
        return round(self.processed / self.total * 100, 2)

    def set_file_progress(self, path, pct, page_pos=None):
        """Record one file's own progress (never backwards, 99 max until its
        extraction has actually finished), and the page being read, as
        (page, pages). Sample: job.set_file_progress(p, 40, (2, 22))"""
        with self._lock:
            if path in self.file_progress and self.file_progress[path] < 100:
                self.file_progress[path] = max(self.file_progress[path], min(int(pct), 99))
                if page_pos and page_pos[1]:
                    self.file_page[path] = (int(page_pos[0]), int(page_pos[1]))

    def _reading_pages(self):
        """Files being read right now and the page each is on, in bar order:
        [{"file_no": 780, "file": "a.pdf", "page": 2, "pages": 22}].
        Caller holds the lock."""
        out = []
        for i, p in enumerate(self.file_order, start=1):
            if 0 < self.file_progress.get(p, 0) < 100 and p in self.file_page:
                page, pages = self.file_page[p]
                out.append({"file_no": i, "file": os.path.basename(p),
                            "page": max(1, min(page, pages)), "pages": pages})
        return out

    def finish_file(self, path):
        with self._lock:
            if path in self.file_progress:
                self.file_progress[path] = 100

    def segment_kinds(self):
        """Kind of every piece, aligned with _segments(): -1 preparing,
        0 original PDF, 1 scanned, 2 photographed, -2 final sync. Caller
        holds the lock."""
        kinds = ([self.file_kind.get(p, 0) for p in self.file_order]
                 if self.file_order else [0] * self.file_total)
        if self.mode == "process":
            kinds.insert(0, -1)
            if self.file_total or self.scanned:
                kinds.append(-2)
        return kinds

    def segment_templates(self):
        """Template (index into template_names) of every piece, aligned with
        _segments(). Caller holds the lock."""
        index = {name: i for i, name in enumerate(self.template_names)}
        out = [index.get(self.file_template.get(p)) for p in self.file_order] if self.file_order \
            else [None] * self.file_total
        if self.mode == "process":
            out.insert(0, None)
            if self.file_total or self.scanned:
                out.append(None)
        return out

    def set_prep(self, pct, stage=None):
        """Advance the leading "preparing" piece (and say what is happening).
        Sample: job.set_prep(40, "Preparing (loading processed invoices)")"""
        with self._lock:
            self.prep_progress = max(self.prep_progress, min(int(pct), 100))
            if stage:
                self.stage = stage
                self.current_file = ""

    def set_sync_progress(self, pct):
        with self._lock:
            self.sync_progress = max(self.sync_progress, min(int(pct), 100))

    def status_dict(self, brief=False):
        """Lightweight snapshot for polling (no extracted JSON payload).
        `brief=True` also leaves out the per-file result list and errors - a
        run of hundreds of files makes those large, and every signed-in
        user's screen polls this once a second while a run is going.
        Sample: job.status_dict(brief=True)"""

        with self._lock:
            snapshot = {
                "job_id": self.job_id,
                "mode": self.mode,
                "status": self.status,
                "total": self.total,
                "file_total": self.file_total,
                "started_by": self.started_by,
                "started_by_name": self.started_by_name,
                "scheduled": self.schedule_id is not None,
                "started_at": self.started_at.isoformat(timespec="seconds"),
                # Seconds since Start, measured on the server (stops when the
                # run ends), so every screen shows the same elapsed time.
                "elapsed_seconds": int(((self.finished_at or datetime.now())
                                        - self.started_at).total_seconds()),
                "taken_by_others": list(self.taken_by_others),
                "processed": self.processed,
                "percent": self._percent(),
                # one 0..100 value per piece of the segmented bar
                "segments": self._segments(),
                # what each piece is: -1 preparing, 0 original, 1 scanned,
                # 2 photo, -2 final sync (tooltips)
                "segment_kinds": self.segment_kinds(),
                # how many files are being extracted at this very moment
                "active_files": sum(
                    1 for v in self.file_progress.values() if 0 < v < 100
                ),
                "current_file": self.current_file,
                # each file being read now and its page: "page 2 of 22"
                "reading_pages": self._reading_pages(),
                "stage": self.stage,
                "error": self.error,
                "export_file": self.export_file,
                "batch_name": self.batch_name,
                "batches_saved": self.batches_saved,
                # One entry per bar piece: the index into "templates" of that
                # file's template (None for the preparing / saving pieces).
                "templates": list(self.template_names),
                "segment_templates": self.segment_templates(),
            }
            if brief:
                return snapshot
            snapshot.update({
                "results": [
                    {
                        "file": r["file"],
                        "status": r["status"],
                        "error": r.get("error"),
                        "output": r.get("output"),
                        "format": r.get("format"),
                        "format_status": r.get("format_status"),
                        "moved_to": r.get("moved_to"),
                        "batch": r.get("batch"),
                        "reason": r.get("reason"),
                        "existing_batch": r.get("existing_batch"),
                    }
                    for r in self.results
                ],
                "errors": list(self.errors),
            })
            return snapshot

    def result_dict(self):
        """Full snapshot including each file's extracted JSON.
        Sample: job.result_dict()"""

        with self._lock:
            return {
                "job_id": self.job_id,
                "status": self.status,
                "total": self.total,
                "processed": self.processed,
                "output_folder": self.output_folder,
                "results": list(self.results),
            }


def _fill_missing_address(data, company_addresses):
    """Ship-to address for an EXPENSES invoice that prints none: the
    configured address of our company's GSTIN and PIN code, else the company's
    name. Without a PIN on the invoice the GSTIN alone decides only when it has
    a single office - which of several is meant is never guessed.
    Where it came from is kept for the Fields screen."""
    if str(data.get("buyer_address1") or "").strip():
        return
    gstin = str(data.get("buyer_gstin") or data.get("consignee_gstin") or "").strip().upper()
    pin = re.sub(r"\D", "", str(data.get("buyer_pincode") or data.get("Ship_to_Post_Code") or ""))
    offices = (company_addresses or {}).get(gstin) or []
    if pin:
        offices = [o for o in offices if str(o.get("pincode") or "") == pin]
    own = offices[0] if len(offices) == 1 else {}
    name = str(data.get("buyer_name") or "").strip()
    if own.get("address1"):
        data["buyer_address1"] = own["address1"]
        data["buyer_address2"] = own.get("address2", "")
        data["buyer_city"] = own.get("city", "")
        data["buyer_pincode"] = own.get("pincode", "")
        data["Ship_to_Address_Source"] = (
            "GST No. + PIN (Configuration)" if pin else "GST No. (Configuration)")
    elif name:
        data["buyer_address1"] = name[:50].strip()
        data["Ship_to_Address_Source"] = "Company Name"


_OUT_OF_MEMORY_RE = re.compile(
    r"unable to allocate|malloc|insufficient memory|out ?of ?memory|cannot allocate|"
    r"memoryerror|bad_alloc|not enough memory|paging file", re.I)


def _out_of_memory(exc):
    """True when a read failed because the server had no memory left (the
    PDF itself is fine). Sample: _out_of_memory(MemoryError()) -> True"""
    return isinstance(exc, MemoryError) or bool(
        _OUT_OF_MEMORY_RE.search(f"{type(exc).__name__}: {exc}"))


class JobManager:

    def __init__(self):
        self._jobs = {}
        # (mode, owner) -> job_id. Training: one run at a time (owner None).
        # Processing: one run per user, and users run side by side.
        self._active = {}
        self._lock = threading.Lock()

    # Processing runs side by side, one per user. A file belongs to exactly
    # one run: the run that found it waiting first (path -> job_id).
    _claims = {}
    # Invoices accepted by the runs going now, so two runs never both save
    # the same invoice: match key -> (job_id, batch name).
    _inflight = {}
    _share_lock = threading.Lock()
    # Saving to the database and the end-of-run tidy-up, one run at a time.
    _save_lock = threading.RLock()
    _batch_names_used = set()

    def claimed_paths(self, include_scheduled=True):
        """Files the runs going now have taken (normalised paths); without
        the Scheduler's runs when `include_scheduled` is False (what users
        other than Super Admin/Admin see).
        Sample: job_manager.claimed_paths() -> {"d:\\piips\\input\\pt\\part\\chennai\\a.pdf"}"""
        with JobManager._share_lock:
            running = {j.job_id for j in self._running_process_jobs()
                       if include_scheduled or j.schedule_id is None}
            return {p for p, j in JobManager._claims.items() if j in running}

    def finished_paths(self, include_scheduled=True):
        """Files the runs going now have already read (they stay in Input
        until their template's batch is saved). Normalised paths."""
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.mode == "process" and j.status in ("pending", "running")
                    and (include_scheduled or j.schedule_id is None)]
        done = set()
        for j in jobs:
            with j._lock:
                done |= {os.path.normcase(os.path.abspath(p)) for p, pct in j.file_progress.items() if pct >= 100}
        return done

    def unfinished_batches(self):
        """Batch names a run going now has saved only in part.
        Sample: job_manager.unfinished_batches() -> {"PIIPS_Batch_..._PT_PART_Chennai"}"""
        with self._lock:
            jobs = [j for j in self._jobs.values() if j.status in ("pending", "running")]
        out = set()
        for j in jobs:
            out |= set(getattr(j, "unfinished_batches", ()))
        return out

    def _running_process_jobs(self):
        return [j for j in self._jobs.values()
                if j.mode == "process" and j.status in ("pending", "running")]

    def active_jobs(self, mode="process", user_id=None, see_all=False, see_scheduled=False):
        """Running jobs of `mode`: every one for a Super Admin (`see_all`),
        else only `user_id`'s own Start-clicked runs, plus the Scheduler's
        runs when `see_scheduled` (Admin).
        Sample: job_manager.active_jobs("process", user_id=7, see_scheduled=True)"""
        with self._lock:
            jobs = [j for j in self._jobs.values()
                    if j.mode == mode and j.status in ("pending", "running")]
        if not see_all:
            jobs = [j for j in jobs
                    if (j.schedule_id is None and j.started_by == user_id)
                    or (see_scheduled and j.schedule_id is not None)]
        return sorted(jobs, key=lambda j: j.started_at)

    def get(self, job_id):
        """Return the job with this id, or None. Sample: job_manager.get('a1b2c3d4e5f6')"""
        return self._jobs.get(job_id)

    def active_job(self, mode=None, user_id=None):
        """Active job for a given mode (a process job: `user_id`'s own), or
        any running job if mode is None.
        Sample: job_manager.active_job('process', user_id=7)"""
        with self._lock:
            if mode:
                jid = self._active.get((mode, user_id if mode == "process" else None))
                return self._jobs.get(jid) if jid else None
            for jid in self._active.values():
                job = self._jobs.get(jid)
                if job and job.status in ("pending", "running"):
                    return job
        return None

    def start(
        self,
        source_folder,
        output_folder,
        unknown_folder="",
        mirror_folder="",
        trained_folder="",
        mode="process",
        started_by=None,
        template_keys=None,
        schedule_id=None,
    ):
        """
        Create and launch a job. `template_keys` (["PT\\PART\\Chennai"])
        limits a process job to the PDFs uploaded under those templates. A train job and a process job may run at
        the same time, but not two of the same mode. Returns
        (job, error_message).

        Sample: job_manager.start('D:/PIIPS/Input', 'D:/PIIPS/Output', unknown_folder='D:/PIIPS/New_Format', mode='process', started_by=7)
        """

        with self._lock:

            # A scheduled run has its own slot: it never blocks (or is
            # blocked by) its creator's own Start-clicked run.
            owner = (("schedule", schedule_id) if schedule_id is not None else started_by) \
                if mode == "process" else None
            current = self._jobs.get(self._active.get((mode, owner)))

            if current and current.status in ("pending", "running"):
                if schedule_id is not None:
                    return None, "The previous run of this schedule is still going."
                if mode == "process":
                    return None, ("Your processing run is still going. Please wait for it to "
                                  "finish - its progress is shown on your screen.")
                who = f" (started by {current.started_by_name})" if current.started_by_name else ""
                return None, (
                    f"A {mode} job is already running{who}. "
                    "Please wait for it to finish - its progress is shown on every screen."
                )

            job_id = uuid.uuid4().hex[:12]
            starter = ""
            if started_by:
                try:
                    from backend.db import database
                    info = database.get_username_and_role(started_by)
                    starter = (info or {}).get("username") or ""
                except Exception:  # noqa: BLE001 - the name is cosmetic
                    starter = ""
            job = ProcessingJob(
                job_id,
                source_folder,
                output_folder,
                unknown_folder,
                mirror_folder,
                trained_folder,
                mode,
                started_by=started_by,
                template_keys=template_keys,
            )

            job.started_by_name = starter
            job.schedule_id = schedule_id
            self._jobs[job_id] = job
            self._active[(mode, owner)] = job_id

        thread = threading.Thread(
            target=self._run,
            args=(job,),
            daemon=True,
        )
        thread.start()

        return job, None

    # -- worker ------------------------------------------------------------

    def _run(self, job):

        with job._lock:
            job.status = "running"

        try:

            accepted = (".pdf",) + OCREngine.IMAGE_EXTS

            # Process mode scans Input recursively (PDFs live in
            # <Input>/<entity>/<template>/ subfolders); train mode scans the
            # flat New_Format folder.
            job.set_prep(3, "Preparing (scanning the Input folder)")
            source_files = []

            def _key_of(path):
                """Template key of a PDF's own folder ("trichy" and a
                template nested under it, "trichy/service", are different)."""
                entity, invoice_type, name = template_store._split_path(job.source_folder, path)
                return f"{entity}\\{invoice_type}\\{name}" if entity else None

            if job.mode == "process":
                for root, _dirs, files in os.walk(job.source_folder):
                    for f in files:
                        if f.lower().endswith(accepted):
                            source_files.append(os.path.join(root, f))
                if job.template_keys:
                    source_files = [p for p in source_files if _key_of(p) in job.template_keys]
                # Every file waiting now that no other run has taken is this
                # run's; a file another user's run already took is left to it.
                with JobManager._share_lock:
                    running = {j.job_id for j in self._running_process_jobs()}
                    for path in list(JobManager._claims):
                        if JobManager._claims[path] not in running:
                            del JobManager._claims[path]
                    key = lambda p: os.path.normcase(os.path.abspath(p))  # noqa: E731
                    taken = {}
                    for p in source_files:
                        other = self._jobs.get(JobManager._claims.get(key(p)))
                        if other is None:
                            continue
                        by = ("a scheduled run" if other.schedule_id is not None
                              else f"{other.started_by_name}'s run" if other.started_by_name
                              else "another user's run")
                        slot = (_key_of(p) or "", by)
                        taken[slot] = taken.get(slot, 0) + 1
                    job.taken_by_others = [{"template": t, "count": n, "by": b}
                                           for (t, b), n in sorted(taken.items())]
                    source_files = [p for p in source_files if key(p) not in JobManager._claims]
                    for p in source_files:
                        JobManager._claims[key(p)] = job.job_id
            else:
                for f in os.listdir(job.source_folder):
                    if f.lower().endswith(accepted):
                        source_files.append(os.path.join(job.source_folder, f))
            source_files.sort()

            kinds = {p: 0 for p in source_files}
            with job._lock:
                job.file_total = len(source_files)
                # Process mode has two extra steps: the leading "preparing"
                # piece and the final Service First sync + database save.
                job.total = len(source_files) + (2 if job.mode == "process" else 0)
            if job.mode == "process":
                job.set_prep(15, "Preparing (found %d files)" % len(source_files))
                # Draw the pieces original PDFs first, then scanned, then
                # photographed ones - and, inside each group, smallest file
                # first (processing order itself is unchanged).
                kinds = self._classify_files(job, source_files)
            # Process mode runs one template at a time and saves its batch
            # the moment that template is done (not at the end of the run).
            if job.mode == "process":
                by_template = {}
                for p in source_files:
                    by_template.setdefault(_key_of(p), []).append(p)
                template_order = sorted(by_template, key=lambda k: (k is None, k or ""))
                file_groups = []
                for k in template_order:
                    # Many files of one template: worked through in chunks
                    # (see CHUNK_SIZE), in the background only - every chunk
                    # is saved into the template's one batch.
                    files = by_template[k]
                    size = self._chunk_size()
                    for n, start in enumerate(range(0, len(files), size), start=1):
                        file_groups.append((k, files[start:start + size], n))
            else:
                template_order = [None]
                file_groups = [(None, source_files, 1)]
            # The bar is drawn in the order the templates/chunks are processed.
            group_of = {p: n for n, (_k, files, _c) in enumerate(file_groups) for p in files}
            if job.mode == "process":
                with job._lock:
                    job.template_names = [k for k in template_order if k]
                    job.file_template = {p: k for k, files, _c in file_groups for p in files}
            with job._lock:
                job.file_order = sorted(
                    source_files, key=lambda p: (group_of.get(p, 0), kinds[p], self._file_size(p), p)
                )
                job.file_progress = {p: 0 for p in source_files}
                job.file_kind = kinds
                job.scanned = True

            os.makedirs(job.output_folder, exist_ok=True)
            if job.unknown_folder:
                os.makedirs(job.unknown_folder, exist_ok=True)

            # Process mode: assign this run's batch name and load the set of
            # invoices already saved in earlier batches (for de-duplication).
            invoice_map = {}
            vendor_history = {}
            # One Start run scans every template's Input subfolder at once,
            # so it can easily contain files for several different
            # Templates - each gets its OWN batch (via _batch_name_for
            # below, keyed on that file's own template key) instead of all
            # being lumped into one shared batch just because they were
            # processed in the same click.
            batch_names_by_tkey = {}

            def _batch_name_for(tkey):
                """This run's batch name for template key `tkey` (""/None
                for a file with no resolvable template) - same key always
                reuses the same batch name within this run; a first-seen
                key mints a new one from the run's base timestamp name."""
                if tkey not in batch_names_by_tkey:
                    if tkey:
                        suffix = re.sub(r"[^A-Za-z0-9]+", "_", tkey).strip("_")
                        batch_names_by_tkey[tkey] = f"{job.batch_name}_{suffix}"
                    else:
                        batch_names_by_tkey[tkey] = job.batch_name
                return batch_names_by_tkey[tkey]

            if job.mode == "process":
                # Two users starting in the same second still get their own batches.
                with JobManager._share_lock:
                    stamp = datetime.now()
                    while "PIIPS_Batch_" + stamp.strftime("%Y%m%d_%H%M%S") in JobManager._batch_names_used:
                        stamp += timedelta(seconds=1)
                    job.batch_name = "PIIPS_Batch_" + stamp.strftime("%Y%m%d_%H%M%S")
                    JobManager._batch_names_used.add(job.batch_name)
                job.set_prep(20, "Preparing (loading already-processed invoices)")
                try:
                    from backend.db import config_store
                    if (config_store.load_config().get("db_connection") or "").strip():
                        from backend.db import database
                        invoice_map = database.get_processed_invoices()
                        vendor_history = database.vendor_history()
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                job.set_prep(55, "Preparing (loading trained templates)")

            fmt_model = FormatModel()
            if job.mode == "process":
                job.set_prep(70, "Preparing (starting extraction workers)")

            # Whether a scanned/photocopied invoice gets OCR-extracted
            # instead of rejected outright is now a PER-TEMPLATE setting
            # (tbl_Template.AllowScannedPdfs, set on the Template screen) -
            # see ocr_engine.read_pdf's own docstring for the full
            # rationale. A brand-new, not-yet-trained vendor (New_Format)
            # has no template yet to carry that flag, so training mode
            # falls back to the one remaining global Configuration toggle
            # instead. Loaded once per run, not per file.
            try:
                from backend.db import config_store
                allow_scanned_new_vendor = bool(
                    config_store.load_config().get("allow_scanned_pdfs_new_vendor")
                )
            except Exception:  # noqa: BLE001 - default to the safe/off behaviour
                allow_scanned_new_vendor = False

            def _allow_scanned_for(src_path):
                """Whether a scanned/photocopied file at `src_path` may be
                OCR-extracted: training mode uses the one global "new
                vendor" toggle (no template exists yet to ask); normal
                processing uses that file's own template's toggle."""
                if job.mode == "train":
                    return allow_scanned_new_vendor
                entry, _key = template_store.static_for_path(job.source_folder, src_path)
                return bool(entry.get("AllowScannedPdfs"))

            def _finish_group(ctx, verdict):
                """Complete one invoice given its verdict (computed
                immediately for non-SF cases, or from the batched SF apply
                below for PART invoices): New_Format training-copy, payment
                terms/due date, per-item BC linking, JSON write, and the
                tracker record itself. No SF calls happen in here."""
                data = ctx["data"]

                if verdict.get("new_format") and job.unknown_folder:
                    try:
                        self._copy(ctx["src_path"], job.unknown_folder)
                        if job.mirror_folder:
                            self._copy(ctx["src_path"], job.mirror_folder)
                    except Exception:  # noqa: BLE001 - best-effort
                        traceback.print_exc()

                # ---- Payment Terms Code / Due Date ----
                # data["PaymentTermsName"] comes from Service First (GRN
                # only, when SF returned rows); data["payment_terms_code"]
                # already holds whatever the PDF itself states (Mode/Terms
                # of Payment), set earlier in build_invoice_json. Resolve
                # the final code + day count per the business rule, then
                # derive Due Date from Document Date.
                terms_code, terms_days = resolve_payment_terms(
                    data.get("PaymentTermsName", ""),
                    data.get("payment_terms_code", ""),
                )
                data["payment_terms_code"] = terms_code
                data["Due_Date"] = add_days_to_date(
                    data.get("invoice_date", ""), terms_days
                )
                # EXPENSES: a telecom/utility statement's own stated Due
                # Date (see invoice_schema.py's "_stated_due_date") is the
                # vendor's own real due date, not a guess from assumed/
                # default payment terms - read it directly instead of
                # computing one whenever it's actually present.
                if ctx["invoice_type"] == "EXPENSES":
                    stated_due = _normalize_date(data.get("_stated_due_date", ""))
                    if stated_due:
                        data["Due_Date"] = stated_due

                for it in data.get("items", []):
                    line_no = it.get("Line_No", "")
                    it["Document Type"] = ctx["doc_type"]
                    # [Document No.] / [Source ID] are deliberately blank
                    # until the Excel is downloaded (see fetch_batch,
                    # which mints and saves the real one) - never a real
                    # value here.
                    it["Document No."] = ""
                    it["Source Type"] = "39"
                    it["Source Subtype"] = ctx["doc_type"]
                    it["Source ID"] = ""
                    it["Source Ref. No."] = line_no

                # Write the JSON into Output mirroring the Input template
                # structure: <Output>/<entity>/<name>/<file>.json A file
                # split into multiple invoices gets a suffixed name for the
                # 2nd+ one so they don't overwrite each other.
                rel_dir_parts = [p for p in os.path.dirname(ctx["rel"]).split("/") if p]
                out_dir = os.path.join(job.output_folder, *rel_dir_parts)
                os.makedirs(out_dir, exist_ok=True)
                suffix = f"_{ctx['group_idx'] + 1}" if ctx["multi"] else ""
                out_path = os.path.join(
                    out_dir,
                    os.path.splitext(ctx["filename"])[0] + suffix + ".json",
                )

                with open(out_path, "w", encoding="utf-8") as fp:
                    json.dump(data, fp, indent=4, ensure_ascii=False)

                # Attach static after writing the clean JSON so these
                # internal keys stay out of the per-PDF file.
                data["_static"] = ctx["static"]
                data["_template_key"] = ctx["tkey"]
                # So excel_export._link_override can special-case PART
                # invoices' freight/charge lines without a separate lookup.
                data["_invoice_type"] = ctx["invoice_type"]

                # This file's own batch: same template key -> same batch
                # (reused across every file for that template in this run),
                # different key -> a distinct batch, so files uploaded under
                # different Templates never share a batch just because they
                # happened to be processed by the same Start click. Files
                # with no resolvable template (tkey blank) fall back to the
                # run's shared base batch - there's no template to split by.
                rec_batch_name = _batch_name_for(ctx["tkey"] or "")

                rec = {
                    "file": ctx["filename"],
                    # Path relative to the Input root, matching the upload
                    # log's RelPath so the tracker can resolve who
                    # initiated (uploaded) this file.
                    "rel": ctx["rel"],
                    "status": "success",
                    "output": out_path,
                    "format": ctx["fmt_name"],
                    "format_status": "matched" if ctx["fmt_name"] else "unmatched",
                    "batch": rec_batch_name,
                    "data": data,
                    # Service First verdict -> per-invoice tracker status /
                    # IsActive / IsSynced, applied in _save_to_db.
                    "_status": verdict["status"],
                    "_isactive": verdict["is_active"],
                    "_synced": verdict.get("is_synced", False),
                    "_invoice_type": ctx["invoice_type"],
                }
                if verdict.get("reason"):
                    rec["reason"] = verdict["reason"]
                if ctx.get("_reprocess_into_header_id"):
                    rec["_reprocess_into_header_id"] = ctx["_reprocess_into_header_id"]
                if ctx.get("split_path"):
                    rec["split_path"] = ctx["split_path"]
                return rec

            last_chunk = {k: c for k, _files, c in file_groups}
            for group_key, group_files, chunk_no in file_groups:
                # Invoices whose verdict needs Service First, queued up across
                # every file instead of looked up one at a time - see the
                # batched fetch_sf_batch()/apply_sf_batch() call after this loop.
                pending = []

                for src_path, extracted in self._extract_stream(
                    job, group_files, _allow_scanned_for
                ):

                    filename = os.path.basename(src_path)

                    with job._lock:
                        job.stage = "Extracting"

                    try:

                        # `extracted` is the file's OCR result, or the exception
                        # its extraction raised (in a worker process or here).
                        if isinstance(extracted, BaseException):
                            raise extracted
                        ocr_result = extracted
                        fmt_model.repair_gstin(ocr_result)

                        if job.mode == "train":

                            # Learn in memory only; the model is written once at
                            # the end so training updates format_model.json
                            # atomically (a failed run leaves it untouched).
                            fmt_name, learn_status = fmt_model.learn(
                                ocr_result,
                                filename,
                                persist=False,
                            )

                            records = [{
                                "file": filename,
                                "status": "success",
                                "format": fmt_name,
                                "format_status": learn_status,   # learned | exists
                            }]

                        else:

                            # A file of several invoices is judged invoice by
                            # invoice instead (each one's own pages - below).
                            if ocr_result.get("ScanNotClear") and len(ocr_result.get("Invoices") or [ocr_result]) <= 1:
                                raise ValueError(
                                    f"{proof.POOR_PDF} - the scan is not clear. "
                                    "Please upload a clearer PDF."
                                )

                            # Predict against trained formats (matched once per
                            # file, off its primary/first invoice — a PDF with
                            # multiple invoices is assumed to be one vendor).
                            fmt_name, score = fmt_model.match(ocr_result)

                            # Most PDFs contain exactly one invoice; some (e.g. a
                            # batch of service-call reports saved as one file)
                            # contain several distinct ones — ocr_engine already
                            # split those into separate groups. Process each as
                            # its own invoice. An unrecognized format (fmt_name
                            # is None) still goes through this same loop rather
                            # than being parked with no DB record at all — it's
                            # saved with its own NEW TEMPLATE status below so
                            # it's visible/trackable, while still being copied
                            # to New_Format for training exactly as before.
                            invoice_groups = ocr_result.get("Invoices") or [ocr_result]
                            multi = len(invoice_groups) > 1
                            rel = os.path.relpath(src_path, job.source_folder).replace("\\", "/")
                            records = []

                            # Every invoice of the file is proven before any of
                            # them is accepted, so a doubtful page never leaves
                            # half a file behind.
                            group_data = [build_invoice_json(g, src_path) for g in invoice_groups]
                            # The vendor rules (proof.py) are used only when the
                            # matched template is this same vendor's.
                            for data in group_data:
                                data["_format_name"] = fmt_name
                            if fmt_name is not None and ocr_result.get("IsScanned") and all(
                                    proof.vendor_part_missing(d) for d in group_data):
                                # Only a page without the vendor's details was
                                # uploaded (Airtel's 1-page account summary
                                # without its tax invoice pages).
                                raise ValueError(proof.INCOMPLETE_INVOICE)
                            # Several invoices in one file: each is judged on its
                            # own - a failing one becomes its own UNSUPPORTED
                            # record, the others go on (group_reject, used in
                            # the loop below). One invoice: the whole file is
                            # rejected, as before.
                            group_reject = {}
                            if multi:
                                for idx, data in enumerate(group_data):
                                    reason = None
                                    if data.get("_scan_not_clear"):
                                        reason = (f"{proof.POOR_PDF} - the scan is not clear. "
                                                  "Please upload a clearer PDF.")
                                    elif fmt_name is not None and ocr_result.get("IsScanned"):
                                        doubtful = self._unproven_fields(
                                            job, src_path, [data], ocr_result, vendor_history)
                                        if doubtful:
                                            reason = proof.poor_pdf_reason(doubtful)
                                    if reason is None and fmt_name is not None:
                                        history = vendor_history.get(data.get("seller_gstin") or "")
                                        if proof.invoice_no_off_pattern(data, history):
                                            joined = proof.join_split_invoice_no(
                                                data.get("invoice_no"), ocr_result.get("Pages"),
                                                proof.vendor_invoice_no_shapes(data.get("seller_gstin"), fmt_name))
                                            if joined:
                                                data["invoice_no"] = joined
                                        if proof.invoice_no_off_pattern(data, history):
                                            reason = proof.OFF_PATTERN_REASON.format(number=data.get("invoice_no"))
                                    if reason:
                                        group_reject[idx] = reason
                            if not multi and fmt_name is not None and ocr_result.get("IsScanned"):
                                doubtful = self._unproven_fields(
                                    job, src_path, group_data, ocr_result, vendor_history)
                                if doubtful:
                                    raise ValueError(proof.poor_pdf_reason(doubtful))
                            # Every bill, original or scanned: an invoice No. that
                            # is not one of its vendor's own shapes (see
                            # proof.invoice_no_off_pattern) is not saved.
                            if not multi and fmt_name is not None:
                                for data in group_data:
                                    # "GST 25-26/4119" read as "GST": the rest
                                    # of the number from this same PDF.
                                    if proof.invoice_no_off_pattern(
                                            data, vendor_history.get(data.get("seller_gstin") or "")):
                                        joined = proof.join_split_invoice_no(
                                            data.get("invoice_no"), ocr_result.get("Pages"),
                                            proof.vendor_invoice_no_shapes(data.get("seller_gstin"), fmt_name))
                                        if joined:
                                            data["invoice_no"] = joined
                                    if proof.invoice_no_off_pattern(
                                            data, vendor_history.get(data.get("seller_gstin") or "")):
                                        raise ValueError(proof.OFF_PATTERN_REASON.format(
                                            number=data.get("invoice_no")))

                            # Several invoices in one file: one PDF each (its
                            # pages + duplicate copies + e-Way Bill), and the
                            # file's G/L code for an EXPENSES invoice that has
                            # none of its own - only when the whole file has
                            # exactly one G/L code.
                            split_files, file_gl_codes = {}, []
                            if multi:
                                for page in ocr_result.get("Pages") or []:
                                    for code in gl_code_lib.find_gl_codes(page.get("Text") or ""):
                                        if code not in file_gl_codes:
                                            file_gl_codes.append(code)
                                split_files = self._split_pdf(job, src_path, filename, group_data)

                            for group_idx, data in enumerate(group_data):

                                data["Template_Name"] = fmt_name
                                data["Template"] = fmt_name

                                # Whole-document flag from ocr_engine.read_pdf -
                                # used below (Final data-completeness gate) so a
                                # missing PDF-sourced field routes to NEW
                                # TEMPLATE only for a born-digital page; on a
                                # scanned/OCR'd one it's far more likely this
                                # one document's own numbers were misread than
                                # that the (already-matched) template itself
                                # needs work.
                                data["_is_scanned"] = bool(ocr_result.get("IsScanned"))

                                # GST Vendor Type is derived, not extracted:
                                # a seller with a readable GSTIN is GST
                                # Registered, otherwise Unregistered.
                                data["GST_Vendor_Type"] = (
                                    "Registered" if (data.get("seller_gstin") or "").strip()
                                    else "UnRegistered"
                                )

                                inv_no = (data.get("invoice_no") or "").strip()
                                # A caption ("GST") picked up instead of a number.
                                if not any(ch.isdigit() for ch in inv_no):
                                    inv_no = data["invoice_no"] = ""

                                # Static values from the business template chosen
                                # by the PDF's path: <Input>/<entity>/<name>/...
                                static, tkey = template_store.static_for_path(
                                    job.source_folder, src_path
                                )
                                invoice_type = template_store.invoice_type_for_path(
                                    job.source_folder, src_path
                                )

                                # Neither SERVICE nor EXPENSES has a genuine
                                # Buyer's Order No. at all (see the shared
                                # branch further down - no SF/PO-driven verdict
                                # logic runs for either) - build_invoice_json
                                # still reads whatever text happened to match
                                # the "Buyer's Order No." label/SPRPUR pattern
                                # regardless of invoice type (it has no type
                                # awareness of its own), so a PART-style label
                                # appearing incidentally on one of these
                                # vendors' templates (or a stray OCR misread)
                                # can leave a bogus value behind - always force
                                # it blank here instead.
                                if invoice_type in ("SERVICE", "EXPENSES"):
                                    data["buyer_order_no"] = ""
                                    data["buyer_order_doubtful"] = False

                                # PART only: a PO typed at the end of the file
                                # name ("Avantika - 194_SPRPUR-2026-09-10-86617
                                # .pdf") is how a user supplies the PO of a bill
                                # that doesn't print a readable one, then
                                # re-uploads it. Typed, not read, so it wins over
                                # the printed value; a name that tries to carry a
                                # PO but isn't valid is never replaced by the
                                # printed one - it goes back to Buyer Order Entry
                                # with that reason. No PO in the name: the
                                # printed PO is used as before.
                                if invoice_type == "PART":
                                    typed_po, typed_problem = buyer_order.po_from_filename(filename)
                                    if typed_po:
                                        data["buyer_order_no"] = typed_po
                                        data["buyer_order_doubtful"] = False
                                        data["buyer_order_from_filename"] = True
                                    elif typed_problem:
                                        data["buyer_order_no"] = ""
                                        data["buyer_order_doubtful"] = False
                                        data["buyer_order_problem"] = typed_problem

                                # ---- BC relationship key (Header/Line/Reservation) ----
                                # PO_Number_Format is resolved live from the
                                # template at download time now (see
                                # database._po_number_format_for_header), not
                                # stored here - Document No./No./Source ID stay
                                # blank until then too (see save_grouped).
                                doc_type = (
                                    static.get("Purchase Header", {}).get("Document Type")
                                    or static.get("Purchase Line", {}).get("Document Type")
                                    or "Order"
                                )
                                data["Document Type"] = doc_type

                                ctx = {
                                    "data": data, "filename": filename, "rel": rel,
                                    "fmt_name": fmt_name, "doc_type": doc_type,
                                    "invoice_type": invoice_type,
                                    "group_idx": group_idx, "multi": multi,
                                    "src_path": src_path, "inv_no": inv_no,
                                    "static": static, "tkey": tkey,
                                }
                                # Its own split PDF (several invoices in one
                                # file): the record, status folder and viewer
                                # use that file - the whole of it, so no page
                                # range. `rel` stays the uploaded file's, which
                                # is what links the upload log.
                                if group_idx in split_files:
                                    ctx["filename"] = os.path.basename(split_files[group_idx])
                                    ctx["src_path"] = ctx["split_path"] = split_files[group_idx]
                                    data["_page_start"] = data["_page_end"] = None
                                if group_idx in group_reject:
                                    records.append(_finish_group(ctx, {
                                        "status": "UNSUPPORTED", "is_active": False,
                                        "is_synced": False, "reason": group_reject[group_idx],
                                    }))
                                    continue

                                # Already saved (any batch) - matched by
                                # (Invoice No., vendor/format, Buyer's Order No.)
                                # together, not the PDF's filename and not the
                                # invoice number alone: the same bill/invoice
                                # number must not repeat for the SAME vendor, but
                                # a different vendor (or the same vendor against
                                # a different PO) can legitimately reuse it.
                                # fmt_name stands in for "vendor" here - format
                                # detection is keyed on seller GSTIN, so one
                                # format = one vendor in practice - which matters
                                # most for SERVICE/EXPENSES, whose buyer_order_no
                                # is always forced blank above, so without the
                                # format component their match key would collapse
                                # to InvoiceNo alone and wrongly collide across
                                # vendors.
                                # Given a real tracker row like every other
                                # outcome (not silently skipped with none at
                                # all) so it's visible/counted on the
                                # Dashboard; _move_by_status below relocates the
                                # PDF into the DUPLICATE folder the same way it
                                # does for every other status.
                                #
                                # Exception: if that existing record is currently
                                # Excluded, Pending In SF, New Template, or
                                # Unsupported (database._REPROCESSABLE_STATUSES) -
                                # it never reached a real final outcome - a
                                # deliberate re-upload is treated as a retry, not
                                # a duplicate - its Header/Tracker rows are
                                # updated in place (same Id, not a new-looking
                                # record) and its Line/Reservation rows are
                                # replaced with this run's fresh data, once this
                                # group's own save completes below (see
                                # _save_to_db's post-save reconciliation pass,
                                # database.reprocess_reworkable_header) - so this
                                # run falls through to normal processing here
                                # instead of being parked as DUPLICATE.
                                match_key = (
                                    inv_no,
                                    str(fmt_name or "").strip().lower(),
                                    str(data.get("buyer_order_no") or "").strip().lower(),
                                )
                                # Saved before its template was trained, so it
                                # has no format: re-uploading that same file
                                # must still update it, not add a second record.
                                untrained_key = (inv_no, "", match_key[2])
                                lookup_key = match_key
                                if (match_key not in invoice_map
                                        and (invoice_map.get(untrained_key) or {}).get("reprocessable")
                                        and (invoice_map[untrained_key].get("filename") or "").lower()
                                        == ctx["filename"].lower()):
                                    lookup_key = untrained_key
                                # A PART invoice parked at BUYER ORDER NO DOESN'T
                                # EXIST, uploaded again (usually with the PO typed
                                # into its file name): the saved PO is blank or
                                # doubtful, so it can't match on the PO - match on
                                # Invoice No. + vendor instead, and only to such
                                # a parked record.
                                if lookup_key not in invoice_map and inv_no and invoice_type == "PART":
                                    for key, existing in invoice_map.items():
                                        if (key[0] == inv_no and key[1] == match_key[1]
                                                and existing.get("po_unresolved")
                                                and existing.get("reprocessable")):
                                            lookup_key = key
                                            break
                                # The same invoice in another user's run going now.
                                with JobManager._share_lock:
                                    other = JobManager._inflight.get(match_key)
                                    if not other and inv_no:
                                        JobManager._inflight[match_key] = (job.job_id, _batch_name_for(tkey or ""))
                                if other and other[0] != job.job_id:
                                    verdict = {
                                        "status": "DUPLICATE", "is_active": False,
                                        "is_synced": False,
                                        "reason": f"Invoice {inv_no} already processed in batch {other[1]}",
                                    }
                                    records.append(_finish_group(ctx, verdict))
                                    continue
                                if lookup_key in invoice_map:
                                    existing = invoice_map[lookup_key]
                                    if existing.get("reprocessable") and existing.get("header_id"):
                                        ctx["_reprocess_into_header_id"] = existing["header_id"]
                                        del invoice_map[lookup_key]
                                    else:
                                        # Saved before this run: not this run's copy, so the
                                        # other runs give their own copies the same reason.
                                        if not existing.get("this_run"):
                                            with JobManager._share_lock:
                                                if (JobManager._inflight.get(match_key) or (None,))[0] == job.job_id:
                                                    del JobManager._inflight[match_key]
                                        verdict = {
                                            "status": "DUPLICATE", "is_active": False,
                                            "is_synced": False,
                                            "reason": f"Invoice {inv_no} already processed "
                                                      f"in batch {existing.get('batch')}",
                                        }
                                        records.append(_finish_group(ctx, verdict))
                                        continue

                                # Registered as soon as this invoice_no is
                                # accepted (not deferred to _finish_group) so a
                                # duplicate elsewhere later in this SAME run is
                                # still caught by the check above, even though
                                # PART invoices don't get their final verdict
                                # until the batched Service First call below.
                                if inv_no:
                                    invoice_map[match_key] = {
                                        "batch": _batch_name_for(tkey or ""), "header_id": None, "reprocessable": False,
                                        "this_run": True,
                                    }

                                # A PART invoice with no real "Item" line at all
                                # (only Charge (Item)/freight lines, or nothing)
                                # means the table layout wasn't actually
                                # understood, even though the format matched by
                                # GSTIN - the parts themselves got lost, not
                                # just some field on them. Trusting that as a
                                # genuine (empty) invoice would save a PART
                                # purchase with no parts on it; treated the same
                                # as an unrecognized format instead.
                                # An EXPENSES invoice with no item line at all is
                                # the same situation - per explicit instruction,
                                # parked as NEW TEMPLATE (not UNSUPPORTED) so it
                                # surfaces in the training queue instead of
                                # alongside corrupt/unreadable files, even though
                                # the GSTIN/format itself already matched one
                                # that's already trained.
                                no_real_items = (
                                    invoice_type == "PART"
                                    and not any(
                                        not it.get("_charge") and not it.get("_summary_line")
                                        for it in data.get("items", []))
                                ) or (
                                    invoice_type == "EXPENSES"
                                    and not data.get("items")
                                )
                                # A scanned page whose format DID match an
                                # already-trained one, but whose Vendor Invoice
                                # No. still couldn't be read, isn't a training
                                # gap - the template is already known, so
                                # retraining it wouldn't fix anything. It's this
                                # one scan's own poor OCR quality, the same
                                # class of problem as a corrupt/unreadable PDF -
                                # reject it as UNSUPPORTED (via the same
                                # exception path every other unreadable file
                                # already takes) instead of parking it as a
                                # misleading "needs training".
                                if fmt_name is not None and not inv_no and data.get("_is_scanned"):
                                    raise ValueError(proof.poor_pdf_reason(["Vendor Invoice No."]))
                                # Newer upload convention for SERVICE/EXPENSES
                                # only: the code is typed as the last "_"-segment
                                # of the PDF's own filename instead of
                                # handwritten on the page (see vendor_code.
                                # vendor_code_from_filename). Read before the
                                # template check, so an invoice still waiting for
                                # training shows its code too. PART gets its code
                                # from Service First and is untouched. Typed, not
                                # OCR'd, so it's trusted outright.
                                if invoice_type in ("SERVICE", "EXPENSES"):
                                    filename_vendor_code = vendor_code.vendor_code_from_filename(filename)
                                    if filename_vendor_code:
                                        data["Nav_VendorCode"] = filename_vendor_code
                                        data["Pay_to_Vendor_No"] = filename_vendor_code
                                        data["vendor_code_doubtful"] = False

                                if fmt_name is None or not inv_no or no_real_items:
                                    # Either the format itself is unrecognized,
                                    # no Vendor Invoice No. could be read off
                                    # this PDF at all, or (PART only) no real
                                    # item line was found - none of these leave
                                    # anything trustworthy to hand to Service
                                    # First or to generate a real Document No.
                                    # from. Park it as NEW TEMPLATE instead of
                                    # guessing; new_format=True below still
                                    # triggers the same New_Format training-copy
                                    # as the per-item "SF doesn't know this
                                    # part" case.
                                    reason = (
                                        "Unrecognized invoice format — needs training"
                                        if fmt_name is None else
                                        "Vendor Invoice No. not extracted — needs training"
                                        if not inv_no else
                                        "No line item could be read from this Expenses invoice — needs training"
                                        if invoice_type == "EXPENSES" else
                                        "No item line found on a PART invoice — needs training"
                                    )
                                    verdict = {"status": "NEW TEMPLATE", "is_active": False,
                                               "is_synced": False, "new_format": True,
                                               "reason": reason}
                                    records.append(_finish_group(ctx, verdict))
                                elif invoice_type in ("SERVICE", "EXPENSES"):
                                    # SERVICE/EXPENSES invoices never carry a
                                    # Buyer Order No. and have no Service First /
                                    # reservation concept — skip the SF calls and
                                    # the PO-driven verdict logic. Service First
                                    # is never called for either, so the NAV
                                    # vendor code has no automatic source either
                                    # — it's hand-written onto the scanned PDF
                                    # instead (see anchor_extract.py's "Vendor
                                    # Code" field) and parks the invoice in its
                                    # own manual-entry workflow (Vendor Code
                                    # Entry) when absent, same idea as a missing
                                    # Buyer Order No. on a PART invoice - but folded
                                    # into the ordinary DATA MISMATCH status
                                    # (no separate "NAV VENDOR CODE DOESN'T
                                    # EXIST" status) so it's counted/listed
                                    # alongside every other DATA MISMATCH
                                    # invoice rather than its own bucket. The
                                    # Vendor Code Entry menu itself still finds
                                    # it the same as before — see
                                    # database.invoices_vendor_code_missing,
                                    # which now matches on the blank vendor code
                                    # column directly instead of this status
                                    # name.
                                    # A garbled handwritten reading (see
                                    # vendor_code.py) is filled in with its best
                                    # guess but flagged doubtful - park it in the
                                    # same review queue as a genuinely missing
                                    # code so a user can confirm it, same as a
                                    # doubtful SPRPUR PO does for PART.

                                    # EXPENSES has no genuine separate Ship-to
                                    # party at all - a recurring account bill
                                    # (telecom, electricity, ...) is always
                                    # billed AND "shipped" to the same one
                                    # consumer, with no physical goods shipment
                                    # to a different site - unlike PART/SERVICE,
                                    # which still keep anchor_extract.py's own
                                    # read whenever a layout genuinely has one.
                                    # Overridden unconditionally (not just when
                                    # blank) because these layouts' own stray
                                    # "Consignee"-labelled text almost always
                                    # anchors onto something else entirely by
                                    # mistake (unrelated section headings/labels
                                    # elsewhere on the page - e.g. Airtel's own
                                    # "Registered, Account, Account No" and
                                    # TANGEDCO's own "Distribution Habibula
                                    # Road, rvie Connection Number" instead of a
                                    # real Ship-to Address), never a genuine
                                    # second party - trusting that misread text
                                    # over the already-correct Buyer fields
                                    # would only make it worse, not better.
                                    #
                                    # GSTIN/State are deliberately NOT included
                                    # here - both are read by their own, far more
                                    # reliable mechanisms (GSTIN by its fixed,
                                    # validated 15-character shape; State mostly
                                    # derived straight from that GSTIN, or from a
                                    # cleanly labelled "State:" row) rather than
                                    # the same fragile free-text grid-position
                                    # reading Name/Address/City are - Airtel's
                                    # own Consignee GSTIN already reads correctly
                                    # on its own (33AABCP8005C2ZZ), and blindly
                                    # mirroring Buyer GSTIN here (blank, on a
                                    # layout where only the CONSIGNEE position
                                    # happens to carry it) would silently wipe
                                    # out an already-correct value instead of
                                    # fixing a wrong one.
                                    if invoice_type == "EXPENSES":
                                        _fill_missing_address(
                                            data, config_store.load_config().get("company_addresses"))
                                        data["consignee_name"] = data.get("buyer_name", "")
                                        data["consignee_address1"] = data.get("buyer_address1", "")
                                        data["consignee_address2"] = data.get("buyer_address2", "")
                                        data["consignee_city"] = data.get("buyer_city", "")
                                        data["Ship_to_Post_Code"] = data.get("buyer_pincode", "")
                                        # "Location GST Reg. No." (the ONLY
                                        # column mapped to buyer_gstin - see
                                        # excel_export.load_mapping) is this
                                        # same single consumer's own GSTIN, same
                                        # idea as Name/Address above - but an
                                        # EMPTY-only fallback, not an
                                        # unconditional mirror like those: unlike
                                        # Name/Address, buyer_gstin's own
                                        # anchor_extract.py read is sometimes
                                        # already correct on its own (just not on
                                        # THIS layout, where only the CONSIGNEE
                                        # position happens to carry it) - filling
                                        # it only when genuinely blank can never
                                        # wipe out an already-right value.
                                        if not str(data.get("buyer_gstin") or "").strip():
                                            data["buyer_gstin"] = data.get("consignee_gstin", "")

                                    # EXPENSES (split off SERVICE - see
                                    # database.INVOICE_TYPE_VALUES) has no fixed
                                    # template value for Purchase Line "No." at
                                    # all, unlike SERVICE: its GL Code must be
                                    # hand-written on the page instead (see
                                    # gl_code.py). One code for the whole
                                    # invoice applies to EVERY item; a code
                                    # count matching the item count (more than
                                    # one item) applies them positionally, item
                                    # 1 -> code 1 and so on; any other count
                                    # (ambiguous - can't tell which code belongs
                                    # to which item), or no code at all, parks
                                    # the invoice at its own "G/L CODE DOESN'T
                                    # EXIST" status instead of processing it -
                                    # reprocessable (see
                                    # database._REPROCESSABLE_STATUSES), since
                                    # the fix is a corrected scan re-uploaded,
                                    # same idea as a missing Buyer Order No. on
                                    # a PART invoice but its own dedicated
                                    # status rather than folded into DATA
                                    # MISMATCH, since a re-upload (not a web
                                    # form) is how this one gets fixed.
                                    gl_code_verdict = None
                                    if invoice_type == "EXPENSES":
                                        gl_codes = data.get("_gl_codes") or (
                                            file_gl_codes if len(file_gl_codes) == 1 else [])
                                        # An empty items list already routed to
                                        # NEW TEMPLATE via no_real_items above -
                                        # items is never empty here.
                                        items = data.get("items") or []
                                        if not gl_codes:
                                            gl_code_verdict = {
                                                "status": "G/L CODE DOESN'T EXIST",
                                                "is_active": False, "is_synced": False,
                                                "reason": "No GL Code found on this Expenses "
                                                          f"invoice — {len(items)} line "
                                                          "item(s) each need a GL Code.",
                                            }
                                        elif len(gl_codes) == 1:
                                            for it in items:
                                                it["_gl_code"] = gl_codes[0]
                                        elif len(gl_codes) == len(items):
                                            for it, code in zip(items, gl_codes):
                                                it["_gl_code"] = code
                                        else:
                                            gl_code_verdict = {
                                                "status": "G/L CODE DOESN'T EXIST",
                                                "is_active": False, "is_synced": False,
                                                "reason": "GL Code count doesn't match the line "
                                                          f"items — found {len(gl_codes)} GL "
                                                          f"Code(s) for {len(items)} line item(s).",
                                            }

                                    # A code written by hand must be certain; a
                                    # doubtful one is not saved, so nobody takes
                                    # the guess for the real code.
                                    unclear_code = bool(data.get("Nav_VendorCode")) and not filename_vendor_code and (
                                        data.get("vendor_code_doubtful")
                                        or (data.get("_is_scanned") and not proof.read_twice(
                                            data["Nav_VendorCode"], ocr_result.get("Pages"))))
                                    if unclear_code:
                                        data["Nav_VendorCode"] = data["Pay_to_Vendor_No"] = ""

                                    if gl_code_verdict:
                                        verdict = gl_code_verdict
                                    elif unclear_code:
                                        verdict = {"status": "UNSUPPORTED",
                                                   "is_active": False, "is_synced": False,
                                                   "reason": proof.poor_pdf_reason(["Vendor Code"])}
                                    elif not str(data.get("Nav_VendorCode") or "").strip():
                                        # Per explicit instruction: a trained
                                        # SERVICE/EXPENSES invoice without a Nav
                                        # Vendor Code is UNSUPPORTED, not NEW
                                        # TEMPLATE - training cannot supply the
                                        # code, so it is not copied into
                                        # New_Format either. It keeps its own
                                        # record, so Vendor Code Entry (see
                                        # database.invoices_vendor_code_missing)
                                        # or a re-upload with the code in the
                                        # file name completes it.
                                        verdict = {"status": "UNSUPPORTED",
                                                   "is_active": False, "is_synced": False,
                                                   "reason": vendor_code.MISSING_REASON}
                                    else:
                                        verdict = {"status": "READY TO LOAD", "is_active": True, "is_synced": False}
                                    records.append(_finish_group(ctx, verdict))
                                else:
                                    # Don't call Service First per invoice -
                                    # queue it for the one batched lookup after
                                    # every file in this run has been extracted.
                                    pending.append(ctx)

                            # Split into one PDF per invoice: the file as
                            # uploaded is kept in ORIGINAL_UPLOADS.
                            if split_files:
                                from backend.db import config_store
                                config_store.move_pdf_to_original_uploads(src_path)

                    except Exception as exc:  # noqa: BLE001 - report, keep going

                        traceback.print_exc()

                        moved_to = ""
                        out_of_memory = _out_of_memory(exc)
                        if out_of_memory:
                            # The SERVER ran out of memory, not a bad PDF: the
                            # file stays waiting in Input (never Unsupported)
                            # and is read again on the next Start.
                            exc = RuntimeError(
                                "The server ran out of memory while reading this file - it is "
                                "left waiting in Input; press Start again to read it.")
                        if job.mode == "process" and not out_of_memory:
                            # The file couldn't even be read (corrupt/unsupported
                            # PDF/image) — move it out of Input so it doesn't
                            # keep clogging the INITIATED queue and get retried
                            # forever on every future run.
                            try:
                                from backend.db import config_store
                                moved_to = config_store.move_pdf_to_status(
                                    filename, "UNSUPPORTED", src_path=src_path
                                )
                                if moved_to:
                                    config_store.save_unsupported_reason(filename, exc)
                            except Exception:  # noqa: BLE001 - file move is best-effort
                                traceback.print_exc()

                        # No Purchase_Header ever gets created for a file that
                        # fails this early (unlike NEW TEMPLATE/UNSUPPORTED
                        # verdicts reached further down, which do) - "rel" is
                        # what _reset_moved_files needs to find and reset this
                        # file's upload-log entry, since there's no linked
                        # tracker row for usp_GetInitiatedFiles to recognise as
                        # reprocessable otherwise (see that method's docstring).
                        try:
                            rel = os.path.relpath(src_path, job.source_folder).replace("\\", "/")
                        except Exception:  # noqa: BLE001
                            rel = None

                        records = [{
                            "file": filename,
                            "rel": rel,
                            "status": "error",
                            "error": str(exc),
                            "moved_to": moved_to,
                        }]

                    # (Progress is ticked when a file's EXTRACTION finishes - see
                    # _extract_stream - not here, so it reflects the parallel work.)
                    with job._lock:
                        for record in records:
                            job.results.append(record)

                # ---- Batched Service First lookup ---------------------------
                # One GetSparePurchaseItem call and one GetHSNDetails call for
                # every PART invoice queued above, instead of that pair once
                # per invoice - a 43-file run used to mean 80+ HTTP round trips,
                # each blocking on Service First's own response time.
                if job.mode == "process":
                    with job._lock:
                        job.current_file = ""
                        job.stage = "Syncing"
                    job.set_sync_progress(5)
                if job.mode == "process" and pending:
                    try:
                        spare_map, hsn_map = service_api.fetch_sf_batch(
                            ctx["data"] for ctx in pending
                        )
                    except Exception:  # noqa: BLE001 - best-effort, same as any single SF call failing
                        traceback.print_exc()
                        spare_map, hsn_map = {}, {}
                    job.set_sync_progress(35)
                    for n_done, ctx in enumerate(pending, start=1):
                        try:
                            verdict = service_api.apply_sf_batch(ctx["data"], spare_map, hsn_map)
                            rec = _finish_group(ctx, verdict)
                        except Exception as exc:  # noqa: BLE001 - report, keep going
                            traceback.print_exc()
                            rec = {"file": ctx["filename"], "status": "error", "error": str(exc)}
                        with job._lock:
                            job.results.append(rec)
                        job.set_sync_progress(35 + 30 * n_done / len(pending))

                # This template's batch is saved now, before the next
                # template starts (see _save_to_db / _move_by_status).
                if job.mode == "process":
                    with job._lock:
                        job.stage = "Saving batch" + (f" ({group_key})" if group_key else "")
                    job.set_sync_progress(70)
                    with JobManager._save_lock:
                        self._save_to_db(job)
                    # The batch is shown to the user only once the whole
                    # template is done, never part of it.
                    with job._lock:
                        names = {r.get("batch") for r in job.results if r.get("_saved") and r.get("batch")}
                        if chunk_no == last_chunk.get(group_key):
                            job.unfinished_batches -= names
                            job.batches_saved += 1
                        else:
                            job.unfinished_batches |= names - job.finished_batches
                        if chunk_no == last_chunk.get(group_key):
                            job.finished_batches |= names
                    self._move_by_status(job)

            # Commit the learned model once, only after a full training run.
            if job.mode == "train":
                fmt_model.save()

                # Archive the trained PDFs: move each file that was actually
                # learned/merged from New_Format to the Trained_format folder
                # (format_model.learn() now always returns a format - even a
                # layout-only one when no seller GSTIN/name is readable - so
                # every file in a training run is archived, not just some).
                if job.trained_folder:
                    for r in job.results:
                        if r.get("status") != "success" or not r.get("format"):
                            continue
                        moved = self._move(
                            os.path.join(job.source_folder, r["file"]),
                            job.trained_folder,
                        )
                        r["moved_to"] = moved

            # After a processing run, save the rows into the database as a
            # named batch. The Excel is generated on demand at download time.
            if job.mode == "process":
                with job._lock:
                    job.stage = "Processing"
                job.set_sync_progress(88)
                with JobManager._save_lock:
                    self._reset_moved_files(job)
                    self._resync_pending(job)
                    self._expire_stale_unresolved(job)
                job.set_sync_progress(95)

            with job._lock:
                # The final step (Service First sync + DB save) is done.
                job.processed = job.total
                job.prep_progress = 100
                job.sync_progress = 100
                job.status = "completed"
                job.finished_at = datetime.now()
                job.current_file = ""
                job.stage = ""

        except Exception as exc:  # noqa: BLE001 - fatal job error

            traceback.print_exc()

            with job._lock:
                job.status = "failed"
                job.finished_at = datetime.now()
                job.error = str(exc)

        finally:
            if job.mode == "process":
                self._release(job)

    def _release(self, job):
        """A finished run gives its files back. Its invoices stay known to
        the runs still going (they loaded the saved invoices before this run
        saved its own) until no run is going."""
        with JobManager._share_lock:
            for path in [p for p, j in JobManager._claims.items() if j == job.job_id]:
                del JobManager._claims[path]
            for path in [p for p, j in JobManager._path_jobs.items() if j is job]:
                del JobManager._path_jobs[path]
            if not self._running_process_jobs():
                JobManager._inflight.clear()

    # -- file ordering -----------------------------------------------------

    @staticmethod
    def _file_size(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    @staticmethod
    def _classify_files(job, source_files):
        """{path: 0 original / 1 scanned / 2 photo} for every file, filling the
        "preparing" piece (15 -> 50%) as it goes. A born-digital PDF is told
        apart from a scan in milliseconds; only files without a text layer are
        rendered, a few at a time.
        Sample: JobManager._classify_files(job, files)"""
        from concurrent.futures import ThreadPoolExecutor
        engine = OCREngine()
        job.set_prep(15, "Preparing (sorting files: original, scanned, photo)")
        kinds = {}
        total = max(1, len(source_files))
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for done, (path, kind) in enumerate(
                    zip(source_files, pool.map(engine.classify_file, source_files)), start=1
                ):
                    kinds[path] = kind
                    if done % 5 == 0 or done == total:
                        job.set_prep(15 + 35 * done / total)
        except Exception:  # noqa: BLE001 - ordering is cosmetic; never fail the run
            traceback.print_exc()
            kinds = {p: kinds.get(p, 0) for p in source_files}
        return kinds

    # -- parallel extraction -----------------------------------------------

    # Fewer files than this and spinning up worker processes (each loads its
    # own PaddleOCR, a few seconds) costs more than it saves.
    PARALLEL_MIN_FILES = 2

    CHUNK_SIZE = 60

    @staticmethod
    def _chunk_size():
        """Files of one template processed and saved together: config.json's
        "chunk_size", default 60.
        Sample: JobManager._chunk_size() -> 60"""
        try:
            from backend.db import config_store
            size = int(config_store.load_config().get("chunk_size") or JobManager.CHUNK_SIZE)
        except Exception:  # noqa: BLE001
            size = JobManager.CHUNK_SIZE
        return max(1, size)

    @staticmethod
    def _worker_count(file_count):
        """How many extraction processes to use for `file_count` files:
        config.json's "parallel_workers" (1 = extract sequentially in this
        process), default one per CPU core (max 8) so every core is busy.
        Sample: JobManager._worker_count(100) -> 8"""
        if file_count < JobManager.PARALLEL_MIN_FILES:
            return 1
        return max(1, min(JobManager._configured_workers(), file_count))

    @staticmethod
    def _configured_workers():
        """config.json's "parallel_workers", default one per CPU core (max 8).
        The shared pool is always this size, whatever one run's file count:
        users' runs share it (see _fair_share).
        Sample: JobManager._configured_workers() -> 5"""
        try:
            from backend.db import config_store
            configured = config_store.load_config().get("parallel_workers")
        except Exception:  # noqa: BLE001
            configured = None
        try:
            workers = int(configured) if configured not in (None, "") else None
        except (TypeError, ValueError):
            workers = None
        if workers is None:
            workers = min(8, max(1, os.cpu_count() or 2))
        # PIIPS shares its server with other applications (live: 4 apps on
        # one machine), so its readers stay inside a memory budget: config
        # "piips_memory_gb", else 30% of the server's RAM. One reader needs
        # up to ~2 GB on a scan. 20 readers ran out of memory on UAT
        # (2026-12-17) and every scan then failed.
        workers = min(workers, max(1, int(JobManager._memory_budget_gb() // JobManager.READER_MEMORY_GB)))
        # Never more than MAX_READERS, whatever config.json says.
        return max(1, min(workers, JobManager.MAX_READERS))

    @staticmethod
    def _configured_threads(workers):
        """OCR threads per reader: config.json's "ocr_threads" (set on the
        Performance Settings menu), else the cores shared out between the
        readers - never more than MAX_OCR_THREADS.
        Sample: JobManager._configured_threads(2) -> 4"""
        try:
            from backend.db import config_store
            configured = config_store.load_config().get("ocr_threads")
            threads = int(configured) if configured not in (None, "") else None
        except Exception:  # noqa: BLE001
            threads = None
        if threads is None:
            threads = (os.cpu_count() or 2) // max(1, workers)
        return max(1, min(threads, JobManager.MAX_OCR_THREADS))

    @classmethod
    def close_idle_pool(cls):
        """Close the readers if no run is using them (their memory goes back
        to the server); the next run starts them again. True if closed."""
        with cls._pool_lock:
            pool = cls._pool if (cls._pool is not None and cls._pool_users == 0) else None
            if pool is not None:
                cls._pool = None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        return pool is not None

    @classmethod
    def pool_info(cls):
        """The readers running now: {"readers", "threads", "in_use"} or None.
        Sample: JobManager.pool_info() -> {"readers": 2, "threads": 4, "in_use": False}"""
        with cls._pool_lock:
            if cls._pool is None:
                return None
            pool = cls._pool
            info = {"readers": cls._pool_workers, "threads": cls._pool_threads,
                    "in_use": cls._pool_users > 0}
        # Memory the readers hold now (it is freed when they are rebuilt).
        rss = 0
        try:
            import psutil
            for proc in list((getattr(pool, "_processes", None) or {}).values()):
                try:
                    rss += psutil.Process(proc.pid).memory_info().rss
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        info["ram_gb"] = round(rss / 1024 ** 3, 2)
        return info

    READER_MEMORY_GB = 2          # one reader on a scanned bill (measured peak ~1.7 GB)
    MAX_READERS = 5               # hard ceiling on readers (config can only lower it)
    MAX_OCR_THREADS = 5           # hard ceiling on OCR threads per reader
    FREE_MEMORY_FLOOR_GB = 3      # free RAM needed to start one more reader (1 reader + 1 GB)
    IDLE_RELEASE_SECONDS = 600    # readers closed after this long with no run
    _last_used = 0.0

    @staticmethod
    def _memory_budget_gb():
        """GB of RAM PIIPS's readers may use: config "piips_memory_gb", else
        30% of the server's RAM. Sample: JobManager._memory_budget_gb() -> 4.7"""
        try:
            from backend.db import config_store
            configured = config_store.load_config().get("piips_memory_gb")
            if configured not in (None, ""):
                return max(float(configured), JobManager.READER_MEMORY_GB)
        except Exception:  # noqa: BLE001
            pass
        try:
            import psutil
            return 0.3 * psutil.virtual_memory().total / 1024 ** 3
        except Exception:  # noqa: BLE001 - no psutil: room for 2 readers
            return 2 * JobManager.READER_MEMORY_GB

    @staticmethod
    def _memory_free_for_reader():
        """True when the server has room for one more reader without taking
        memory the other applications on it are using."""
        try:
            import psutil
            return psutil.virtual_memory().available / 1024 ** 3 >= JobManager.FREE_MEMORY_FLOOR_GB
        except Exception:  # noqa: BLE001
            return True

    @classmethod
    def _release_idle_pool(cls):
        """Background check: after IDLE_RELEASE_SECONDS with no run, close the
        readers so their memory goes back to the server's other applications.
        The next run starts them again (~30 s)."""
        while True:
            time.sleep(60)
            try:
                with cls._pool_lock:
                    idle = (cls._pool is not None and cls._pool_users == 0 and cls._last_used
                            and time.time() - cls._last_used > cls.IDLE_RELEASE_SECONDS)
                    pool = cls._pool if idle else None
                    if idle:
                        cls._pool = None
                if pool is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
                    print("Readers closed after 10 minutes without a run - memory released")
            except Exception:  # noqa: BLE001 - best-effort
                traceback.print_exc()

    # The worker processes are created once and kept alive between runs: each
    # one loads its own PaddleOCR + imports the whole extraction stack, which
    # takes ~30 s - paid per run it would cost more than parallelism saves on
    # a batch of born-digital PDFs (a few hundred ms each). app.py warms the
    # pool at service start (warm_pool) so the first Start click is fast too.
    _pool = None
    _pool_workers = 0
    _pool_threads = 0
    _pool_lock = threading.Lock()
    _progress_queue = None      # workers -> main: (path, percent) per-file progress
    _path_jobs = {}             # file path -> the run it belongs to
    _pool_users = 0             # runs extracting with the pool right now
    _demand = {}                # job_id -> (files still needing a worker, started at)

    @classmethod
    def _fair_share(cls, job_id):
        """Workers this run may keep busy now (caller holds _pool_lock). The
        workers are split evenly between the runs going; what a run cannot
        use (it has fewer files left) goes to the others. 20 workers, runs
        of 100 and 3 files -> 17 and 3; two runs of 100 -> 10 and 10."""
        left = cls._pool_workers or 1
        runs = sorted(cls._demand.items(), key=lambda kv: (kv[1][0], kv[1][1]))
        share = {}
        while runs:
            even = left // len(runs)
            need, _at = runs[0][1]
            if need <= even:
                share[runs[0][0]] = need
                left -= need
                runs.pop(0)
                continue
            # The rest each get an even part; a remainder goes to the
            # earliest started.
            runs.sort(key=lambda kv: kv[1][1])
            for n, (jid, _v) in enumerate(runs):
                share[jid] = even + (1 if n < left - even * len(runs) else 0)
            break
        return max(1, share.get(job_id, 1))
    _inproc_lock = threading.Lock()

    @classmethod
    def _drain_progress(cls, queue):
        """Feed the workers' per-file progress messages into the running job."""
        while True:
            try:
                msg = queue.get()
            except Exception:  # noqa: BLE001 - queue closed
                return
            path, pct = msg[0], msg[1]
            job = cls._path_jobs.get(path)
            if job is not None:
                job.set_file_progress(path, pct, msg[2] if len(msg) > 2 else None)

    @classmethod
    def _get_pool(cls, workers):
        """The shared extraction pool with `workers` processes (created on
        first use, rebuilt when the configured size changes)."""
        with cls._pool_lock:
            # Another run is using the pool: share it as it is.
            if cls._pool is not None and cls._pool_users > 0:
                return cls._pool
            # Settings saved on the Performance Settings menu take effect
            # here, at the next run - no restart needed.
            threads = cls._configured_threads(workers)
            if cls._pool is not None and (cls._pool_workers != workers or cls._pool_threads != threads):
                cls._pool.shutdown(wait=False, cancel_futures=True)
                cls._pool = None
            if cls._pool is None:
                ctx = multiprocessing.get_context("spawn")
                cls._progress_queue = ctx.Queue()
                threading.Thread(
                    target=cls._drain_progress, args=(cls._progress_queue,), daemon=True
                ).start()
                cls._pool = ProcessPoolExecutor(
                    max_workers=workers,
                    mp_context=ctx,
                    initializer=extract_worker.init_worker,
                    initargs=(threads, cls._progress_queue),
                )
                cls._pool_workers = workers
                cls._pool_threads = threads
                if not getattr(cls, "_release_thread", None):
                    cls._release_thread = threading.Thread(target=cls._release_idle_pool, daemon=True)
                    cls._release_thread.start()
            cls._last_used = time.time()
            return cls._pool

    @classmethod
    def _discard_pool(cls, pool):
        """Forget a pool that died (BrokenProcessPool) so the next run builds
        a fresh one."""
        with cls._pool_lock:
            if cls._pool is pool:
                cls._pool = None
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass

    @classmethod
    def warm_pool(cls):
        """Start the extraction workers and have each one load its OCR engine
        now, in the background, so the first run doesn't pay for it.
        Sample: job_manager.warm_pool()"""
        try:
            workers = cls._configured_workers()
            if workers <= 1:
                return
            pool = cls._get_pool(workers)
            for _ in range(workers):
                pool.submit(extract_worker.warm)
        except Exception:  # noqa: BLE001 - warming is best-effort
            traceback.print_exc()

    def _extract_stream(self, job, source_files, allow_fn):
        """Yield (path, ocr_result_or_exception) for every file, IN ORDER,
        extracting several files at once in worker processes.

        Order matters downstream (the first of two identical invoices wins
        the duplicate check), so results are consumed in submission order
        while the workers race ahead. Progress is ticked the moment each
        file's extraction completes - in whatever order - so the bar shows
        the real parallel progress. If the pool can't start or dies, the
        remaining files are extracted sequentially in this process instead.
        Sample: for path, res in JobManager()._extract_stream(job, files, lambda p: False): ..."""

        with JobManager._share_lock:
            for path in source_files:
                JobManager._path_jobs[path] = job

        def extraction_started():
            # Preparation is over the moment files are handed to workers.
            with job._lock:
                job.stage = "Extracting"
            job.set_prep(100)

        def tick(path):
            job.finish_file(path)
            with job._lock:
                job.processed += 1
                job.current_file = os.path.basename(path)

        engine = []

        def extract_here(path):
            # Runs of several users side by side: one OCR reading at a time
            # in this process.
            with JobManager._inproc_lock:
                if not engine:
                    engine.append(OCREngine())
                return engine[0].read_pdf(
                    path, allow_scanned=allow_fn(path),
                    progress=lambda f, p=path: job.set_file_progress(p, int(f * 100), engine[0].page_pos),
                )

        workers = self._worker_count(len(source_files))
        pool = None
        if workers > 1 or JobManager._pool is not None:
            try:
                # A few files use the workers already running, if there are any.
                pool = self._get_pool(self._configured_workers()) if workers > 1 else JobManager._pool
            except Exception:  # noqa: BLE001 - fall back to one process
                traceback.print_exc()
                pool = None
        if pool is not None:
            with JobManager._pool_lock:
                JobManager._pool_users += 1

        if pool is None:
            extraction_started()
            for path in source_files:
                try:
                    result = extract_here(path)
                except Exception as exc:  # noqa: BLE001 - reported per file
                    result = exc
                tick(path)
                yield path, result
            return

        futures = []
        try:
            # Hand files to the workers in the SAME order the progress bar draws
            # them: original PDFs first (they finish in milliseconds), then
            # scanned, then photographed, smallest first inside each group -
            # so a few slow scans never make the quick originals queue behind
            # them. (train mode has no such ordering: file order.) Results are
            # still consumed in file order below.
            wanted = set(source_files)
            submit_order = [p for p in job.file_order if p in wanted] or list(source_files)
            by_path = {}
            next_up = [0]
            pool_gone = [False]

            # Users process side by side on the same workers. A run hands
            # out only its share of them at a time (workers / runs going),
            # so a run of 3 files started during a run of 100 gets the next
            # free workers instead of waiting behind all 100.
            def top_up():
                busy = sum(1 for f in by_path.values() if not f.done())
                with JobManager._pool_lock:
                    # How many files this run still needs workers for.
                    JobManager._demand[job.job_id] = (busy + len(submit_order) - next_up[0], job.started_at)
                    share = JobManager._fair_share(job.job_id)
                while next_up[0] < len(submit_order) and busy < share and not pool_gone[0]:
                    # Other applications share this server: one more bill is
                    # started only while it has memory to spare. One bill is
                    # always allowed, so a run never stops altogether.
                    if busy > 0 and not JobManager._memory_free_for_reader():
                        break
                    path = submit_order[next_up[0]]
                    try:
                        fut = pool.submit(extract_worker.extract_one, path, allow_fn(path))
                    except (RuntimeError, BrokenProcessPool):
                        # The workers are gone (the service is stopping, or a
                        # worker died): this file is read here instead - a
                        # file never fails because of the workers.
                        pool_gone[0] = True
                        break
                    next_up[0] += 1
                    fut.add_done_callback(lambda _f, p=path: tick(p))
                    by_path[path] = fut
                    futures.append(fut)
                    busy += 1

            top_up()
            extraction_started()

            broken = False
            for path in source_files:
                result = None
                if not broken:
                    try:
                        while path not in by_path or not by_path[path].done():
                            top_up()
                            if path not in by_path and pool_gone[0]:
                                raise BrokenProcessPool("the workers are gone")
                            running = [f for f in by_path.values() if not f.done()]
                            if running:
                                wait(running, timeout=1, return_when=FIRST_COMPLETED)
                        top_up()
                        kind, payload = by_path[path].result()
                        result = payload if kind == "ok" else RuntimeError(payload)
                    except (BrokenProcessPool, CancelledError):
                        broken = True
                        traceback.print_exc()
                        self._discard_pool(pool)
                    except Exception as exc:  # noqa: BLE001
                        result = exc
                if broken:
                    # A worker died: finish the rest here rather than fail
                    # the run (a file never handed to a worker is ticked
                    # here; the others by their futures' own callbacks).
                    try:
                        result = extract_here(path)
                    except Exception as exc:  # noqa: BLE001
                        result = exc
                    if path not in by_path:
                        tick(path)
                yield path, result
        finally:
            # The pool stays alive for the next run; only work that was never
            # started (an aborted run) is dropped.
            for fut in futures:
                fut.cancel()
            with JobManager._pool_lock:
                JobManager._pool_users -= 1
                JobManager._demand.pop(job.job_id, None)
                JobManager._last_used = time.time()

    @staticmethod
    def _move(src_path, dest_folder):
        """Move a file into dest_folder, overwriting a same-named target."""

        if not dest_folder:
            return ""

        os.makedirs(dest_folder, exist_ok=True)

        dest = os.path.join(dest_folder, os.path.basename(src_path))

        if os.path.abspath(src_path) == os.path.abspath(dest):
            return dest

        if os.path.exists(dest):
            os.remove(dest)

        shutil.move(src_path, dest)
        return dest

    @staticmethod
    def _copy(src_path, dest_folder):
        """Copy a file into dest_folder, overwriting a same-named target."""

        if not dest_folder or not src_path:
            return ""

        os.makedirs(dest_folder, exist_ok=True)

        dest = os.path.join(dest_folder, os.path.basename(src_path))

        if os.path.abspath(src_path) == os.path.abspath(dest):
            return dest

        shutil.copy2(src_path, dest)
        return dest

    @staticmethod
    def _save_to_db(job):
        """Save each sheet's rows (mapped + static) into the DB tables.
        Best-effort: a DB/connection failure does not fail the run. Splits
        this run's matched invoices by their own "batch" (see
        _finish_group, which assigns one batch per Template) and saves each
        group separately through _save_batch_to_db, so a single Start run
        spanning several Templates creates one batch per Template instead
        of lumping everything into whichever batch name the run started
        with."""
        try:
            from backend.db import config_store
            if not (config_store.load_config().get("db_connection") or "").strip():
                return

            from backend.services import excel_export
            from backend.db import database

            # A run saves one template's batch at a time: only what was not
            # saved by an earlier call of this same run.
            matched = [
                r for r in job.results
                if r.get("status") == "success" and r.get("data") and not r.get("_saved")
            ]
            if not matched:
                return
            for r in matched:
                r["_saved"] = True

            batch_groups = {}
            for r in matched:
                batch_groups.setdefault(r.get("batch") or job.batch_name, []).append(r)

            for batch_name, batch_matched in batch_groups.items():
                JobManager._save_batch_to_db(job, batch_name, batch_matched, excel_export, database)

        except Exception:  # noqa: BLE001 - DB save is best-effort
            traceback.print_exc()

    @staticmethod
    def _save_batch_to_db(job, batch_name, matched, excel_export, database):
        """Save one batch's worth of already-matched invoices - the per-
        batch body of _save_to_db, split out so one Start run can save
        several batches (one per Template) instead of always exactly one."""
        try:
            invoices = [r["data"] for r in matched]
            grouped = excel_export.build_rows_grouped(invoices)

            # Purchase tracker: one row per header. InitiatedBy comes from
            # whoever uploaded each file (resolved from the input-file log by
            # relative path); StartedBy/At is who clicked Start; status is
            # 'processed'. `initiators` is aligned with `matched` (== groups).
            rels = [r.get("rel") or r.get("file") for r in matched]
            init_map = database.get_initiators(rels)
            initiators = [
                init_map.get(rel, {"id": None, "at": None}) for rel in rels
            ]
            tracker = {
                "started_by": job.started_by,
                "started_at": job.started_at.isoformat() if job.started_at else None,
                "status": "EXTRACTED",
                "initiators": initiators,
                "rels": rels,
                # Per-invoice Service First verdict (aligned with `matched`).
                "statuses": [r.get("_status", "EXTRACTED") for r in matched],
                "isactives": [r.get("_isactive", True) for r in matched],
                # IsSynced = the part was received in Service First (reservation).
                "synced": [bool(r.get("_synced")) for r in matched],
                "buyer_orders": [(r.get("data") or {}).get("buyer_order_no") for r in matched],
                "jsons": [r.get("output") for r in matched],
                # File name and matched format/template, stored on the tracker.
                "filenames": [r.get("file") for r in matched],
                "formats": [r.get("format") for r in matched],
                "invoice_types": [r.get("_invoice_type") for r in matched],
                # Which of the source PDF's own physical pages this invoice
                # came from (see ocr_engine.py's _merge_group /
                # invoice_schema.py's _page_start/_page_end) - so the PDF
                # viewer/download shows this invoice's whole span, not just
                # a single (possibly wrong) page.
                "page_starts": [(r.get("data") or {}).get("_page_start") for r in matched],
                "page_ends": [(r.get("data") or {}).get("_page_end") for r in matched],
            }

            # Final data-completeness gate, checked for every invoice except
            # BUYER ORDER NO DOESN'T EXIST (that one has its own manual-entry
            # workflow — Buyer Order Entry — and can't have real Reservation
            # Entry data without a PO to look up in SF in the first place),
            # NEW TEMPLATE (unrecognized format — nothing to check until
            # it's trained), DUPLICATE (already-processed invoice,
            # parked purely for visibility - its own data completeness is
            # irrelevant, the real copy elsewhere is what matters), and G/L
            # CODE DOESN'T EXIST (EXPENSES only - its own GL-Code-specific
            # check already ran above and is final; every item's "No." is
            # deliberately left blank for this status, same reason BUYER
            # ORDER NO DOESN'T EXIST is excluded here - without this
            # exclusion this generic gate would immediately reclassify it
            # as NEW TEMPLATE/DATA MISMATCH on that same blank "No.",
            # masking the real GL-Code-specific reason with a generic one).
            # A SERVICE invoice with a missing/doubtful NAV vendor code is
            # NOT excluded here (it's set to the ordinary DATA MISMATCH
            # status above, not its own status) - it still DOES park
            # correctly, because missing_required_fields() checks that
            # field specifically for SERVICE and keeps it non-"READY TO
            # LOAD" below; its manual-entry workflow is still Vendor Code
            # Entry (database.invoices_vendor_code_missing), just found by
            # the blank column now instead of a dedicated status name:
            #   - all mandatory Header/Line/Reservation fields filled ->
            #     READY TO LOAD, unless Service First's own answer failed a
            #     check (DATA MISMATCH verdict on a PART invoice), which is
            #     final; a PENDING IN SF verdict is only provisional.
            #   - a mandatory field whose source is the PDF itself (not
            #     Service First/System/Template) is missing on a born-
            #     digital page -> NEW TEMPLATE, not DATA MISMATCH: the
            #     extraction/template failed to read something the PDF
            #     should have stated outright (e.g. Quantity, Direct Unit
            #     Cost, Line Amount), which is a training gap, not a
            #     one-off data problem - copied into New_Format the same
            #     way an unrecognized format is. On a scanned/OCR'd page
            #     (data["_is_scanned"]) this same gap stays DATA MISMATCH
            #     instead: the format itself already matched a trained one,
            #     so a blank field here is far more likely this one
            #     document's own numbers being misread by OCR than a
            #     genuine template problem retraining could ever fix - EXCEPT
            #     for SCANNED_CRITICAL_PDF_FIELDS, still routed to NEW
            #     TEMPLATE even when scanned (see its own comment above).
            #   - otherwise anything missing -> DATA MISMATCH, with exactly
            #     which field(s) - excluding one whose only possible source
            #     is an unset Template value (see excel_export._is_none_
            #     source): nothing was ever configured to fill it, so its
            #     absence isn't a real data problem.
            field_mapping = excel_export.load_mapping()
            for i, group in enumerate(grouped["groups"]):
                if tracker["statuses"][i] in (
                    "BUYER ORDER NO DOESN'T EXIST", "NEW TEMPLATE", "DUPLICATE",
                    "G/L CODE DOESN'T EXIST", "UNSUPPORTED",
                ):
                    continue
                # InvoiceNo is a mandatory column but lives outside the
                # sheet-mapped header row (it's stored separately — see
                # save_grouped/usp_SaveInvoiceBatch), so check it alongside.
                header_for_check = dict(group["header"])
                header_for_check["InvoiceNo"] = group.get("invoice_no", "")
                missing = excel_export.missing_required_fields(
                    header_for_check, group["lines"], group["reservations"], field_mapping,
                    invoice_type=matched[i].get("_invoice_type"),
                )
                missing_names = sorted({m["field"] for m in missing})
                pdf_missing = sorted({m["field"] for m in missing if m["source"] == "PDF"})
                is_scanned = bool((matched[i].get("data") or {}).get("_is_scanned"))
                if pdf_missing and (
                    not is_scanned
                    or any(f in SCANNED_CRITICAL_PDF_FIELDS for f in pdf_missing)
                ):
                    tracker["statuses"][i] = "NEW TEMPLATE"
                    tracker["isactives"][i] = False
                    matched[i]["reason"] = (
                        "PDF-sourced field(s) missing — needs training: " + ", ".join(pdf_missing)
                    )
                    rel = matched[i].get("rel") or matched[i].get("file")
                    src = (os.path.join(job.source_folder, rel.replace("/", os.sep))
                           if rel else None)
                    if src and job.unknown_folder:
                        try:
                            JobManager._copy(src, job.unknown_folder)
                            if job.mirror_folder:
                                JobManager._copy(src, job.mirror_folder)
                        except Exception:  # noqa: BLE001 - best-effort
                            traceback.print_exc()
                elif missing and matched[i].get("_invoice_type") in ("SERVICE", "EXPENSES"):
                    # Per the same instruction that moved the Nav Vendor
                    # Code gap above to NEW TEMPLATE: a SERVICE/EXPENSES
                    # invoice never parks at DATA MISMATCH - any missing
                    # required field(s) go here too, not just that one case.
                    # new_format isn't set here (this isn't a format-
                    # recognition gap, same reasoning as the Nav Vendor Code
                    # case), but the file is still staged into New_Format so
                    # it's not stranded without a retry path.
                    tracker["statuses"][i] = "NEW TEMPLATE"
                    tracker["isactives"][i] = False
                    if not matched[i].get("reason"):
                        matched[i]["reason"] = "Missing required field(s): " + ", ".join(missing_names)
                    rel = matched[i].get("rel") or matched[i].get("file")
                    src = (os.path.join(job.source_folder, rel.replace("/", os.sep))
                           if rel else None)
                    if src and job.unknown_folder:
                        try:
                            JobManager._copy(src, job.unknown_folder)
                            if job.mirror_folder:
                                JobManager._copy(src, job.mirror_folder)
                        except Exception:  # noqa: BLE001 - best-effort
                            traceback.print_exc()
                elif missing:
                    tracker["statuses"][i] = "DATA MISMATCH"
                    tracker["isactives"][i] = False
                    # Keep a more specific reason Service First already gave
                    # (e.g. "the pdf is a new format", "Nav item No not
                    # mapped in SF") instead of clobbering it with the
                    # generic field list — it already explains this same
                    # gap and is more actionable. Only fall back to the
                    # generic message when nothing more specific was set.
                    if not matched[i].get("reason"):
                        matched[i]["reason"] = "Missing required field(s): " + ", ".join(missing_names)
                elif (matched[i].get("_invoice_type") not in ("SERVICE", "EXPENSES")
                        and tracker["statuses"][i] == "DATA MISMATCH"):
                    # Every field is filled, but Service First's own answer
                    # is wrong for this invoice (see service_api.
                    # evaluate_invoice) - keep its verdict and its reason.
                    tracker["isactives"][i] = False
                else:
                    tracker["statuses"][i] = "READY TO LOAD"
                    tracker["isactives"][i] = True
                    matched[i]["reason"] = ""
                # _move_by_status (which runs after this) files PDFs by
                # r["_status"], set from the original SF verdict before this
                # gate ran — keep it in sync so the file lands in the same
                # folder the DB says it's in.
                matched[i]["_status"] = tracker["statuses"][i]

            result = database.save_grouped(grouped, batch_name, tracker) or {}
            for k, v in result.items():
                job.db_saved[k] = job.db_saved.get(k, 0) + v

            # Invoices that matched an Excluded/Pending In SF record (see the
            # main loop's duplicate check) were just inserted above as
            # ordinary fresh rows, same as every other invoice in this
            # batch - now merge each one back onto its existing header/
            # tracker in place (same Id) and drop the temporary insert.
            for r in matched:
                existing_id = r.get("_reprocess_into_header_id")
                if not existing_id:
                    continue
                inv_no = (r.get("data") or {}).get("invoice_no", "")
                if not inv_no:
                    continue
                try:
                    cur = database.get_connection().cursor()
                    cur.execute(
                        "SELECT TOP 1 h.Id FROM dbo.tbl_Purchase_Header h "
                        "JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = h.Id "
                        "WHERE pt.BatchName = ? AND h.InvoiceNo = ? ORDER BY h.Id DESC",
                        batch_name, inv_no,
                    )
                    row = cur.fetchone()
                    cur.connection.close()
                    if row:
                        old_status = "UNSUPPORTED"
                        old_file = database.unsupported_file_of(existing_id)
                        if not old_file:
                            old_status = "BUYER ORDER NO DOESN'T EXIST"
                            old_file = database.unsupported_file_of(existing_id, old_status)
                        if (database.reprocess_reworkable_header(existing_id, row[0])
                                and old_file and old_file != r.get("file")):
                            # Uploaded again under a new name (the vendor
                            # code or the PO added to it): the old copy is
                            # settled and must not stay listed under its
                            # old status.
                            from backend.db import config_store
                            old_path = os.path.join(
                                config_store.status_folder(old_status, create=True), old_file)
                            if os.path.isfile(old_path):
                                config_store.move_pdf_to_status(
                                    old_file, "MANUALLY UPDATED", src_path=old_path)
                except Exception:  # noqa: BLE001 - best-effort
                    traceback.print_exc()

            # Audit trail: who uploaded / processed each invoice, and the
            # automatic Buyer Order No / NAV vendor code, all against whoever
            # pressed Start (see database.log_processed_batch).
            database.log_processed_batch(
                batch_name, job.started_by,
                job.started_at.replace(microsecond=0) if job.started_at else None)

        except Exception:  # noqa: BLE001 - DB save is best-effort
            traceback.print_exc()

    @staticmethod
    def _resync_pending(job):
        """Re-attempt Service First for records still pending in SF (from this
        or earlier runs); promote any whose part is now available."""
        try:
            from backend.db import config_store
            if not (config_store.load_config().get("db_connection") or "").strip():
                return
            from backend.db import database
            result = database.resync_pending(batch_name=job.batch_name, user_id=job.started_by)
            if result.get("promoted"):
                print(f"Re-synced {result['promoted']} pending record(s)")
            with job._lock:
                for reason in result.get("errors", []):
                    job.errors.append({"file": "(re-sync)", "invoice_no": "", "reason": reason})
        except Exception:  # noqa: BLE001 - best-effort
            traceback.print_exc()

    @staticmethod
    def _expire_stale_unresolved(job):
        """Park any Data Mismatch/Excluded/New Template/Buyer Order No
        Doesn't Exist invoice left unresolved past database.
        STALE_STATUS_EXPIRY_DAYS as Manually Updated - permanently; it
        stops counting toward batch status and can never be reprocessed
        again (see database.expire_stale_unresolved).
        Also moves each expired PDF into the Manually Updated folder - the
        DB-only UPDATE doesn't touch the filesystem itself, and these files
        come from earlier runs, not this job's own results (see
        _move_by_status). Unsupported gets the same treatment by filesystem
        age instead (config_store.expire_stale_files), since it never gets
        a database row at all - a pure exception + file move (see the main
        loop's UNSUPPORTED handling above)."""
        try:
            from backend.db import config_store
            if not (config_store.load_config().get("db_connection") or "").strip():
                return
            from backend.db import database
            filenames = database.expire_stale_unresolved()
            if filenames:
                print(f"Expired {len(filenames)} stale record(s) to Manually Updated")
                # The DB status change above already committed per row - a
                # file-move failure here (locked/open file, one already
                # moved/renamed by hand, a permission issue, ...) must never
                # abort the loop and strand every file AFTER it in its old
                # folder despite its status already correctly saying
                # Manually Updated. One failure is logged and skipped.
                moved = 0
                for fname in filenames:
                    try:
                        dest = config_store.move_pdf_to_status(fname, "MANUALLY UPDATED")
                        if dest:
                            moved += 1
                        else:
                            print(f"Could not locate '{fname}' on disk to move to Manually Updated")
                    except Exception:  # noqa: BLE001 - one bad file must not stop the rest
                        traceback.print_exc()
                if moved != len(filenames):
                    print(f"Moved {moved}/{len(filenames)} expired file(s) to Manually Updated "
                          f"({len(filenames) - moved} left in their current folder - see above)")

            unsupported = config_store.expire_stale_files(
                "UNSUPPORTED", database.STALE_STATUS_EXPIRY_DAYS, "MANUALLY UPDATED"
            )
            if unsupported:
                print(f"Expired {len(unsupported)} stale Unsupported file(s) to Manually Updated")
        except Exception:  # noqa: BLE001 - best-effort
            traceback.print_exc()

    @staticmethod
    def _move_by_status(job):
        """Move each processed PDF from Input into the folder named after its
        tracker status (a sibling of Input under the Folder Path), so files are
        organised by outcome (Ready to Load / pending in SF / ...)."""
        try:
            from backend.db import config_store
            from backend.db import database
            config_store.ensure_status_folders(database.STATUS_VALUES)
            for r in job.results:
                if r.get("status") != "success" or not r.get("data") or r.get("_moved"):
                    continue
                r["_moved"] = True
                status = r.get("_status") or "EXTRACTED"
                rel = r.get("rel") or r.get("file")
                src = os.path.join(job.source_folder, rel.replace("/", os.sep)) if rel else None
                if r.get("split_path"):
                    src = r["split_path"]      # one invoice of a split file
                moved = config_store.move_pdf_to_status(r.get("file"), status, src_path=src)
                if moved and status == "UNSUPPORTED" and r.get("reason"):
                    config_store.save_unsupported_reason(r.get("file"), r["reason"])
        except Exception:  # noqa: BLE001 - best-effort file organisation
            traceback.print_exc()

    @staticmethod
    def _split_pdf(job, src_path, filename, group_data):
        """One PDF per invoice of a multi-invoice file: its own pages plus its
        duplicate copies and e-Way Bill pages (data["_attach_pages"]), named
        <Invoice No.><original name>. Written to a folder of this run's own
        (not Input, so a failed run never leaves them to be read as new
        uploads); _move_by_status moves each to its status folder.
        Returns {group index: path}; {} when the file can't be split (not a
        PDF, or no page list), so it is handled as one file as before.
        Sample: _split_pdf(job, "D:/.../bills.pdf", "bills.pdf", group_data)"""
        if not str(src_path).lower().endswith(".pdf"):
            return {}
        if not all(d.get("_attach_pages") for d in group_data):
            return {}
        import fitz  # pymupdf
        import tempfile
        out_dir = getattr(job, "_split_dir", None)
        if not out_dir:
            out_dir = job._split_dir = tempfile.mkdtemp(prefix=f"piips_split_{job.job_id}_")
        paths, used = {}, set()
        try:
            with fitz.open(src_path) as src:
                for idx, data in enumerate(group_data):
                    no = re.sub(r'[\\/:*?"<>|\s]+', "-", str(data.get("invoice_no") or "").strip()).strip("-.")
                    name = f"{no or f'Invoice{idx + 1}'}{filename}"
                    while name.lower() in used:
                        name = f"{os.path.splitext(name)[0]}-{idx + 1}{os.path.splitext(name)[1]}"
                    used.add(name.lower())
                    part = fitz.open()
                    for page_no in sorted(set(data["_attach_pages"])):
                        if 1 <= page_no <= src.page_count:
                            part.insert_pdf(src, from_page=page_no - 1, to_page=page_no - 1)
                    path = os.path.join(out_dir, name)
                    part.save(path)
                    part.close()
                    paths[idx] = path
        except Exception:  # noqa: BLE001 - can't split: handled as one file, as before
            traceback.print_exc()
            return {}
        return paths

    @staticmethod
    def _unproven_fields(job, src_path, group_data, ocr_result, vendor_history):
        """Fields of a scanned file that could not be proven (see proof.py)."""
        from backend.db import config_store
        invoice_type = template_store.invoice_type_for_path(job.source_folder, src_path)
        # This location's own GST No. (the customer side), from its template.
        static = template_store.static_for_path(job.source_folder, src_path)[0] or {}
        location_gstin = str((static.get("Purchase Header") or {}).get("Location GST Reg. No.") or "")
        doubtful = []
        def name_key(name):
            return re.sub(r"[^A-Z0-9]", "", str(name or "").upper())
        for data in group_data:
            data["_location_gstin"] = location_gstin
            # Check 4 of proof.vendor_registered_signs: this vendor (by name)
            # had a GST No. on its earlier bills.
            name = name_key(data.get("seller_name"))
            data["_registered_before"] = bool(name) and any(
                name in {name_key(n) for n in (v.get("name") or {})}
                for g, v in (vendor_history or {}).items() if g)
            for field in proof.unproven(
                    data, ocr_result.get("Pages"), invoice_type,
                    vendor_history.get(data.get("seller_gstin") or "")):
                if field not in doubtful:
                    doubtful.append(field)
        return doubtful

    @staticmethod
    def _reset_moved_files(job):
        """A file that fails outright - corrupt/unreadable, or a scanned/
        photocopied PDF this template didn't yet allow - gets moved to
        UNSUPPORTED ("error") with no Purchase_Header row ever created for
        it, so tbl_InputFile_Log's own StatusID is the only thing marking it
        done. Reset it to 0 so any user can upload the same PDF again once
        the issue's fixed (e.g. the template's "Allow scanned/photocopied
        PDFs" is turned on) - without this, usp_GetInitiatedFiles has no
        linked tracker row to recognise as reprocessable and would otherwise
        call the exact same file "already initiated" forever."""
        try:
            from backend.db import config_store
            if not (config_store.load_config().get("db_connection") or "").strip():
                return
            from backend.db import database
            rels = [
                r.get("rel") for r in job.results
                if r.get("status") in ("unknown", "error") and r.get("rel")
            ]
            if rels:
                database.reset_input_files(rels)
        except Exception:  # noqa: BLE001 - best-effort
            traceback.print_exc()


# Shared singleton used by the API layer
job_manager = JobManager()
