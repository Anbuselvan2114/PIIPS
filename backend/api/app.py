from typing import List, Literal, Optional

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
import os
import re
import shutil
import threading
import traceback
import uuid
from datetime import datetime
from urllib.parse import quote

from backend.db import config_store
from backend.api import security
from backend.services.processor import job_manager
from backend.reading.format_model import FormatModel

ACCEPTED_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")

# Statuses File Explorer's retry tabs are allowed to list/retry from. Kept
# deliberately separate from database.STATUS_VALUES (which also has e.g.
# LOADED/POSTED/COMPLETED) - the two new endpoints below must never accept
# an arbitrary status string, or a client could yank an already-posted
# invoice's PDF back into Input for reprocessing.
_RETRY_STATUS_FOLDERS = ("UNSUPPORTED", "PENDING IN SF", "DELETED")

# The interactive API docs / OpenAPI schema are switched off: they publish
# every route (including the admin ones) to anyone who can reach the site.
app = FastAPI(
    title="Precision Intelligent Invoice Processing Suite",
    version="2.4",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# Explicit origin allow-list: the local Vite dev server, plus the real
# live (piips.precisionit.co.in:8010) and uat (10.0.1.210:8080)
# deployments. allow_credentials is deliberately False: nothing in
# api.js's fetch() calls ever sends credentials cross-origin (no
# `credentials: "include"` anywhere - auth here is just a user_id in the
# request body/query, not a cookie/session), so allow_origins=["*"] +
# allow_credentials=True was a spec-disallowed combination protecting
# nothing.
# Token authentication + role/menu authorisation for every /api route (see
# security.py). Added BEFORE CORS so CORS stays outermost and answers
# preflights / decorates 401-403 responses itself.
app.add_middleware(security.AuthMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173", "http://localhost:3000",
        "https://piips.precisionit.co.in:8010",
        "http://10.0.1.210:8080",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


from backend.paths import PROJECT_ROOT
BASE_DIR = PROJECT_ROOT  # project top folder (config.json, format_model.json, frontend/)


@app.on_event("startup")
def _bootstrap_menu_storage():
    """Create the menu tables/types/procedures and migrate any legacy JSON
    (columns.json / mapping.json / templates.json) into them, once. Best
    effort: a DB that isn't configured/reachable never blocks startup."""
    import traceback
    try:
        from backend.db import config_store
        # Decrypt any legacy DPAPI-protected connection string in
        # config.json back to plain text (db_connection is human-readable
        # now - see config_store.save_config).
        config_store.ensure_secret_plaintext()

        from backend.db import database
        if (config_store.load_config().get("db_connection") or "").strip():
            database.migrate_menu_json(BASE_DIR)
            database.migrate_template_invoice_type()
            database.migrate_line_type_to_template()
            database.init_mail_settings_table()
            database.ensure_default_super_admin()
            database.ensure_default_viewer()
            database.migrate_buy_from_city_mapping()
    except Exception:  # noqa: BLE001 - never block startup on DB issues
        traceback.print_exc()


@app.on_event("startup")
def _ensure_database_schema():
    """Every service start: check the database structure and add whatever is
    missing (tables, columns, procedures, types, status rows) - never
    deleting or changing saved data. See database.ensure_full_schema."""
    import traceback
    try:
        if not (config_store.load_config().get("db_connection") or "").strip():
            return
        from backend.db import database
        added = database.ensure_full_schema()
        parts = [f"{len(v)} {k}" for k, v in added.items() if v]
        if parts:
            print(f"[startup] database: added missing {', '.join(parts)}: "
                  f"{[x for v in added.values() for x in v][:30]}", flush=True)
    except Exception:  # noqa: BLE001 - never block startup on a DB problem
        traceback.print_exc()


@app.on_event("startup")
def _ensure_folder_structure():
    """Every service start: re-create any part of the working-folder
    structure (Folder Path, Input/Output with every template's subfolders,
    New_Format, Trained_format, ALL_INVOICES and the status folders) that is
    missing - e.g. deleted by hand on local, UAT or live."""
    import traceback
    try:
        keys, statuses = [], []
        try:
            from backend.db import database
            from backend.db import template_store
            keys = list(template_store.load().get("Static_Values") or {})
            statuses = list(database.STATUS_VALUES)
        except Exception:  # noqa: BLE001 - no DB yet: still create the basics
            pass
        # status folders used outside STATUS_VALUES (vendor-code check, batch delete)
        statuses += ["NAV VENDOR CODE DOESN'T EXIST", "DELETED"]
        created = config_store.ensure_structure(keys, statuses)
        if created:
            print(f"[startup] re-created {len(created)} missing folder(s) under the Folder Path", flush=True)
    except Exception:  # noqa: BLE001 - never block startup on a folder problem
        traceback.print_exc()


@app.on_event("startup")
def _warm_extraction_pool():
    """Start the parallel-extraction worker processes in the background so
    the first Start click isn't slowed by their ~30 s OCR-engine load."""
    threading.Thread(target=job_manager.warm_pool, daemon=True).start()


@app.on_event("startup")
def _run_part_description_migration():
    """Kicks off _run_part_description_migration_impl() in the background
    (see its own docstring) - a startup event handler blocks the app from
    ever becoming ready to serve requests until every handler returns, and
    on a real live database this can mean re-OCRing a real number of PDFs
    (each easily 10-40s for a scanned one) - left synchronous, a slow host-
    level startup timeout could kill the process before it ever finishes,
    over and over, without ever reaching the point where it marks itself
    done (see _warm_extraction_pool just above for the same reasoning)."""
    threading.Thread(target=_run_part_description_migration_impl, daemon=True).start()


def _run_part_description_migration_impl():
    """One-time data-quality migration, NOT a general cleanup: older
    ocr_engine.py extraction bugs (now fixed - see EXCLUDE_KW's hsn/sac,
    way bill, net amount, bank name, beneficiary, account no, ifsc code,
    branch, continued, contd, computer generated invoice, rounded off
    entries) saved corrupted text straight into tbl_Purchase_Line's own
    [Description] for invoices processed before those fixes existed - which
    then surfaces as a wrong/junk suggestion on the Part Description
    Mapping screen (Part_Description_Update_Items -> PdfDescriptions).
    Runs ONCE ever, guarded by config.json's part_description_migration_done
    (set only after a run actually completes with a real, non-ambiguous
    signal - see the "inconclusive" comment below): re-OCRs, with today's
    fixed extraction, ONLY the PDFs currently backing a row this screen
    itself would show right now (never a blanket table scan, and never an
    invoice the screen doesn't currently flag), and overwrites ONLY the
    [Description] column of the specific tbl_Purchase_Line row(s) that
    PDF's own re-extraction positionally matches (see
    database.fix_purchase_line_descriptions) - no other column, table,
    invoice, or tracker status is touched. Best-effort per PDF: one
    failure is logged and skipped, never aborts the rest of the run or
    blocks startup."""
    import traceback
    try:
        cfg = config_store.load_config()
        if cfg.get("part_description_migration_done"):
            return
        if not (cfg.get("db_connection") or "").strip():
            return  # DB not configured yet - nothing to migrate

        from backend.db import database

        order_nos = database.buyer_order_nos_for_status("DATA MISMATCH")
        if not order_nos:
            # Nothing at DATA MISMATCH at all - determined entirely from
            # our own DB, no dependency on Service First being reachable,
            # so this is a safe, unambiguous "done".
            config_store.save_config({"part_description_migration_done": True})
            return

        # The EXACT same screen logic (order_nos -> SF mismatch records ->
        # drop-if-already-resolved) - reused as-is (not reimplemented) so
        # the candidate set is always byte-for-byte what a user would
        # currently see on the Part Description Mapping screen.
        items = part_description_update_items().get("items") or []
        if not items:
            # Ambiguous: could genuinely mean "every PO is already
            # resolved", or Service First being unreachable right now
            # (get_specification_mismatch_records swallows its own errors
            # and returns [] either way). Don't mark done on a guess - a
            # transient SF outage at the one moment this fires must not
            # look like "nothing to fix" forever. Retried on next startup.
            return

        candidates = {}
        for item in items:
            po = item.get("PurchaseOrderNo")
            for inv in item.get("PdfInvoices") or []:
                fname = inv.get("FileName")
                if po and fname:
                    candidates[(po, fname)] = True

        from backend.reading.ocr_engine import OCREngine
        from backend.reading.invoice_schema import build_invoice_json

        ocr = OCREngine()
        from backend.db import template_store
        input_folder = (config_store.folders(create=False) or {}).get("input", "")
        fixed_lines = 0
        fixed_invoices = 0
        for po, fname in candidates:
            try:
                header_id = database.purchase_header_id_for_invoice(po, fname, "DATA MISMATCH")
                if not header_id:
                    continue
                path = config_store.find_pdf(fname)
                if not path:
                    continue
                # Allow-scanned is now this file's own template's setting
                # (tbl_Template.AllowScannedPdfs), not a blanket per-type one.
                entry, _key = template_store.static_for_path(input_folder, path)
                allow_scanned = bool(entry.get("AllowScannedPdfs"))
                ocr_result = ocr.read_pdf(path, allow_scanned=allow_scanned)
                invoice_groups = ocr_result.get("Invoices") or [ocr_result]
                data = build_invoice_json(invoice_groups[0], path)
                n = database.fix_purchase_line_descriptions(header_id, data.get("items") or [])
                if n:
                    fixed_lines += n
                    fixed_invoices += 1
            except Exception:  # noqa: BLE001 - one bad PDF must not stop the rest
                traceback.print_exc()
                continue

        config_store.save_config({"part_description_migration_done": True})
        print(
            f"[part-description-migration] Corrected {fixed_lines} Purchase "
            f"Line description(s) across {fixed_invoices} invoice(s) "
            f"({len(candidates)} candidate(s) examined). Will not run again."
        )
    except Exception:  # noqa: BLE001 - never block startup
        traceback.print_exc()


@app.on_event("startup")
def _run_line_description_continuation_fix_migration():
    """Kicks off _run_line_description_continuation_fix_migration_impl() in
    the background - same reasoning as _run_part_description_migration's own
    wrapper just above (a startup event handler blocks the app from ever
    becoming ready until every handler returns; this one re-OCRs a real
    number of PDFs and calls Service First per invoice on a real live
    database, easily long enough for a host-level startup timeout to kill
    the process before it ever finishes and marks itself done)."""
    threading.Thread(target=_run_line_description_continuation_fix_migration_impl, daemon=True).start()


def _run_line_description_continuation_fix_migration_impl():
    """One-time data-quality migration, NOT a general cleanup: a table
    layout where each item prints its serial + full values on one row with
    a plain spec line right below it (e.g. "1 MOTHERBOARD ... 9,800.00" /
    "HP 280 PRO G6 MICROTOWER PC RCTO") had that spec line wrongly
    reassigned to the NEXT item's Description instead of staying on the
    item it's printed under - fixed in ocr_engine.py, but every invoice
    processed before that fix already has the wrong text saved in
    tbl_Purchase_Line. Runs ONCE ever, guarded by config.json's
    line_description_continuation_fix_done: re-OCRs, with today's fixed
    extraction, every PDF currently at DATA MISMATCH or PENDING IN SF
    (database.data_mismatch_headers - never a blanket table scan; PENDING IN
    SF is included too since an invoice parked there for an unrelated reason
    - Service First just hasn't received the part yet - can still be
    carrying the same bad Description from before the fix existed), and for
    any whose freshly re-extracted Description(s) differ from what's stored
    AND whose item count is unchanged (a different item count means today's
    fix also changed WHICH rows exist, not just their text - too different
    to positionally match, skipped rather than guessed at), overwrites just
    those Description(s) (database.fix_purchase_line_descriptions - PDF-
    sourced data only) and re-validates the invoice (Service First for PART,
    the same mandatory-field gate a NAV vendor code correction uses for
    SERVICE), rebuilding only its Reservation Entry rows and status/IsActive
    (database.revalidate_header_after_description_fix - Service First-
    sourced data only) so it moves to whatever status is now actually
    correct - which may still be DATA MISMATCH or PENDING IN SF, just for a
    different, genuine reason. Never touches BatchName, [No.], or
    [Entry No.] - those stay exactly as already assigned. Best-effort per
    PDF: one failure is logged and skipped, never aborts the rest of the
    run or blocks startup."""
    import traceback
    try:
        cfg = config_store.load_config()
        if cfg.get("line_description_continuation_fix_done"):
            return
        if not (cfg.get("db_connection") or "").strip():
            return  # DB not configured yet - nothing to migrate

        from backend.db import database

        candidates = database.data_mismatch_headers(("DATA MISMATCH", "PENDING IN SF"))
        if not candidates:
            # Nothing at either status at all - determined entirely from
            # our own DB, a safe, unambiguous "done".
            config_store.save_config({"line_description_continuation_fix_done": True})
            return

        from backend.reading.ocr_engine import OCREngine

        ocr = OCREngine()
        output_folder = (config_store.folders(create=False) or {}).get("output", "")
        fixed_lines = 0
        fixed_invoices = 0
        for c in candidates:
            try:
                res = database.reextract_and_fix_description(c, ocr=ocr, output_folder=output_folder)
                if res:
                    fixed_lines += res["lines_changed"]
                    fixed_invoices += 1
            except Exception:  # noqa: BLE001 - one bad PDF must not stop the rest
                traceback.print_exc()
                continue

        config_store.save_config({"line_description_continuation_fix_done": True})
        print(
            f"[line-description-continuation-fix-migration] Corrected {fixed_lines} Purchase "
            f"Line description(s) across {fixed_invoices} invoice(s) "
            f"({len(candidates)} DATA MISMATCH/PENDING IN SF invoice(s) examined). Will not run again."
        )
    except Exception:  # noqa: BLE001 - never block startup
        traceback.print_exc()


@app.get("/health")
def health():
    return {"status": "Healthy"}


@app.get("/api/version")
def version():
    """The running app's version - shown in the sidebar footer so the
    version string only ever needs to change in one place (app.py's own
    FastAPI `version=`)."""
    return {"version": app.version}


# ==========================================================================
# Configuration API
# ==========================================================================

class ConfigModel(BaseModel):
    folder_path: str
    sf_api_url: Optional[str] = None
    user_id: Optional[int] = None


def _public_config(cfg):
    """Config safe to send to the browser: never expose the connection
    string (it carries the DB password) or the token-signing secret. Report
    only whether a connection is set."""
    public = {k: v for k, v in cfg.items() if k not in ("db_connection", "auth_secret")}
    public["db_configured"] = bool((cfg.get("db_connection") or "").strip())
    return public


@app.get("/api/config/history")
def config_history(kind: Optional[str] = None, user_id: Optional[int] = None):
    """Super Admin only: who/when changed Folder/API/Database Configuration.
    `kind` optionally narrows to one of FOLDER_CONFIG_CHANGED/
    API_CONFIG_CHANGED/DB_CONFIG_CHANGED - each config screen's own History
    button passes its own kind."""
    _require_developer(user_id)
    from backend.db import database
    try:
        return {"events": database.get_config_history(kind)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/config")
def get_config():
    return _public_config(config_store.load_config())


class ScannedPdfsModel(BaseModel):
    enabled: bool
    user_id: Optional[int] = None


@app.post("/api/config/scanned-pdfs")
def set_scanned_pdfs(payload: ScannedPdfsModel):
    """Super Admin toggle: whether a scanned/photocopied invoice from a
    brand-new, not-yet-trained vendor (training/New_Format - no template
    exists yet to carry its own setting) gets OCR-extracted instead of
    rejected outright. Once a vendor IS trained, its own template's
    "Allow scanned/photocopied PDFs" checkbox (Template screen) takes over
    instead - see config_store.DEFAULT_CONFIG's own comment for the full
    rationale."""
    _require_developer(payload.user_id)
    config_store.save_config({"allow_scanned_pdfs_new_vendor": bool(payload.enabled)})
    return {"ok": True, "allow_scanned_pdfs_new_vendor": bool(payload.enabled)}


def _writable(path):
    """Probe real write access by creating and removing a temp file."""
    probe = os.path.join(path, f".piips_write_test_{os.getpid()}.tmp")
    try:
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _is_network_path(path):
    """True for a UNC path (\\\\server\\share) or a drive letter mapped to a
    network share (DRIVE_REMOTE) — i.e. not on the server machine itself."""
    if path.startswith("\\\\") or path.startswith("//"):
        return True
    drive = os.path.splitdrive(path)[0]
    if len(drive) == 2 and drive[1] == ":":
        try:
            import ctypes
            DRIVE_REMOTE = 4
            return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == DRIVE_REMOTE
        except Exception:  # noqa: BLE001 - if we can't tell, don't block
            return False
    return False


def _validate_dir(path, label, must_be_local=False):
    """
    Validate a folder path and return it, or raise HTTPException(400) with a
    clear message. Distinguishes: missing value, network-not-allowed,
    non-existent (ask the user to create it), not-a-folder, and
    exists-but-no-access (permission denied).
    """

    path = (path or "").strip()

    if not path:
        raise HTTPException(status_code=400, detail=f"{label} is required.")

    is_network = _is_network_path(path)

    if must_be_local and is_network:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label} must be a folder on the server machine, not a "
                f"network path: {path}"
            ),
        )

    if not os.path.exists(path):
        where = " on the server machine" if must_be_local else \
                " (check the network share, mapping and spelling)"
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label} does not exist: {path}. Please create the folder"
                f"{where} and try again."
            ),
        )

    if not os.path.isdir(path):
        raise HTTPException(
            status_code=400,
            detail=f"{label} is not a folder: {path}",
        )

    if not os.access(path, os.R_OK):
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label} exists but access is denied — you do not have "
                f"read permission: {path}. Grant the service/app account "
                f"access and try again."
            ),
        )

    if not _writable(path):
        raise HTTPException(
            status_code=400,
            detail=(
                f"{label} exists but access is denied — you do not have "
                f"write permission: {path}. Grant the service/app account "
                f"write access and try again."
            ),
        )

    return path


@app.post("/api/config")
def update_config(payload: ConfigModel):

    # The Folder Path must be on the server machine (not a UNC/network share
    # or a network-mapped drive), exist, and be writable; Input, New_Format
    # and the template subfolders are created inside it.
    folder_path = _validate_dir(payload.folder_path, "Folder Path", must_be_local=True)

    old_folder_path = (config_store.load_config().get("folder_path") or "").strip()

    updates = {"folder_path": folder_path}
    if payload.sf_api_url is not None:
        updates["sf_api_url"] = payload.sf_api_url.strip()
    config = config_store.save_config(updates)

    # Logged on every save, even one that re-enters the same value - a
    # Super Admin re-confirming the current setting is itself worth a
    # History entry, same as Database Configuration's own save (which has
    # never guarded on "did it actually change" either).
    from backend.db import database
    database.log_event(
        "FOLDER_CONFIG_CHANGED", entity="CONFIG", user_id=payload.user_id,
        detail=f"Folder Path: '{old_folder_path or '(none)'}' -> '{folder_path}'")

    # Create Input / New_Format (and Trained_format) under the Folder Path.
    folders = config_store.folders(create=True)

    # Create a subfolder for every defined template under BOTH Input
    # (<Input>/<entity>/<name>, where uploads land) and Output (where the
    # generated JSON is written, mirroring the same structure).
    from backend.db import template_store
    input_base = folders.get("input", "")
    output_base = folders.get("output", "")
    created_templates = []
    for key in (template_store.load().get("Static_Values") or {}):
        entity, invoice_type, name = key.split("\\", 2)
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        for root in (input_base, output_base):
            if root:
                try:
                    os.makedirs(os.path.join(root, entity, invoice_type, *parts), exist_ok=True)
                except OSError:
                    pass
        created_templates.append(key)

    result = _public_config(config)
    result["folders"] = folders
    result["templates_created"] = created_templates

    return result


# ==========================================================================
# API Configuration  (Service First / NAV backend URL)
# ==========================================================================

class ApiConfigModel(BaseModel):
    sf_api_url: Optional[str] = ""
    user_id: Optional[int] = None


@app.get("/api/api-config")
def get_api_config():
    return {"sf_api_url": config_store.load_config().get("sf_api_url") or ""}


@app.post("/api/api-config")
def save_api_config(payload: ApiConfigModel):
    url = (payload.sf_api_url or "").strip()
    old_url = (config_store.load_config().get("sf_api_url") or "").strip()
    config_store.save_config({"sf_api_url": url})
    # Logged on every save, even one that re-enters the same value - same
    # reasoning as Folder Configuration's own save just above.
    from backend.db import database
    database.log_event(
        "API_CONFIG_CHANGED", entity="CONFIG", user_id=payload.user_id,
        detail=f"Service First API URL: '{old_url or '(none)'}' -> '{url or '(none)'}'")
    return {"sf_api_url": url}


# ==========================================================================
# Database Configuration API  (Developer only)
# ==========================================================================
# Lets a Developer point the app at a SQL Server / change credentials from
# the UI. The connection string is stored encrypted at rest (config_store)
# and the password is never sent back to the browser. Access is enforced
# server-side by looking up the acting user's role (the app has no session
# layer, so the caller passes their user_id).

class DbConfigModel(BaseModel):
    user_id: Optional[int] = None
    server: str
    database: str
    auth: str = "sql"                     # "sql" | "windows"
    username: Optional[str] = ""
    password: Optional[str] = None        # blank/None = keep existing password


_LIVE_HOST = "piips.precisionit.co.in"


def _require_not_live(request: Request):
    """Raise 403 if this call is coming from the live site
    (piips.precisionit.co.in) - same Origin/Referer sniff _base_url uses to
    tell deployments apart, since all three (local/uat/live) run the exact
    same code with no server-side environment flag. Batch delete is held
    back on live for now; uat and local are unaffected."""
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if _LIVE_HOST in origin:
        raise HTTPException(status_code=403, detail="Batch delete isn't enabled on live yet.")


def _require_developer(user_id):
    """Raise 403 unless user_id is an active Super Admin. Requires a working DB
    (users live there); the very first connection is still bootstrapped via
    config.json."""
    from backend.db import database
    try:
        info = database.get_user_role(user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not info or not info["active"] or (info["role"] or "").lower() != "super admin":
        raise HTTPException(status_code=403, detail="Super Admin access required.")


def _require_developer_or_viewer(user_id):
    """Raise 403 unless user_id is an active Super Admin OR Viewer. For a
    handful of endpoints that are otherwise Super Admin only (batch History)
    but are themselves purely read-only, so Viewer's own read-only role is
    exactly what's needed to use them - no different from any other screen
    Viewer can already see."""
    from backend.db import database
    try:
        info = database.get_user_role(user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not info or not info["active"] or (info["role"] or "").lower() not in ("super admin", "viewer"):
        raise HTTPException(status_code=403, detail="Super Admin or Viewer access required.")


def _require_not_viewer(user_id):
    """Raise 403 if user_id is the read-only 'Viewer' role - it can see
    every page but never change anything. A missing/unknown user_id is NOT
    blocked here (many write endpoints are reachable before login in some
    flows); this only ever blocks an identified Viewer."""
    from backend.db import database
    try:
        info = database.get_user_role(user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if info and (info["role"] or "").lower() == "viewer":
        raise HTTPException(status_code=403, detail="Viewers have read-only access.")


@app.get("/api/db-config")
def get_db_config(user_id: Optional[int] = None):
    from backend.db import database
    # Bootstrap exception: with nothing configured yet, there's no way to
    # be logged in (auth itself needs a working DB), so the frontend's
    # pre-login setup screen (see App.jsx) must be able to read/save this
    # without a Super Admin session. Once a connection exists, every call
    # goes back through the normal Super-Admin-only gate.
    if (config_store.load_config().get("db_connection") or "").strip():
        _require_developer(user_id)
    raw = config_store.load_config().get("db_connection") or ""
    p = database.parse_dotnet_connection(raw)
    return {
        "server": p["server"],
        "database": p["database"],
        "auth": "windows" if p["trusted"] else "sql",
        "username": p["uid"],
        "password_set": p["has_password"],
        "db_configured": bool(raw.strip()),
        # "Automatic schema updates" switch - defaults OFF (see database.py
        # _schema_sync_disabled). When off, the app never changes the database
        # structure at startup; saving this screen still builds a fresh DB.
        "auto_schema_sync": bool(config_store.load_config().get("auto_schema_sync", False)),
    }


@app.post("/api/db-config")
def save_db_config(payload: DbConfigModel):
    from backend.db import database
    # Same bootstrap exception as GET /api/db-config above - only skipped
    # while nothing is configured yet. The moment a real connection exists
    # (including the one this very call is about to save), changing it
    # again requires an authenticated Super Admin.
    if (config_store.load_config().get("db_connection") or "").strip():
        _require_developer(payload.user_id)

    server = (payload.server or "").strip()
    db_name = (payload.database or "").strip()
    if not server or not db_name:
        raise HTTPException(status_code=400, detail="Server and database are required.")

    windows = (payload.auth or "sql").lower() == "windows"
    username = (payload.username or "").strip()
    password = payload.password

    if not windows:
        if not username:
            raise HTTPException(
                status_code=400,
                detail="Username is required for SQL Server authentication.",
            )
        # A blank password means "keep the current one" (so the developer
        # doesn't have to re-type it just to change the server/db).
        if not password:
            existing = database.parse_dotnet_connection(
                config_store.load_config().get("db_connection") or ""
            )
            if existing["has_password"] and existing["uid"] == username:
                password = existing["password"]
            else:
                raise HTTPException(status_code=400, detail="Password is required.")

    conn_str = database.build_dotnet_connection(
        server, db_name,
        uid=("" if windows else username),
        pwd=("" if windows else password),
        trusted=windows,
    )

    ok, err = database.test_connection(conn_str)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Could not connect: {err}")

    # Never log the password/username - only server/database/auth type,
    # which is enough to see what changed without exposing a credential.
    old_parsed = database.parse_dotnet_connection(config_store.load_config().get("db_connection") or "")
    old_desc = f"{old_parsed['server'] or '(none)'} / {old_parsed['database'] or '(none)'}" if old_parsed["server"] else "(none)"
    new_desc = f"{server} / {db_name} ({'Windows' if windows else 'SQL'} auth)"

    config_store.save_config({"db_connection": conn_str})

    database.log_event(
        "DB_CONFIG_CHANGED", entity="CONFIG", user_id=payload.user_id,
        detail=f"Database connection: '{old_desc}' -> '{new_desc}' (credentials not logged)")

    # Make sure the target database has the app's tables/procedures. force=True
    # runs the full build even when "Automatic schema updates" is turned off,
    # so pointing PIIPS at a brand-new or rebuilt database always sets it up.
    try:
        database.ensure_full_schema(force=True)
    except Exception:  # noqa: BLE001 - connection already tested OK
        import traceback
        traceback.print_exc()

    return {"ok": True, "db_configured": True}


class AutoSchemaModel(BaseModel):
    user_id: Optional[int] = None
    enabled: bool


@app.post("/api/db-config/auto-schema")
def set_auto_schema(payload: AutoSchemaModel):
    """Super Admin only: turn 'Automatic schema updates' on or off. When off
    (the default) PIIPS never changes the database structure at service start;
    saving the Database Configuration still builds a fresh database."""
    from backend.db import database
    _require_developer(payload.user_id)
    config_store.save_config({"auto_schema_sync": bool(payload.enabled)})
    database.log_event(
        "DB_CONFIG_CHANGED", entity="CONFIG", user_id=payload.user_id,
        detail=f"Automatic schema updates turned {'ON' if payload.enabled else 'OFF'}")
    return {"auto_schema_sync": bool(payload.enabled)}


class PublishConfigModel(BaseModel):
    user_id: Optional[int] = None
    publish_root: str


class PublishModel(BaseModel):
    user_id: Optional[int] = None
    environment: str


_DEPLOY_ENVIRONMENTS = {"uat", "live"}

# Live progress for an in-flight publish, per environment. A publish runs in a
# background thread (so it survives a page refresh); the browser polls
# GET /api/deploy/status to show where it's at. Guarded by a lock because the
# worker thread writes while request threads read.
import threading as _threading
_PUBLISH_JOBS = {}
_PUBLISH_LOCK = _threading.Lock()


def _publish_job(environment):
    with _PUBLISH_LOCK:
        return dict(_PUBLISH_JOBS.get(environment) or {})


def _set_publish_job(environment, **fields):
    with _PUBLISH_LOCK:
        job = dict(_PUBLISH_JOBS.get(environment) or {})
        job.update(fields)
        _PUBLISH_JOBS[environment] = job
        return job


@app.get("/api/publish-config")
def get_publish_config(user_id: Optional[int] = None):
    _require_developer(user_id)
    from backend.services import deploy
    cfg = config_store.load_config()
    return {
        "publish_root": cfg.get("publish_root") or "",
        "default_root": deploy.DEFAULT_PUBLISHED_ROOT,
        "status": cfg.get("publish_status") or {},
    }


@app.post("/api/publish-config")
def save_publish_config(payload: PublishConfigModel):
    _require_developer(payload.user_id)
    root = (payload.publish_root or "").strip()
    if not root:
        raise HTTPException(status_code=400, detail="Root path is required.")
    # Create the staging folder (and an empty subfolder per environment) now,
    # so saving the path actually makes the folder instead of waiting for the
    # first publish.
    try:
        os.makedirs(root, exist_ok=True)
        for env in sorted(_DEPLOY_ENVIRONMENTS):
            os.makedirs(os.path.join(root, env), exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Could not create that folder: {exc}")
    config_store.save_config({"publish_root": root})
    return {"ok": True, "created": root}


@app.post("/api/deploy/publish")
def publish_deploy(payload: PublishModel):
    from backend.db import database
    from backend.services import deploy
    from datetime import datetime, timezone

    _require_developer(payload.user_id)

    environment = (payload.environment or "").strip().lower()
    if environment not in _DEPLOY_ENVIRONMENTS:
        raise HTTPException(status_code=400, detail="environment must be 'uat' or 'live'.")

    # Insist on a staging folder before starting - do not fall back to a
    # default silently (the person asked to be prompted when it's empty).
    root = (config_store.load_config().get("publish_root") or "").strip()
    if not root:
        raise HTTPException(
            status_code=400,
            detail="Please set a staging folder first, then try again.",
        )

    # Don't start a second publish for the same environment while one runs.
    if _publish_job(environment).get("running"):
        return {"started": False, "already_running": True, **_publish_job(environment)}

    who = database.get_username_and_role(payload.user_id) or {}
    user_id = payload.user_id

    def _record(status, log):
        cfg = config_store.load_config()
        publish_status = dict(cfg.get("publish_status") or {})
        publish_status[environment] = {
            "at": datetime.now(timezone.utc).isoformat(),
            "by": who.get("username") or f"user #{user_id}",
            "status": status,
            "log": log,
        }
        config_store.save_config({"publish_status": publish_status})

    def _progress(label, index, total):
        pct = int((index / total) * 100) if total else 0
        _set_publish_job(environment, running=True, label=label,
                         index=index, total=total, percent=pct)

    def _worker():
        _set_publish_job(environment, running=True, label="Starting…", index=0,
                         total=1, percent=0, ok=None, error=None, log=None,
                         environment=environment,
                         started_at=datetime.now(timezone.utc).isoformat())
        try:
            log = deploy.publish(environment, root, progress=_progress)
            _set_publish_job(environment, running=False, ok=True, percent=100,
                             label="Done", log=log,
                             finished_at=datetime.now(timezone.utc).isoformat())
            _record("Success", log)
        except deploy.PublishError as exc:
            _set_publish_job(environment, running=False, ok=False,
                             error=str(exc), log=str(exc),
                             finished_at=datetime.now(timezone.utc).isoformat())
            _record("Failed", str(exc))
        except Exception as exc:  # noqa: BLE001
            msg = f"Publish failed: {exc}"
            _set_publish_job(environment, running=False, ok=False,
                             error=msg, log=msg,
                             finished_at=datetime.now(timezone.utc).isoformat())
            _record("Failed", msg)

    _threading.Thread(target=_worker, daemon=True, name=f"publish-{environment}").start()
    return {"started": True, "environment": environment}


@app.get("/api/deploy/status")
def deploy_status(environment: str, user_id: Optional[int] = None):
    """Live progress of the current/last publish for one environment, so the
    Publish screen can reconnect and keep showing progress after a refresh."""
    _require_developer(user_id)
    env = (environment or "").strip().lower()
    if env not in _DEPLOY_ENVIRONMENTS:
        raise HTTPException(status_code=400, detail="environment must be 'uat' or 'live'.")
    job = _publish_job(env)
    if not job:
        return {"running": False, "idle": True, "environment": env}
    job["environment"] = env
    return job


def _require_folders():
    folders = config_store.folders(create=True)
    if not folders:
        raise HTTPException(
            status_code=400,
            detail="PDF folder is not configured. Save it under Configuration first.",
        )
    if not os.path.isdir(folders["base"]):
        raise HTTPException(
            status_code=400,
            detail=f"Configured folder does not exist: {folders['base']}",
        )
    return folders


def _conflict(error):
    active = job_manager.active_job()
    raise HTTPException(
        status_code=409,
        detail={
            "message": error,
            "job_id": active.job_id if active else None,
        },
    )


# ==========================================================================
# Processing API  (Dashboard -> Start: processes <pdf_folder>/Input)
# ==========================================================================

class StartModel(BaseModel):
    user_id: Optional[int] = None
    # Dashboard template dropdown: empty = every template.
    template_keys: Optional[List[str]] = None


@app.post("/api/process/start")
def process_start(payload: Optional[StartModel] = None):

    _require_not_viewer(payload.user_id if payload else None)
    folders = _require_folders()

    # Whoever clicks Start is the tracker's "started by".
    started_by = payload.user_id if payload else None

    template_keys = [k.strip() for k in (payload.template_keys or []) if k and k.strip()] if payload else []
    # "All templates" (none ticked) is for Super Admin and Admin only.
    if not template_keys and not _is_scheduler_role(started_by):
        raise HTTPException(status_code=400, detail="Choose the templates to process from the list first.")
    if template_keys:
        from backend.db import template_store
        known = template_store.load()["Static_Values"]
        for key in template_keys:
            if not known.get(key) or not known[key].get("IsActive", True):
                raise HTTPException(status_code=400, detail=f"Template {key} is not an active template.")

    # Matched formats are extracted; untrained formats are moved to the
    # New_Format folder (under the Folder Path), which is also the training
    # source — no separate mirror is needed now the Folder Path is local.
    job, error = job_manager.start(
        folders["input"],
        folders["output"],
        folders["new_format"],
        mode="process",
        started_by=started_by,
        template_keys=template_keys or None,
    )

    if error:
        _conflict(error)

    return {"job_id": job.job_id, "status": job.status, "mode": "process"}


@app.get("/api/templates/active")
def active_template_keys():
    """Keys of the active templates, for the Dashboard's template dropdown.
    Sample: GET /api/templates/active -> {"templates": ["PT\\PART\\Chennai", ...]}"""
    from backend.db import template_store
    data = template_store.load()["Static_Values"]
    return {"templates": sorted(k for k, v in data.items() if v.get("IsActive", True))}


@app.get("/api/job/active")
def active_job(mode: Optional[str] = None, brief: bool = False, user_id: Optional[int] = None):
    """Active job (optionally for a specific mode: process | train) so the
    UI can resume progress after navigating away. A process job is the
    user's own (users process side by side). Returns {"active": false}
    when there is none."""

    job = job_manager.active_job(mode, user_id=user_id)
    if not job:
        return {"active": False}
    return job.status_dict(brief=brief)


def _is_super_admin(user_id):
    from backend.db import database
    try:
        info = database.get_user_role(user_id) if user_id else None
    except Exception:  # noqa: BLE001
        return False
    return bool(info and info["active"] and (info["role"] or "").lower() == "super admin")


_SCHEDULER_ROLES = {"super admin", "developer", "admin"}


def _is_scheduler_role(user_id):
    """Super Admin, Developer or Admin: may use the Scheduler menu and watch
    its runs. Sample: _is_scheduler_role(11) -> True"""
    from backend.db import database
    try:
        info = database.get_user_role(user_id) if user_id else None
    except Exception:  # noqa: BLE001
        return False
    return bool(info and info["active"] and (info["role"] or "").lower() in _SCHEDULER_ROLES)


def _require_scheduler_role(user_id):
    if not _is_scheduler_role(user_id):
        raise HTTPException(status_code=403, detail="Only Super Admin and Admin can change the Scheduler.")


def _is_active_user(user_id):
    """Any signed-in, active account. Sample: _is_active_user(7) -> True"""
    from backend.db import database
    try:
        info = database.get_user_role(user_id) if user_id else None
    except Exception:  # noqa: BLE001
        return False
    return bool(info and info["active"])


class ScheduleModel(BaseModel):
    user_id: int
    id: Optional[int] = None
    name: str
    kind: Literal["daily", "interval"]
    template_keys: List[str] = []
    times: List[str] = []
    interval_minutes: Optional[int] = None
    window_from: Optional[str] = ""
    window_to: Optional[str] = ""
    weekdays: List[int] = []
    active: bool = True


def _schedule_view(s):
    """A schedule for the Scheduler screen, with its next run time."""
    from backend.services import scheduler
    out = dict(s)
    nxt = scheduler.due_time(s) if s["active"] else None
    out["next_run_at"] = nxt.isoformat(timespec="minutes") if nxt else None
    for k in ("last_run_at", "created_at", "modified_at"):
        out[k] = out[k].isoformat(timespec="minutes") if out.get(k) else None
    return out


@app.get("/api/schedules")
def schedules_list(user_id: int):
    """Scheduler menu: every schedule with its next/last run. Every user may
    look (read only); only Super Admin/Admin may change (`can_edit`).
    Sample: GET /api/schedules?user_id=11"""
    from backend.db import database
    if not _is_active_user(user_id):
        raise HTTPException(status_code=403, detail="Sign in to see the Scheduler.")
    return {"schedules": [_schedule_view(x) for x in database.list_schedules()],
            "can_edit": _is_scheduler_role(user_id)}


@app.post("/api/schedules")
def schedules_save(payload: ScheduleModel):
    """Create or update a schedule. Sample: POST /api/schedules {user_id, name, kind: "daily", times: ["13:00"]}"""
    from backend.db import database
    from backend.services import scheduler
    from backend.db import template_store
    _require_scheduler_role(payload.user_id)
    data = payload.dict()
    data["name"] = data["name"].strip()
    data["times"] = sorted({t.strip() for t in data["times"] if t.strip()})
    problem = scheduler.validate(data)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    known = template_store.load()["Static_Values"]
    for key in data["template_keys"]:
        if key not in known:
            raise HTTPException(status_code=400, detail=f"Template {key} does not exist.")
    return {"id": database.save_schedule(data, payload.user_id)}


class ScheduleActionModel(BaseModel):
    user_id: int
    active: Optional[bool] = None


@app.post("/api/schedules/{schedule_id}/active")
def schedules_active(schedule_id: int, payload: ScheduleActionModel):
    """Switch a schedule on or off."""
    from backend.db import database
    _require_scheduler_role(payload.user_id)
    database.set_schedule_active(schedule_id, bool(payload.active), payload.user_id)
    return {"ok": True}


@app.post("/api/schedules/{schedule_id}/delete")
def schedules_delete(schedule_id: int, payload: ScheduleActionModel):
    """Delete a schedule (kept in the table as deleted)."""
    from backend.db import database
    _require_scheduler_role(payload.user_id)
    database.delete_schedule(schedule_id, payload.user_id)
    return {"ok": True}


@app.post("/api/schedules/{schedule_id}/run-now")
def schedules_run_now(schedule_id: int, payload: ScheduleActionModel):
    """Run a schedule once now, outside its timetable (its timetable then
    continues from now)."""
    from backend.db import database
    from backend.services import scheduler
    _require_scheduler_role(payload.user_id)
    match = [x for x in database.list_schedules() if x["id"] == schedule_id]
    if not match:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    return {"result": scheduler.run_schedule(match[0], job_manager, _require_folders())}


@app.on_event("startup")
def _start_scheduler():
    """The Scheduler menu's timetable runs in the background from startup."""
    from backend.services import scheduler

    def folders():
        f = config_store.folders(create=False) or {}
        return f if f.get("input") and f.get("output") else None
    scheduler.start(job_manager, folders)


@app.get("/api/input/waiting")
def input_waiting(user_id: Optional[int] = None):
    """Files in Input per template, for the Dashboard graph: how many are
    waiting to be processed and how many a run is processing right now.
    Sample: GET /api/input/waiting -> {"templates": [{"template": "PT\\PART\\Chennai", "waiting": 12, "processing": 3}]}"""
    from backend.db import template_store
    folders = config_store.folders(create=False) or {}
    input_dir = folders.get("input")
    # A scheduled run's files show as being processed only to Super Admin/
    # Admin; everyone else sees them as still waiting until its batch is saved.
    see = _is_scheduler_role(user_id)
    claimed = job_manager.claimed_paths(include_scheduled=see)
    # Read already - only waiting for its template's batch to be saved.
    finished = job_manager.finished_paths(include_scheduled=see)
    counts = {}
    if input_dir and os.path.isdir(input_dir):
        for root, _dirs, files in os.walk(input_dir):
            for f in files:
                if not f.lower().endswith(ACCEPTED_EXTS):
                    continue
                path = os.path.join(root, f)
                if os.path.normcase(os.path.abspath(path)) in finished:
                    continue
                entity, invoice_type, name = template_store._split_path(input_dir, path)
                key = f"{entity}\\{invoice_type}\\{name}" if entity else "(no template folder)"
                row = counts.setdefault(key, {"template": key, "waiting": 0, "processing": 0})
                if os.path.normcase(os.path.abspath(path)) in claimed:
                    row["processing"] += 1
                else:
                    row["waiting"] += 1
    rows = sorted(counts.values(), key=lambda r: (-(r["waiting"] + r["processing"]), r["template"]))
    return {"templates": rows}


# ---- Performance Settings (Super Admin only) --------------------------------

class PerfModel(BaseModel):
    user_id: int
    readers: Optional[int] = None        # None = automatic
    threads: Optional[int] = None        # None = automatic
    memory_gb: Optional[float] = None    # None = automatic (30% of RAM)
    fresh_sample: bool = False


@app.get("/api/performance")
def performance_info(user_id: int):
    """Server facts, saved settings, readers running now, the test going and
    past test results. Sample: GET /api/performance?user_id=1"""
    from backend.services import perf_tuning
    _require_developer(user_id)
    return {**perf_tuning.server_info(job_manager), **perf_tuning.test_status()}


@app.get("/api/performance/sql-memory")
def performance_sql_memory(user_id: int):
    """Every database and query by RAM on the SQL Server, highest first (read-only).
    Sample: GET /api/performance/sql-memory?user_id=1"""
    from backend.services import perf_tuning
    _require_developer(user_id)
    try:
        return perf_tuning.sql_memory()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not read SQL Server memory: {exc}")


@app.get("/api/performance/sql-memory/excel")
def performance_sql_memory_excel(user_id: int):
    """The SQL Server memory report as an .xlsx (read-only).
    Sample: GET /api/performance/sql-memory/excel?user_id=1"""
    import tempfile
    from backend.services import perf_tuning
    _require_developer(user_id)
    name = f"SQL_Server_Memory_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
    out_path = os.path.join(tempfile.gettempdir(), name)
    try:
        perf_tuning.sql_memory_excel(out_path)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Could not build the SQL Server memory report: {exc}")
    return FileResponse(
        out_path,
        filename=name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.post("/api/performance/plan")
def performance_plan(payload: PerfModel):
    """What a combination gives on this server and what it risks.
    Sample: POST /api/performance/plan {user_id, readers: 3, threads: 4, memory_gb: 8}"""
    from backend.services import perf_tuning
    _require_developer(payload.user_id)
    return perf_tuning.plan(payload.readers, payload.threads, payload.memory_gb)


@app.post("/api/performance/test")
def performance_test(payload: PerfModel):
    """Start a timed speed test of a combination (background).
    Sample: POST /api/performance/test {user_id, readers: 3, threads: 4}"""
    from backend.db import database
    from backend.services import perf_tuning
    _require_developer(payload.user_id)
    try:
        who = (database.get_username_and_role(payload.user_id) or {}).get("username") or ""
    except Exception:  # noqa: BLE001
        who = ""
    problem = perf_tuning.start_test(job_manager, payload.readers, payload.threads, payload.memory_gb,
                                     who, payload.fresh_sample)
    if problem:
        raise HTTPException(status_code=409, detail=problem)
    return perf_tuning.test_status()


@app.post("/api/performance/save")
def performance_save(payload: PerfModel):
    """Save readers / threads / RAM budget to config.json. Applies from the
    next run, no restart. Sample: POST /api/performance/save {user_id, readers: 3, threads: 4, memory_gb: 8}"""
    from backend.services import perf_tuning
    _require_developer(payload.user_id)
    try:
        perf_tuning.save(payload.readers, payload.threads, payload.memory_gb)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        from backend.db import database
        database.log_event("PERFORMANCE_SETTINGS_SAVED", user_id=payload.user_id, entity="CONFIG",
                           detail=f"readers={payload.readers} threads={payload.threads} "
                                  f"memory_gb={payload.memory_gb}")
    except Exception:  # noqa: BLE001 - logging is best-effort
        pass
    # Readers are idle: rebuild them with the new settings now (background).
    if not job_manager.active_jobs("process", see_all=True):
        threading.Thread(target=job_manager.warm_pool, daemon=True).start()
    return {"ok": True, "message": "Saved. Applies from the next run - no restart needed."}


@app.get("/api/jobs/active")
def active_process_jobs(user_id: Optional[int] = None):
    """Processing runs going now, for the progress bars: a user sees their
    own and the Scheduler's runs, a Super Admin sees every user's.
    Sample: GET /api/jobs/active?user_id=7 -> {"jobs": [{job_id, started_by_name, percent, ...}]}"""
    jobs = job_manager.active_jobs("process", user_id=user_id, see_all=_is_super_admin(user_id),
                                   see_scheduled=_is_active_user(user_id))
    return {"jobs": [j.status_dict(brief=True) for j in jobs]}


@app.get("/api/batches")
def list_batches(templates: str = ""):
    """List saved batches (newest first) from the database, plus the ordered
    status list so the dashboard can render one count column per status."""
    from backend.db import database
    try:
        # A batch still being saved chunk by chunk is shown once it is complete.
        unfinished = job_manager.unfinished_batches()
        chosen = _templates_param(templates)
        keep = database.batches_of_templates(chosen) if chosen else None
        return {"batches": [b for b in database.list_batches()
                            if b.get("batch") not in unfinished
                            and (keep is None or b.get("batch") in keep)],
                "statuses": [name for _id, name in database.list_statuses()]}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


def _input_files_list():
    """Not-yet-processed files sitting in the Input folder — these are the
    'INITIATED' items (loaded via the PWA or dropped in via File Explorer,
    but not processed yet). Returns [{name, rel}]."""
    folders = config_store.folders(create=False) or {}
    input_dir = folders.get("input")
    out = []
    if input_dir and os.path.isdir(input_dir):
        for root, _dirs, files in os.walk(input_dir):
            for f in sorted(files):
                if f.lower().endswith(ACCEPTED_EXTS):
                    rel = os.path.relpath(os.path.join(root, f), input_dir).replace("\\", "/")
                    out.append({"name": f, "rel": rel})
    return out


def _unsupported_files_list():
    """Files Start couldn't even read (corrupt/unsupported PDF or image),
    moved out of Input into the UNSUPPORTED status folder. Returns
    [{name, rel}]."""
    folder = config_store.status_folder("UNSUPPORTED", create=False)
    out = []
    if folder and os.path.isdir(folder):
        for f in sorted(os.listdir(folder)):
            if f.lower().endswith(ACCEPTED_EXTS) and os.path.isfile(os.path.join(folder, f)):
                out.append({"name": f, "rel": f})
    return out


def _unsupported_rows():
    """Everything currently Unsupported, each file once: invoices that were
    read but have no vendor code (they have a database record), then files
    that could not be read at all (folder only) - every one with its reason."""
    from backend.db import database
    rows = database.invoices_by_status(database.status_id("UNSUPPORTED") or -1)
    known = {r["file_name"] for r in rows}
    reasons = config_store.unsupported_reasons()
    for f in _unsupported_files_list():
        if f["name"] not in known:
            rows.append({"header_id": None, "invoice_no": "—", "file_name": f["name"],
                         "vendor": "", "format": "", "status": "UNSUPPORTED", "batch": "",
                         "is_active": None, "is_synced": None, "is_excluded": False,
                         "invoice_type": "", "reason": reasons.get(f["name"], "")})
    return rows


def _templates_param(templates):
    """The Dashboard's chosen templates from a ?templates= JSON list (empty /
    missing = all). Sample: _templates_param('["PT\\\\EXPENSES\\\\Services_Chennai"]')"""
    if not templates:
        return []
    import json
    try:
        value = json.loads(templates)
    except ValueError:
        raise HTTPException(status_code=400, detail="templates must be a JSON list")
    return [str(t) for t in value] if isinstance(value, list) else []


def _only_templates(rows, templates):
    """Rows of the chosen templates only: an invoice by its own template, a
    file with no invoice (Unsupported / waiting) by its upload record.
    Sample: _only_templates([{"header_id": 12, "file_name": "a.pdf"}], ["PT\\\\EXPENSES\\\\X"])"""
    if not templates:
        return rows
    from backend.db import database
    by_header = database.header_template_keys([r.get("header_id") for r in rows if r.get("header_id")])
    by_file = database.file_template_keys() if any(not r.get("header_id") for r in rows) else {}
    wanted = set(templates)
    return [r for r in rows
            if (by_header.get(r.get("header_id")) if r.get("header_id") else by_file.get(r.get("file_name"))) in wanted]


def _with_types(rows):
    """Fill a blank Invoice Type from the template the file was uploaded into
    (PT\\EXPENSES\\Services_Chennai -> EXPENSES): files with no invoice
    record (Unsupported / waiting / being processed) have no type of their own.
    Sample: _with_types([{"file_name": "a.pdf", "invoice_type": ""}])"""
    from backend.db import database
    blank = [r for r in rows if not r.get("invoice_type")]
    if not blank:
        return rows
    try:
        by_header = database.header_template_keys([r["header_id"] for r in blank if r.get("header_id")])
        by_file = database.file_template_keys() if any(not r.get("header_id") for r in blank) else {}
    except Exception:  # noqa: BLE001 - a missing type must never break the list
        return rows
    for r in blank:
        key = r.pop("_template_key", None) or (
            by_header.get(r["header_id"]) if r.get("header_id") else by_file.get(r.get("file_name"))) or ""
        parts = key.split("\\")
        if len(parts) >= 2:
            r["invoice_type"] = parts[1].upper()
    for r in rows:
        r.pop("_template_key", None)
    return rows


# Live, Dashboard-only status for files a run has taken but whose batch is
# not saved yet - never stored, never in tbl_status.
PROCESSING_STATUS_ID = -2


def _input_split(templates, user_id=None):
    """(waiting, processing) files in Input of the chosen templates (all when
    none): `processing` = taken by a run going now - being read, or read and
    waiting for its template's batch to be saved; `waiting` = the rest.
    Sample: _input_split([]) -> ([{name, rel}], [{name, rel}])"""
    from backend.db import database
    input_dir = (config_store.folders(create=False) or {}).get("input") or ""
    see = _is_scheduler_role(user_id)
    taken = job_manager.claimed_paths(include_scheduled=see) | job_manager.finished_paths(include_scheduled=see)
    waiting, processing = [], []
    for f in _input_files_list():
        if templates and database.template_key_from_rel(f["rel"]) not in set(templates):
            continue
        path = os.path.normcase(os.path.abspath(os.path.join(input_dir, f["rel"])))
        (processing if path in taken else waiting).append(f)
    return waiting, processing


def _input_files_of(templates, user_id=None):
    """Files waiting in Input (not taken by a run), of the chosen templates."""
    return _input_split(templates, user_id)[0]


@app.get("/api/stats/status-counts")
def status_counts(templates: str = "", user_id: Optional[int] = None):
    """Purchase-header counts grouped by tracker status, PLUS an INITIATED
    bucket for files still waiting in the Input folder and an UNSUPPORTED
    bucket for files Start couldn't read (dashboard pie). COMPLETED is
    likewise overridden with the Completed Invoices menu's own count (see
    database.completed_invoices) rather than the raw tracker-row count, so
    the pie's number always matches what that list actually shows - a
    completed header whose archive copy is missing, or an archived file
    with no surviving database row at all and no genuine COMPLETED audit
    trail, is counted the same way in both places."""
    from backend.db import database
    chosen = _templates_param(templates)
    try:
        counts = database.status_counts(chosen)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    for name, files in (("INITIATED", lambda: _input_files_of(chosen, user_id)),
                         ("UNSUPPORTED", lambda: _only_templates(_unsupported_rows(), chosen))):
        try:
            n = len(files())
            if n:
                sid = database.status_id(name) or 1
                # Re-inserted at the SAME position it already held in
                # `counts` (database.status_counts() lists every status,
                # even a real-tracker-row count of 0 - see
                # usp_StatusCounts, ordered by DisplayOrder) rather than
                # forced to the front, so this synthetic folder-based
                # count still respects DisplayOrder/STATUS_VALUES' order
                # like every other status.
                idx = next((i for i, c in enumerate(counts)
                            if (c.get("status") or "").upper() == name), 0)
                counts = [c for c in counts if (c.get("status") or "").upper() != name]
                counts.insert(idx, {"status_id": sid, "status": name, "count": n})
        except Exception:  # noqa: BLE001 - synthetic count is best-effort
            import traceback
            traceback.print_exc()
    try:
        busy = len(_input_split(chosen, user_id)[1])
        if busy:
            idx = next((i + 1 for i, c in enumerate(counts)
                        if (c.get("status") or "").upper() == "INITIATED"), 0)
            counts.insert(idx, {"status_id": PROCESSING_STATUS_ID, "status": "PROCESSING", "count": busy})
    except Exception:  # noqa: BLE001 - live count is best-effort
        import traceback
        traceback.print_exc()
    try:
        # Unlike INITIATED/UNSUPPORTED above, COMPLETED already has a real
        # (and usually nonzero) tracker-based count, so this always
        # overrides it - even down to 0 - rather than only when nonzero.
        n = len(_only_templates(database.completed_invoices(), chosen))
        sid = database.status_id("COMPLETED") or 0
        idx = next((i for i, c in enumerate(counts)
                    if (c.get("status") or "").upper() == "COMPLETED"), len(counts))
        counts = [c for c in counts if (c.get("status") or "").upper() != "COMPLETED"]
        counts.insert(idx, {"status_id": sid, "status": "COMPLETED", "count": n})
    except Exception:  # noqa: BLE001 - synthetic count is best-effort
        import traceback
        traceback.print_exc()
    return {"counts": counts}


@app.get("/api/invoices/by-status")
def invoices_by_status(status_id: int, templates: str = "", user_id: Optional[int] = None):
    """Invoices with a given tracker status (pie-slice pop-up). For the
    INITIATED/UNSUPPORTED statuses the tracker has no rows, so the
    corresponding folder is listed instead. For COMPLETED, uses the same
    database.completed_invoices() the Completed Invoices menu itself uses
    (archive-file-presence + orphan rows included) instead of a raw
    tracker-row query, so this pop-up's count/list always matches that
    menu's - and the pie's own synthetic COMPLETED count above."""
    from backend.db import database
    chosen = _templates_param(templates)
    try:
        if status_id == (database.status_id("COMPLETED") or -1):
            return {"invoices": _only_templates(database.completed_invoices(), chosen)}
        if status_id == (database.status_id("UNSUPPORTED") or -1):
            return {"invoices": _with_types(_only_templates(_unsupported_rows(), chosen))}
        if status_id == PROCESSING_STATUS_ID:
            return {"invoices": _with_types([
                {"header_id": None, "invoice_no": "—", "file_name": f["name"],
                 "vendor": "", "format": "", "status": "PROCESSING", "batch": "",
                 "is_active": None, "is_synced": None, "is_excluded": False, "invoice_type": "",
                 "_template_key": database.template_key_from_rel(f["rel"])}
                for f in _input_split(chosen, user_id)[1]])}
        for name, files in (("INITIATED", lambda: _input_files_of(chosen, user_id)),):
            if status_id == (database.status_id(name) or -1):
                rows = [
                    {"header_id": None, "invoice_no": "—", "file_name": f["name"],
                     "vendor": "", "format": "", "status": name, "batch": "",
                     "is_active": None, "is_synced": None, "is_excluded": False,
                     "invoice_type": "", "_template_key": database.template_key_from_rel(f["rel"])}
                    for f in files()
                ]
                if rows:
                    return {"invoices": _with_types(rows)}
        return {"invoices": _only_templates(database.invoices_by_status(status_id), chosen)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/search")
def invoices_search(q: str = ""):
    """Invoice Search menu: invoices whose Invoice No. contains `q`, each
    with its file name/vendor/batch/batch status/file status."""
    from backend.db import database
    try:
        return {"invoices": database.search_invoices_by_number(q)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/completed")
def invoices_completed():
    """Completed Invoices menu: every invoice whose tracker status is
    COMPLETED, same shape as Invoice Search's own results."""
    from backend.db import database
    try:
        return {"invoices": database.completed_invoices()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/{header_id}/history")
def invoice_history(header_id: int):
    """Who did what and when for one invoice (Invoice Search menu's
    tracking-history timeline) - every audit event recorded for it, newest
    first."""
    from backend.db import database
    try:
        return {"events": database.get_audit(header_id=header_id, limit=500)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/{header_id}/details")
def invoice_details(header_id: int):
    """Full Purchase Header/Line/Reservation Entry field values for one
    PART invoice (Invoice Search's own Details view) - every configured
    column, mandatory and optional alike, no who/when (see History for
    that)."""
    from backend.db import database
    try:
        return database.get_invoice_details(header_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/{header_id}/fields")
def invoice_field_check(header_id: int):
    """Field-by-field mandatory-data breakdown for one invoice (Dashboard
    'DATA MISMATCH' drill-down): every required column, its current
    value, and whether it's missing."""
    from backend.db import database
    try:
        return database.get_invoice_field_check(header_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


def _inline_content_disposition(filename):
    """Build a Content-Disposition header carrying BOTH a plain ASCII
    `filename=` and an RFC 5987 `filename*=` for the same name. Starlette's
    own FileResponse(filename=...) emits ONLY filename*= (percent-encoded)
    whenever quote() changes the name at all - which a bare space already
    triggers, so any invoice file name with a space (the common case here,
    e.g. "Armtech - 1748.pdf") loses the plain fallback entirely. Most
    browsers handle filename*= fine, but anything that only understands the
    plain form then falls back to a name derived from the URL instead of the
    real file name - so both forms are always sent together here."""
    ascii_fallback = re.sub(r'[^\x20-\x7E]', "_", filename).replace('"', "'")
    return f"inline; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"


@app.get("/api/invoices/pdf")
def invoice_pdf(file: str, page: Optional[int] = None, page_end: Optional[int] = None):
    """Serve an invoice's PDF/image inline (clicking an invoice no./file
    name anywhere in the app opens it in the shared PdfModal viewer, which
    all route through this one endpoint). Located by file name across the
    Folder Path. The real file name is always what gets used if the user
    downloads/saves it from the viewer - see _inline_content_disposition.

    `page` (1-based, start of the range) and `page_end` (1-based,
    inclusive end - defaults to `page` when omitted) are passed whenever
    the caller knows which of the source PDF's own pages this specific
    invoice came from (see database._invoice_list's page_start/page_end,
    stored from ocr_engine.py's _merge_group). A single uploaded PDF can
    either print more than one invoice (e.g. 2 invoices, 1 per page,
    sharing one file_name) or one invoice spanning several pages - without
    this every one of those invoices' rows would open/download the
    identical full multi-page file starting at page 1, regardless of which
    invoice was actually clicked, or would only show that invoice's FIRST
    page and silently drop the rest of a genuine multi-page invoice. When
    given (and the file is a real multi-page PDF, not a single-page scan/
    image), that page range is extracted into its own PDF and served
    instead of the whole file - both viewing and downloading then show/
    save only that invoice's own pages."""
    path = config_store.find_pdf(file)
    if not path or not os.path.isfile(path):
        return _missing_file_page(file)
    media = _VIEW_MEDIA.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
    name = os.path.basename(path)

    # No "page > 1" shortcut here: a file with 2+ invoices packed in still
    # needs page 1 isolated from page 2 onward just as much as any later
    # page does - skipping extraction specifically for page 1 was the bug
    # (every OTHER invoice in the file stayed visible/downloadable from
    # the "page 1" view). Only skips when the file turns out to have just
    # the one page total, where extracting would just reproduce the same
    # pages the full-file response already serves.
    if page and media == "application/pdf":
        end = page_end if (page_end and page_end >= page) else page
        try:
            import fitz  # pymupdf
            with fitz.open(path) as src:
                end = min(end, src.page_count)
                if src.page_count > 1 and 1 <= page <= src.page_count:
                    extracted = fitz.open()
                    extracted.insert_pdf(src, from_page=page - 1, to_page=end - 1)
                    data = extracted.tobytes()
                    extracted.close()
                    stem, ext = os.path.splitext(name)
                    page_label = f"page {page}" if end == page else f"pages {page}-{end}"
                    page_name = f"{stem} ({page_label}){ext}"
                    return Response(
                        content=data, media_type=media,
                        headers={"content-disposition": _inline_content_disposition(page_name)},
                    )
        except Exception:  # noqa: BLE001 - extraction is a nice-to-have; fall through to the full file
            traceback.print_exc()

    return FileResponse(
        path, media_type=media,
        headers={"content-disposition": _inline_content_disposition(name)},
    )


@app.get("/api/invoices/by-batch")
def invoices_by_batch(batch: str):
    """Invoices in a batch (batch eye-button pop-up)."""
    from backend.db import database
    try:
        return {"invoices": database.invoices_by_batch(batch)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


class ExcludeModel(BaseModel):
    header_id: int
    exclude: bool
    user_id: Optional[int] = None


@app.post("/api/invoices/exclude")
def invoices_exclude(payload: ExcludeModel):
    """Include / exclude an invoice from the Excel export. Excluding also sets
    the tracker status to 'Excluded' and moves the PDF to the Excluded folder;
    including restores the prior status and folder."""
    from backend.db import database
    from backend.db import config_store

    _require_not_viewer(payload.user_id)
    try:
        res = database.set_excluded(payload.header_id, payload.exclude, payload.user_id)
    except ValueError as exc:
        # A later batch already relies on this one staying cleared - see
        # database._later_batch_not_created.
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    if res.get("file_name") and res.get("new_status"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], res["new_status"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
    return {"ok": True, "new_status": res.get("new_status"), "moved_to": moved}


@app.get("/api/invoices/buyer-order-missing")
def invoices_buyer_order_missing():
    """Invoices parked at 'BUYER ORDER NO DOESN'T EXIST' (missing or doubtful
    PO) for the Buyer Order Entry menu."""
    from backend.db import database
    try:
        return {"invoices": database.invoices_by_statuses(
            ["BUYER ORDER NO DOESN'T EXIST"])}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/invoices/vendor-code-missing")
def invoices_vendor_code_missing():
    """SERVICE/EXPENSES invoices parked at UNSUPPORTED over a missing NAV
    vendor code (Vendor Code Entry menu) - see database.invoices_vendor_
    code_missing for why this is no longer a dedicated status."""
    from backend.db import database
    try:
        return {"invoices": database.invoices_vendor_code_missing()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


def _norm_desc(text):
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


@app.get("/api/part-description-update/items")
def part_description_update_items():
    """Service First's own purchase-line records (SpareRequestID, PartNo,
    PartSpecification, Nav_Part_Description, pricing) for every Buyer's
    Order No currently sitting at DATA MISMATCH - Part Description Update
    menu, so a user can see what SF actually has on file for a PO's parts.
    Each row also carries PdfInvoices (PIIPS's own InvoiceNo/FileName for
    that PO - Purchase Details column) and PdfDescriptions (the invoice's
    own saved Purchase Line Description text(s) for that PO - the screen's
    autocomplete when typing a corrected SF description).

    A row is flagged Resolved (kept, not dropped) when its own
    Nav_Part_Description already matches one of the PDF's own descriptions
    (whitespace/case-insensitive) - every part on a PO is shown together so
    a user can see how many of an invoice's lines are already done vs still
    pending, rather than a resolved one silently vanishing just because its
    PO's overall status happens to be DATA MISMATCH for some unrelated
    reason (a missing field elsewhere, another part on the same PO, etc.).
    UNLESS that same description is also claimed by another, different
    part on the same PO (see DuplicateDescription below), in which case
    neither is ever marked Resolved: two distinct parts sharing one
    description means the "match" is ambiguous, not resolved - e.g. an
    invoice's own line reads "DELL3560-BEZEL" and Service First has BOTH
    that part AND an unrelated part "0RHGDM" saved under the identical
    description (someone updated two different parts to the same text) -
    without this override, whichever part actually corresponds to the PDF
    line would look "already matched" and hide the fact that a second,
    wrongly-duplicated part is sitting right behind it, unresolved.

    PdfDescriptions is always every one of the PO's own PDF descriptions,
    for EVERY row (not trimmed by which are already claimed elsewhere on
    the PO) - a user reviewing one part's suggestions still needs to see
    the invoice's other lines to tell them apart, even a currently-claimed
    one. Actually PICKING one already claimed by a different part is what's
    prevented, client-side (PartDescriptionUpdate.jsx's
    descriptionUsedElsewhereInPo, re-checked server-side in
    part_description_update_save before ever saving) - that's the real
    conflict guard, so trimming the dropdown itself would only have hidden
    information, never prevented anything trimming alone didn't already."""
    from backend.db import database
    from backend.services import service_api
    try:
        order_nos = database.buyer_order_nos_for_status("DATA MISMATCH")
        items = service_api.get_specification_mismatch_records(order_nos)
        details_by_po = database.invoice_details_by_buyer_order(order_nos, "DATA MISMATCH")

        # A (PurchaseOrderNo, normalized description) claimed by more than
        # one distinct PartNoMapID is a real data conflict - flag every
        # item in the group so the frontend can call it out, and so the
        # "already matches a PDF description" check below never applies to
        # any of them.
        ids_by_key = {}
        for item in items:
            nd = _norm_desc(item.get("Nav_Part_Description"))
            if not nd:
                continue
            key = (item.get("PurchaseOrderNo"), nd)
            ids_by_key.setdefault(key, set()).add(item.get("PartNoMapID"))
        dup_keys = {k for k, ids in ids_by_key.items() if len(ids) > 1}

        result = []
        for item in items:
            details = details_by_po.get(item.get("PurchaseOrderNo"), {})
            pdf_descriptions = details.get("descriptions", [])
            item["PdfInvoices"] = details.get("invoices", [])
            item["PdfDescriptions"] = pdf_descriptions
            nav_desc = _norm_desc(item.get("Nav_Part_Description"))
            key = (item.get("PurchaseOrderNo"), nav_desc)
            if key in dup_keys:
                item["DuplicateDescription"] = True
            elif nav_desc and any(_norm_desc(d) == nav_desc for d in pdf_descriptions):
                item["Resolved"] = True
            result.append(item)

        return {"items": result}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


class PartDescriptionSaveModel(BaseModel):
    part_no_map_id: int
    description: str
    purchase_order_no: Optional[str] = None
    user_id: Optional[int] = None


@app.post("/api/part-description-update/save")
def part_description_update_save(payload: PartDescriptionSaveModel, request: Request):
    """Push a corrected description for one Service First part back to SF -
    Part Description Mapping menu's Update button (UpdateInvoiceDescription-
    InPurchaseLine). part_no_map_id is stores_SparePurchaseLine.PartNoMapID
    (from a GetPurchaseLineSpecificationMismatchRecord row's own
    "PartNoMapID" field) - NOT its "PartID", a different column entirely on
    the same table.

    The same description must map to exactly one part per PO - the
    frontend already blocks this client-side (PartDescriptionUpdate.jsx's
    descriptionUsedElsewhereInPo), but that's trivially bypassed (a stale
    build, a direct API call), and this exact conflict has already
    happened in practice (two different real parts, e.g. "DELL3560-BEZEL"
    and "0RHGDM", ended up saved under the identical description) - so it
    is re-checked here too, against Service First's own current data,
    before ever pushing the update through. Requires purchase_order_no
    (the frontend already has it from the row being edited) - the check
    is skipped, not blocked, when it's not supplied, so this stays
    backward compatible with any older caller that doesn't send it yet."""
    from backend.services import service_api
    _require_not_viewer(payload.user_id)
    # Collapsed to single spaces (never just .strip()) before it's ever
    # compared OR pushed to Service First - an embedded newline/double space
    # (e.g. a suggestion picked from PdfDescriptions whose own OCR text still
    # had one) makes PIIPS's own "already resolved" check pass (_norm_desc
    # collapses whitespace too) while the value actually saved to Service
    # First keeps it, so SF's OWN GetHSNDetails match against the PDF's real,
    # single-spaced text keeps failing forever after - the invoice looks
    # "✓ Updated" here but never actually leaves DATA MISMATCH (see
    # ATH Printer - 2117.pdf's "CAN DR 240 PICKUP ROLLER KIT \nIMPORT").
    desc = re.sub(r"\s+", " ", (payload.description or "")).strip()
    if payload.purchase_order_no and desc:
        norm = _norm_desc(desc)
        try:
            existing = service_api.get_specification_mismatch_records([payload.purchase_order_no])
        except Exception:  # noqa: BLE001 - a lookup failure must not silently allow a bad save through
            raise HTTPException(status_code=502, detail="Could not verify this description against "
                                                          "Service First's current data - try again.")
        for item in existing:
            if (item.get("PartNoMapID") != payload.part_no_map_id
                    and _norm_desc(item.get("Nav_Part_Description")) == norm):
                raise HTTPException(
                    status_code=409,
                    detail=f"\"{desc}\" is already assigned to part {item.get('PartNo') or 'another part'} "
                           f"on PO {payload.purchase_order_no} - each description can only map to one part.",
                )
    try:
        result = service_api.update_invoice_description(payload.part_no_map_id, desc)
        # Who / when for the matching Purchase Line rows (best effort).
        from backend.db import database
        user_id = request.scope.get("state", {}).get("user_id")
        stamped = database.record_part_description_update(
            payload.purchase_order_no, desc, user_id, payload.part_no_map_id)
        # This description was exactly what a DATA MISMATCH invoice on this
        # PO was waiting on (Service First couldn't resolve its Nav Item No.
        # against the OLD description) - now that it's corrected, re-check
        # against Service First right away instead of leaving the invoice
        # parked until some later, unrelated run happens to revisit it.
        # Best-effort: a re-check failure must not fail the save itself,
        # which already succeeded against Service First.
        moved = []
        for header_id in stamped.get("header_ids", []):
            try:
                res = database.revalidate_data_mismatch_header(header_id, user_id)
                if res:
                    # The PDF follows its new status folder, like every
                    # other status change (stays put if already there).
                    config_store.move_pdf_to_status(res["file_name"], res["new_status"])
                    moved.append({"header_id": header_id, **res})
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
        return {"result": result, "revalidated": moved}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Service First update failed: {exc}")


class RevalidateAllModel(BaseModel):
    user_id: Optional[int] = None


@app.post("/api/part-description-update/revalidate-all")
def part_description_revalidate_all(payload: RevalidateAllModel):
    """Re-check EVERY current DATA MISMATCH/PENDING IN SF invoice against
    Service First right now (Part Description Mapping's "Recheck All"
    button) - the catch-up sweep for a description confirmed on Service
    First's own side before the Update button auto-rechecked (see
    part_description_update_save), or by any other means. Safe to run any
    time; each invoice re-validates independently."""
    from backend.db import database
    _require_not_viewer(payload.user_id)
    try:
        result = database.revalidate_all_data_mismatch(payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    # Each invoice whose status changed takes its PDF to the new status folder.
    for m in result.get("moved", []):
        try:
            config_store.move_pdf_to_status(m["file_name"], m["new_status"])
        except Exception:  # noqa: BLE001 - a file move never fails the recheck
            traceback.print_exc()
    return result


class BuyerOrderModel(BaseModel):
    header_id: int
    buyer_order_no: str
    user_id: Optional[int] = None


@app.post("/api/invoices/buyer-order")
def invoices_set_buyer_order(payload: BuyerOrderModel):
    """Manually set a Buyer's Order No. on a parked invoice and re-validate it.
    When no other error remains the invoice becomes active (status = 1) and
    advances (Ready to Load / Extracted); the PDF moves to the new status
    folder."""
    from backend.db import database
    _require_not_viewer(payload.user_id)
    order_no = (payload.buyer_order_no or "").strip()
    if not order_no:
        raise HTTPException(status_code=400, detail="Buyer order no is required")
    try:
        res = database.apply_manual_buyer_order(
            payload.header_id, order_no, payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    if res.get("file_name") and res.get("new_status"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], res["new_status"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
    return {"ok": True, "new_status": res.get("new_status"),
            "is_active": res.get("is_active"), "reason": res.get("reason", ""),
            "moved_to": moved}


class MarkNewTemplateModel(BaseModel):
    header_id: int
    user_id: Optional[int] = None


@app.post("/api/invoices/mark-new-template")
def invoices_mark_new_template(payload: MarkNewTemplateModel):
    """Super Admin only: for a row genuinely stuck at 'BUYER ORDER NO
    DOESN'T EXIST' because the invoice's own format/layout is bad or
    untrained (not just a missing PO) - move it to NEW TEMPLATE instead,
    same as if the first processing run had failed to recognize its
    format. Moves the PDF to the NEW TEMPLATE status folder AND copies it
    into the New_Format training folder, so it's immediately available the
    next time someone runs Model Training - see database.mark_as_new_
    template / config_store.folders()['new_format']."""
    from backend.db import database
    _require_developer(payload.user_id)
    try:
        res = database.mark_as_new_template(payload.header_id, payload.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    copied_for_training = False
    if res.get("file_name"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], res["new_status"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
        if moved:
            try:
                import shutil
                folders = config_store.folders()
                if folders.get("new_format"):
                    shutil.copy2(moved, folders["new_format"])
                    copied_for_training = True
            except Exception:  # noqa: BLE001 - training-copy is best-effort
                import traceback
                traceback.print_exc()
    return {"ok": True, "new_status": res.get("new_status"),
            "moved_to": moved, "copied_for_training": copied_for_training}


class RevertNewTemplateModel(BaseModel):
    header_id: int
    user_id: Optional[int] = None


@app.post("/api/invoices/revert-new-template")
def invoices_revert_new_template(payload: RevertNewTemplateModel):
    """Super Admin only: undo invoices_mark_new_template - moves the
    invoice back to whatever status it was marked FROM (see database.
    revert_new_template), relocates the PDF back to that status's folder,
    and removes the copy that was placed in the New_Format training
    folder (best-effort - if a future Training run already consumed/moved
    it, there's nothing left to remove)."""
    from backend.db import database
    _require_developer(payload.user_id)
    try:
        res = database.revert_new_template(payload.header_id, payload.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    if res.get("file_name") and res.get("new_status"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], res["new_status"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
        try:
            folders = config_store.folders()
            stray = os.path.join(folders.get("new_format", ""), os.path.basename(res["file_name"]))
            if folders.get("new_format") and os.path.isfile(stray):
                os.remove(stray)
        except Exception:  # noqa: BLE001 - cleanup is best-effort
            import traceback
            traceback.print_exc()
    return {"ok": True, "new_status": res.get("new_status"), "moved_to": moved}


class VendorCodeModel(BaseModel):
    header_id: int
    vendor_code: str
    user_id: Optional[int] = None


@app.post("/api/invoices/vendor-code")
def invoices_set_vendor_code(payload: VendorCodeModel):
    """Manually set the NAV vendor code on a parked SERVICE invoice. Unlike
    Buyer Order (which re-runs Service First), SERVICE never calls SF at
    all, so filling the code is itself sufficient to become READY TO LOAD;
    the PDF moves to the new status folder."""
    from backend.db import database
    _require_not_viewer(payload.user_id)
    vendor_code = (payload.vendor_code or "").strip()
    if not vendor_code:
        raise HTTPException(status_code=400, detail="Vendor code is required")
    try:
        res = database.apply_manual_vendor_code(
            payload.header_id, vendor_code, payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    if res.get("file_name") and res.get("new_status"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], res["new_status"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
    return {"ok": True, "new_status": res.get("new_status"),
            "is_active": res.get("is_active"), "reason": res.get("reason", ""),
            "moved_to": moved}


@app.get("/api/role-menus")
def get_role_menus():
    """Which menu keys each configurable role (admin/user/accounts/viewer)
    can see - read by every logged-in client to build its own sidebar, so
    no auth gate here beyond being reachable at all (same as /api/config).
    Super Admin/Developer always see every menu, unconfigurable, and are
    never part of this mapping - see database.get_role_menus."""
    from backend.db import database
    try:
        return {"mapping": database.get_role_menus()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


class RoleMenusModel(BaseModel):
    mapping: dict
    user_id: Optional[int] = None


@app.post("/api/role-menus")
def save_role_menus(payload: RoleMenusModel):
    """Replace the whole role->menu mapping - Screen Access menu's Save
    button. Super Admin only: this controls who can reach every other
    screen (including this one), so a lower-privileged role must never be
    able to grant itself more access."""
    from backend.db import database
    _require_developer(payload.user_id)
    try:
        result = {"mapping": database.save_role_menus(payload.mapping, payload.user_id)}
        security.forget_user()
        return result
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


# Load / Post / Complete lifecycle. Each stage lists invoices at its source
# status(es) and advances the selected ones to its target status.
_LIFECYCLE = {
    "load":     {"from": ["READY TO LOAD", "REJECTED BY ACCOUNTS"], "to": "LOADED"},
    "post":     {"from": ["LOADED"],  "to": "POSTED"},
    "complete": {"from": ["POSTED"],  "to": "COMPLETED"},
}


_POST_ROLES = {"accounts", "admin", "super admin"}


def _require_post_access(user_id):
    """Raise 403 unless user_id is an active Accounts, Admin, or Super Admin
    user (the Post page's mark-as-posted and reject actions)."""
    from backend.db import database
    try:
        info = database.get_user_role(user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not info or not info["active"] or (info["role"] or "").lower() not in _POST_ROLES:
        raise HTTPException(status_code=403, detail="Accounts, Admin, or Super Admin access required.")


@app.get("/api/lifecycle/invoices")
def lifecycle_invoices(stage: str):
    """Invoices eligible for a lifecycle stage (load | post | complete)."""
    stage = (stage or "").lower()
    if stage not in _LIFECYCLE:
        raise HTTPException(status_code=400, detail="Unknown stage")
    from backend.db import database
    try:
        return {"invoices": database.invoices_by_statuses(
                    _LIFECYCLE[stage]["from"], active_only=True),
                "to": _LIFECYCLE[stage]["to"]}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


class LifecycleModel(BaseModel):
    stage: str
    header_ids: List[int]
    user_id: Optional[int] = None


@app.post("/api/lifecycle/advance")
def lifecycle_advance(payload: LifecycleModel):
    """Advance the selected invoices to a lifecycle stage's target status
    (Load→LOADED, Post→POSTED, Complete→COMPLETED) and move each PDF into its
    new status folder. Posted/Completed invoices are also archived into
    <Folder Path>/ALL_INVOICES as "<Invoice No.>_<Vendor Name>.pdf" (a copy,
    the original stays in its status folder). On Load, any invoice whose
    [No.] duplicates another invoice's is silently excluded from the
    advance (see database.advance_status) and reported back in
    'duplicate_no' so the caller can alert on it."""
    stage = (payload.stage or "").lower()
    if stage not in _LIFECYCLE:
        raise HTTPException(status_code=400, detail="Unknown stage")
    _require_not_viewer(payload.user_id)
    if stage == "post":
        _require_post_access(payload.user_id)
    spec = _LIFECYCLE[stage]
    from backend.db import database
    try:
        res = database.advance_status(
            payload.header_ids, spec["from"], spec["to"], payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    files = res.get("files", [])
    for fname in files:
        try:
            config_store.move_pdf_to_status(fname, spec["to"])
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()

    if spec["to"] in ("POSTED", "COMPLETED") and files:
        try:
            meta = {m["file_name"]: m for m in database.invoices_by_header_ids(res.get("header_ids", []))}
            for fname in files:
                m = meta.get(fname)
                if not m:
                    continue
                inv_no = config_store._safe_folder(m.get("invoice_no") or "NoInvoiceNo")
                vendor = config_store._safe_folder(m.get("vendor") or "UnknownVendor")
                ext = os.path.splitext(fname)[1] or ".pdf"
                dest_name = f"{inv_no}_{vendor}{ext}"
                new_src = os.path.join(config_store.status_folder(spec["to"]), fname)
                config_store.copy_pdf_to_all_invoices(new_src, dest_name)
        except Exception:  # noqa: BLE001 - archive copy is best-effort
            import traceback
            traceback.print_exc()

    return {"ok": True, "count": res.get("count", 0), "to": spec["to"],
            "duplicate_no": res.get("duplicate_no", [])}


class RejectModel(BaseModel):
    header_id: int
    remark: str
    user_id: Optional[int] = None


@app.post("/api/lifecycle/reject")
def lifecycle_reject(payload: RejectModel):
    """Accounts/Admin/Super Admin: reject one LOADED invoice, on the Post
    page, back to REJECTED BY ACCOUNTS with a required remark. The invoice
    reappears on the Load page (alongside READY TO LOAD) with the remark
    visible, for another attempt."""
    from backend.db import database
    _require_post_access(payload.user_id)
    remark = (payload.remark or "").strip()
    if not remark:
        raise HTTPException(status_code=400, detail="A remark is required to reject an invoice.")
    try:
        res = database.reject_invoice(payload.header_id, remark, payload.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not res:
        raise HTTPException(status_code=404, detail="Invoice not found")
    moved = ""
    if res.get("file_name"):
        try:
            moved = config_store.move_pdf_to_status(res["file_name"], "REJECTED BY ACCOUNTS")
        except Exception:  # noqa: BLE001 - file move is best-effort
            import traceback
            traceback.print_exc()
    return {"ok": True, "new_status": "REJECTED BY ACCOUNTS", "moved_to": moved}


@app.get("/api/batches/download")
def download_batch(request: Request, batch: str, doc_no: Optional[str] = None, entry_no: Optional[str] = None):
    """Rebuild the Excel for a batch from the 3 DB tables, on demand.
    Optional doc_no / entry_no override the Document No. / Entry No.
    sequence used in the export (Dashboard > Batches inputs) — see
    excel_export.renumber_batch."""
    from backend.db import database
    from backend.services import excel_export
    import tempfile

    name = (batch or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="batch is required")

    def _to_int(raw, field):
        raw = (raw or "").strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"{field} must be a whole number")

    start_doc_no = _to_int(doc_no, "doc_no")
    start_entry_no = _to_int(entry_no, "entry_no")

    locked = database.is_batch_locked(name)
    all_batches = database.list_batches()
    this_batch = next((b for b in all_batches if b.get("batch") == name), None)
    pending = (this_batch or {}).get("counts", {}).get("READY TO LOAD", 0)

    # A locked batch (something in it already Loaded/Posted/Completed/
    # Rejected) still refuses a download once there's nothing LEFT to
    # download - but if some invoices are still sitting at Ready to Load
    # (a partial Load: some of the batch was taken on to NAV, some wasn't),
    # the remaining ones must still be reachable. usp_FetchBatch already
    # only ever fetches invoices NOT YET past Ready to Load, so this can
    # never re-touch or re-mint a Document No./Entry No. for one that's
    # already Loaded+ - only the still-pending ones are ever exported or
    # renumbered here, regardless of the batch's own lock state.
    if locked and not pending:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Batch '{name}' has an invoice already Loaded, Excluded, "
                "Posted, Completed, or Rejected, and nothing left at Ready "
                "to Load - there's nothing left to download."
            ),
        )

    # An invoice still parked at Buyer Order No Doesn't Exist has nothing
    # usable for Navision yet - block the whole batch's download rather
    # than silently exporting it without a PO, or worse, minting it a
    # Document No. now that it'll need redone once the PO is fixed later.
    this_batch = next((b for b in all_batches if b.get("batch") == name), None)
    missing_po = (this_batch or {}).get("counts", {}).get("BUYER ORDER NO DOESN'T EXIST", 0)
    if missing_po:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Batch '{name}' has {missing_po} invoice(s) with no Buyer "
                "Order No. — kindly fill in the Buyer Order No before "
                "downloading this batch."
            ),
        )

    # A Data Mismatch invoice is missing a required field - block the whole
    # batch's download the same way a missing Buyer Order No does, rather
    # than silently exporting around it (and minting Document Nos. for the
    # rest) while it sits unresolved. The batch stays CREATED until every
    # Data Mismatch in it is cleared - resolving one moves it to whatever
    # status it now deserves (possibly still Data Mismatch, for a different
    # field) via the same re-upload/reprocess path as New Template/Excluded.
    missing_data = (this_batch or {}).get("counts", {}).get("DATA MISMATCH", 0)
    if missing_data:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Batch '{name}' has {missing_data} invoice(s) at Data "
                "Mismatch — kindly resolve the missing field(s) before "
                "downloading this batch."
            ),
        )

    # Batches on the same Document No. format must clear in creation
    # order: an earlier batch not yet fully
    # Loaded/Posted/Completed (ignoring its excluded invoices) blocks any
    # newer batch's download, so Document Nos. never get ahead of a batch
    # still pending - see database.list_batches's 'blocked_by'.
    blocked_by = next(
        (b.get("blocked_by", []) for b in all_batches if b.get("batch") == name),
        [],
    )
    if blocked_by:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Batch '{name}' can't be downloaded yet — the earlier "
                f"batch(es) {', '.join(blocked_by)} must be fully Loaded, "
                "Posted, or Completed first."
            ),
        )

    # Only one batch PER DOCUMENT NO. FORMAT may be mid-flight (Downloaded
    # or In Progress) - batches on a different format can be downloaded
    # side by side (see database.list_batches' busy_by).
    active_others = (this_batch or {}).get("busy_by", [])
    if active_others:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Batch(es) {', '.join(active_others)} still Downloaded/In "
                "Progress — take it to Loaded, Posted, or Completed before "
                f"downloading '{name}'."
            ),
        )

    try:
        sheet_data = database.fetch_batch(name, excel_export.sheet_columns())
    except ValueError as exc:
        # A Document No. collision against another batch (see
        # database._find_no_collision) - nothing was written, refuse the
        # download with a clear reason rather than a generic 500.
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    if not sheet_data["Purchase Header"]["rows"]:
        raise HTTPException(status_code=404, detail=f"Batch '{name}' not found")

    # database.fetch_batch() already wrote a real [No.]/[Entry No.] directly
    # (see _assign_document_numbers/_assign_entry_numbers) - the batch being
    # locked was already rejected above, so a custom doc_no/entry_no here is
    # a deliberate user override on top of that, persisted the same way
    # (overwriting what fetch_batch just auto-assigned).
    if start_doc_no is not None or start_entry_no is not None:
        excel_export.renumber_batch(sheet_data, start_doc_no, start_entry_no)
        doc_pairs = {
            row.get("Id"): row.get("No.", "")
            for row in sheet_data["Purchase Header"]["rows"]
            if row.get("Id") is not None
        } if start_doc_no is not None else {}
        entry_pairs = {
            row.get("Id"): row.get("Entry No.", "")
            for row in sheet_data["Reservation Entry"]["rows"]
            if row.get("Id") is not None
        } if start_entry_no is not None else {}
        try:
            # Check BOTH mappings before writing EITHER - write_document_numbers
            # and write_entry_numbers each commit independently, so without
            # this upfront check a Document No. write could succeed and
            # commit only for the paired Entry No. write to then collide,
            # leaving the Document No. change persisted despite the overall
            # request failing with "nothing was changed".
            database.precheck_number_collisions(doc_pairs, entry_pairs, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if start_doc_no is not None:
            try:
                database.write_document_numbers(doc_pairs, name)
            except ValueError as exc:
                # A custom-chosen number collides with another batch's -
                # nothing was written, refuse rather than export an Excel
                # with a Document No. that never actually got saved.
                raise HTTPException(status_code=400, detail=str(exc))
        if start_entry_no is not None:
            try:
                database.write_entry_numbers(entry_pairs, name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    # The first row's No./Entry No. - representative of this download's
    # whole minted range, since _assign_document_numbers/renumber_batch
    # number every row sequentially from here. Recorded so the Dashboard
    # can pre-fill its Document No./Entry No. boxes with what was last
    # used, and so Batch History shows what each download actually
    # produced, not just when it happened.
    ph_rows = sheet_data["Purchase Header"]["rows"]
    re_rows = sheet_data["Reservation Entry"]["rows"]
    doc_no_used = ph_rows[0].get("No.") if ph_rows else None
    entry_no_used = re_rows[0].get("Entry No.") if re_rows else None

    try:
        database.mark_batch_downloaded(
            name, user_id=request.scope.get("state", {}).get("user_id"),
            doc_no=doc_no_used, entry_no=entry_no_used)
    except Exception:  # noqa: BLE001 - best-effort, download still succeeds
        import traceback
        traceback.print_exc()

    # SERVICE/EXPENSES never have a real Reservation Entry row at all (see
    # excel_export._write_workbook's own skip_sheets) - drop that tab
    # entirely for their downloads instead of an always-empty one.
    skip_sheets = {"Reservation Entry"} if database.batch_invoice_type(name) in ("SERVICE", "EXPENSES") else None
    safe = "".join(c for c in name if c.isalnum() or c in ("-", "_")) or "batch"
    out_path = os.path.join(tempfile.gettempdir(), f"{safe}.xlsx")
    excel_export.build_workbook_from_sheets(sheet_data, out_path, skip_sheets=skip_sheets)

    return FileResponse(
        out_path,
        filename=f"{safe}.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/api/batches/history")
def batch_history(batch: str, user_id: Optional[int] = None):
    """Super Admin or Viewer: who/when downloaded this batch's Excel, and
    the Document No./Entry No. each download produced."""
    _require_developer_or_viewer(user_id)
    from backend.db import database
    try:
        return {"events": database.get_batch_download_history(batch)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/batches/export")
def export_batch(batch: str, user_id: Optional[int] = None):
    """Super Admin only: export a batch's EXISTING data to Excel exactly as
    currently persisted - only its Ready to Load invoices (see
    database.fetch_batch_readonly), with every Document No./Entry No.
    exactly as already stored (blank if the batch was never downloaded).
    Unlike /api/batches/download, this never mints a number, never locks/
    unlocks anything, and never marks the batch downloaded - a pure read,
    no write of any kind."""
    from backend.db import database
    from backend.services import excel_export
    import tempfile

    _require_developer(user_id)

    name = (batch or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="batch is required")

    try:
        sheet_data = database.fetch_batch_readonly(name, excel_export.sheet_columns())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    if not sheet_data["Purchase Header"]["rows"]:
        raise HTTPException(status_code=404, detail=f"Batch '{name}' has no Ready to Load invoice to export.")

    # SERVICE/EXPENSES never have a real Reservation Entry row at all (see
    # excel_export._write_workbook's own skip_sheets) - drop that tab
    # entirely for their downloads instead of an always-empty one.
    skip_sheets = {"Reservation Entry"} if database.batch_invoice_type(name) in ("SERVICE", "EXPENSES") else None
    safe = "".join(c for c in name if c.isalnum() or c in ("-", "_")) or "batch"
    out_path = os.path.join(tempfile.gettempdir(), f"{safe}_export.xlsx")
    excel_export.build_workbook_from_sheets(sheet_data, out_path, skip_sheets=skip_sheets)

    return FileResponse(
        out_path,
        filename=f"{safe}_export.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class BatchNameModel(BaseModel):
    batch: str
    user_id: Optional[int] = None


class UserIdOnlyModel(BaseModel):
    user_id: Optional[int] = None


@app.post("/api/batches/delete")
def delete_batch(payload: BatchNameModel, request: Request):
    """Super Admin only: soft-delete one batch (Dashboard's per-batch trash
    icon) - marks its tracker rows deleted rather than removing any record,
    see database.soft_delete_batch."""
    from backend.db import database

    _require_developer(payload.user_id)
    _require_not_live(request)
    name = (payload.batch or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="batch is required")
    try:
        affected = database.soft_delete_batch(name, payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not affected:
        raise HTTPException(status_code=404, detail=f"Batch '{name}' not found")
    return {"deleted": True}


@app.post("/api/batches/delete-all")
def delete_all_batches(payload: UserIdOnlyModel, request: Request):
    """Super Admin only: soft-delete every batch currently on the Dashboard
    (the "Delete All" button) - see database.soft_delete_all_batches."""
    from backend.db import database

    _require_developer(payload.user_id)
    _require_not_live(request)
    try:
        affected = database.soft_delete_all_batches(payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    return {"deleted": True, "affected": affected}


# ==========================================================================
# Reports menu (Super Admin only) - each report is a parameterless stored
# procedure (see database.REPORTS/run_report); this file never knows a
# report's own columns, just runs whichever one was asked for and hands
# back/exports its result generically.
# ==========================================================================

@app.get("/api/reports")
def list_reports(user_id: Optional[int] = None):
    """Super Admin or Viewer: the Reports menu's list screen - every
    registered report's key/name/description, nothing else."""
    _require_developer_or_viewer(user_id)
    from backend.db import database
    return {"reports": database.list_reports()}


def _run_report_or_404(key):
    from backend.db import database
    try:
        result = database.run_report(key)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if result is None:
        raise HTTPException(status_code=404, detail=f"Unknown report '{key}'")
    return result


@app.get("/api/reports/{key}/run")
def run_report(key: str, user_id: Optional[int] = None):
    """Super Admin or Viewer: one report's result, generically - {columns,
    rows} straight off its stored procedure (see database.run_report)."""
    _require_developer_or_viewer(user_id)
    return _run_report_or_404(key)


@app.get("/api/reports/{key}/export/excel")
def export_report_excel(key: str, user_id: Optional[int] = None):
    """Super Admin or Viewer: the same report result as /run, as an .xlsx."""
    from backend.db import database
    from backend.services import excel_export
    import tempfile

    _require_developer_or_viewer(user_id)
    result = _run_report_or_404(key)
    name = database.REPORTS[key]["name"]
    safe = "".join(c for c in key if c.isalnum() or c in ("-", "_")) or "report"
    out_path = os.path.join(tempfile.gettempdir(), f"{safe}.xlsx")
    excel_export.write_report_rows_workbook(result["columns"], result["rows"], out_path, name)

    return FileResponse(
        out_path,
        filename=f"{safe}.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/api/reports/{key}/export/pdf")
def export_report_pdf(key: str, user_id: Optional[int] = None):
    """Super Admin or Viewer: the same report result as /run, as a .pdf."""
    from backend.db import database
    from backend.services import report_pdf
    import tempfile

    _require_developer_or_viewer(user_id)
    result = _run_report_or_404(key)
    name = database.REPORTS[key]["name"]
    safe = "".join(c for c in key if c.isalnum() or c in ("-", "_")) or "report"
    out_path = os.path.join(tempfile.gettempdir(), f"{safe}.pdf")
    report_pdf.write_report_pdf(result["columns"], result["rows"], out_path, name)

    return FileResponse(out_path, filename=f"{safe}.pdf", media_type="application/pdf")


# ==========================================================================
# User Manual download (role-specific PDF, stamped with who downloaded it)
# ==========================================================================

MANUALS_DIR = os.path.join(BASE_DIR, "manuals")
_MANUAL_FILES = {
    "user": "PIIPS_User_Manual_User.pdf",
    "accounts": "PIIPS_User_Manual_Accounts.pdf",
    "admin": "PIIPS_User_Manual_Admin.pdf",
    "super admin": "PIIPS_User_Manual_Super_Admin.pdf",
}
_DEVELOPER_MANUAL_FILE = "PIIPS_Developer_Manual.pdf"
_DEPLOYMENT_GUIDE_FILE = "PIIPS_UAT_Deployment_Guide.pdf"
# "developer" is a legacy alias for "super admin" (pre-rename accounts),
# matching how the frontend treats the two roles as equivalent everywhere.
_SUPER_ADMIN_ROLES = {"super admin", "developer"}


def _stamp_and_serve(src_path, who, out_name):
    import tempfile
    import fitz

    if not os.path.isfile(src_path):
        raise HTTPException(status_code=404, detail="Manual file is missing on the server")

    doc = fitz.open(src_path)
    try:
        stamp = (f"Downloaded by {who['username']} ({who['role']}) on "
                 f"{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        for page in doc:
            page.insert_text(
                fitz.Point(28, page.rect.height - 18), stamp,
                fontsize=7.5, color=(0.4, 0.4, 0.4),
            )
        out_path = os.path.join(tempfile.gettempdir(), f"{out_name}_{who['username']}.pdf")
        doc.save(out_path, garbage=4, deflate=True)
    finally:
        doc.close()

    return FileResponse(out_path, filename=f"{out_name}.pdf", media_type="application/pdf")


@app.get("/api/manual/download")
def download_manual(user_id: int, kind: str = "user"):
    """A manual PDF, with a footer stamped on every page recording who
    downloaded it and when.

    kind='user' (default): the User Manual matching the requester's own
    role — there is no way to request a different role's manual than the
    caller's own.
    kind='developer': the full Developer Manual — Super Admin only.
    kind='deployment': the UAT/production Deployment Guide — Super Admin only.
    """
    from backend.db import database

    who = database.get_username_and_role(user_id)
    if not who:
        raise HTTPException(status_code=404, detail="User not found")

    role_key = (who.get("role") or "").strip().lower()

    if kind in ("developer", "deployment"):
        if role_key not in _SUPER_ADMIN_ROLES:
            raise HTTPException(
                status_code=403,
                detail=f"The {'Developer Manual' if kind == 'developer' else 'Deployment Guide'} is Super Admin only",
            )
        fname = _DEVELOPER_MANUAL_FILE if kind == "developer" else _DEPLOYMENT_GUIDE_FILE
        out_name = "PIIPS_Developer_Manual" if kind == "developer" else "PIIPS_UAT_Deployment_Guide"
        src_path = os.path.join(MANUALS_DIR, fname)
        return _stamp_and_serve(src_path, who, out_name)

    fname = _MANUAL_FILES.get(role_key)
    if not fname:
        raise HTTPException(
            status_code=404, detail=f"No manual available for role '{who.get('role')}'"
        )
    src_path = os.path.join(MANUALS_DIR, fname)
    return _stamp_and_serve(src_path, who, f"PIIPS_User_Manual_{who['role'].replace(' ', '_')}")


@app.get("/api/process/status/{job_id}")
def process_status(job_id: str, brief: bool = False):

    job = job_manager.get(job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Unknown job_id")

    return job.status_dict(brief=brief)


@app.get("/api/process/result/{job_id}")
def process_result(job_id: str):

    job = job_manager.get(job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Unknown job_id")

    return job.result_dict()


# ==========================================================================
# Input folder API  (open in Explorer / upload / list) — per template subpath
# ==========================================================================

def _input_subdir(subpath):
    """Resolve <Input>/<subpath> safely (no traversal outside Input)."""
    folders = _require_folders()
    base = os.path.abspath(folders["input"])
    parts = [p for p in (subpath or "").replace("\\", "/").split("/")
             if p and p not in (".", "..")]
    target = os.path.abspath(os.path.join(base, *parts))
    if target != base and not target.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Invalid target folder")
    return target


@app.get("/api/input/files")
def input_files(subpath: str = ""):
    """List files in <Input>/<subpath> (subpath = selected template)."""

    folder = _input_subdir(subpath)
    os.makedirs(folder, exist_ok=True)

    items = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            items.append({"name": name, "size": os.path.getsize(path)})

    return {"folder": folder, "files": items}


@app.get("/api/input/status-files")
def input_status_files(status: str, user_id: Optional[int] = None):
    """List files sitting in a status folder eligible for File Explorer's
    retry tabs (Unsupported / Pending In SF / Deleted) - same shape as
    /api/train/files' New_Format listing, just a different source folder.
    Deleted is Super Admin only (same gate as the Dashboard's own batch
    delete); Unsupported/Pending In SF are open to anyone with File
    Explorer access, same as the ordinary Upload tab."""
    status_u = (status or "").strip().upper()
    if status_u not in _RETRY_STATUS_FOLDERS:
        raise HTTPException(status_code=400, detail=f"Unsupported status: {status}")
    if status_u == "DELETED":
        _require_developer(user_id)
    else:
        _require_not_viewer(user_id)

    folder = config_store.status_folder(status_u, create=True)
    reasons = config_store.unsupported_reasons() if status_u == "UNSUPPORTED" else {}
    items = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and name.lower().endswith(ACCEPTED_EXTS):
            items.append({"name": name, "size": os.path.getsize(path),
                          "reason": reasons.get(name, "")})

    return {"folder": folder, "files": items}


class RetryFilesModel(BaseModel):
    status: str
    filenames: List[str]
    user_id: Optional[int] = None


@app.post("/api/input/retry")
def retry_input_files(payload: RetryFilesModel):
    """File Explorer's retry action for the Unsupported / Pending In SF /
    Deleted tabs: move each named file back into its original Input
    subfolder (recovered from tbl_InputFile_Log, since the file is now only
    known by name) and mark that upload-log row freshly INITIATED - the same
    end state an ordinary /api/input/upload leaves a new file in. Processing
    itself is NOT started here; like any other initiated file, it only runs
    once the user deliberately clicks Start Processing (so one retry call
    doesn't force a batch to begin without that choice, and doesn't collide
    with the one-job-at-a-time guard). For Pending In SF / Deleted this
    produces a fresh, independent header once processed; the old row is
    left exactly as it was."""
    from backend.db import database

    status_u = (payload.status or "").strip().upper()
    if status_u not in _RETRY_STATUS_FOLDERS:
        raise HTTPException(status_code=400, detail=f"Unsupported status: {payload.status}")
    if status_u == "DELETED":
        _require_developer(payload.user_id)
    else:
        _require_not_viewer(payload.user_id)

    retried, failed = [], []
    for name in payload.filenames or []:
        fn = os.path.basename(name or "")
        if not fn:
            continue
        log_row = database.latest_input_file_log(fn)
        if not log_row or not log_row.get("relpath"):
            failed.append({"file": fn, "reason":
                           "No upload record found for this file - re-upload it "
                           "normally via the Template picker instead."})
            continue
        dest, _already_there = config_store.move_pdf_to_input(fn, status_u, log_row["relpath"])
        if not dest:
            failed.append({"file": fn, "reason": f"File not found in the {status_u} folder."})
            continue
        try:
            database.mark_input_file_initiated(log_row["id"])
        except Exception as exc:  # noqa: BLE001
            failed.append({"file": fn, "reason": f"Database update failed: {exc}"})
            continue
        retried.append(fn)

    return {"retried": retried, "failed": failed}


@app.post("/api/input/upload")
def upload_input(subpath: str = "", user_id: Optional[int] = None,
                 files: List[UploadFile] = File(...)):
    """Upload PDF/image files into <Input>/<subpath> (selected template).
    Each saved file is logged as 'initiated' by the uploading user so the
    purchase tracker can attribute InitiatedBy once the file is processed."""

    from backend.db import database

    _require_not_viewer(user_id)
    folder = _input_subdir(subpath)
    os.makedirs(folder, exist_ok=True)

    # Relative path under Input, matching what the processor computes
    # (os.path.relpath(src, Input)) so the initiator can be resolved later.
    rel_base = "/".join(
        p for p in (subpath or "").replace("\\", "/").split("/") if p and p not in (".", "..")
    )

    def rel_for(name):
        return f"{rel_base}/{name}" if rel_base else name

    # Candidate (type-valid) files, and the ones rejected for bad type.
    candidates, results = [], []
    for f in files:
        name = os.path.basename(f.filename or "")
        if not name or not name.lower().endswith(ACCEPTED_EXTS):
            results.append({"file": f.filename or "", "status": "skipped",
                            "reason": "Unsupported file type"})
            continue
        candidates.append((name, rel_for(name), f))

    # Which of these were already initiated (uploaded) before, by anyone?
    already = {}
    if candidates:
        try:
            already = database.get_initiated_files([rel for _, rel, _ in candidates])
        except Exception:  # noqa: BLE001 - if the lookup fails, treat as none
            import traceback
            traceback.print_exc()

    saved, skipped, logged = [], [], []
    for name, rel, f in candidates:
        prev = already.get(rel)
        if prev:
            # Already initiated by someone earlier -> ignore, do not reload.
            who = prev.get("by_name") or (f"user {prev['by_id']}" if prev.get("by_id") else "another user")
            when = (prev.get("at") or "").replace("T", " ")[:19]
            results.append({
                "file": name, "status": "already_initiated",
                "reason": f"Already initiated by {who}" + (f" on {when}" if when else ""),
            })
            skipped.append(name)
            continue
        # New file -> load it and log the initiation.
        with open(os.path.join(folder, name), "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(name)
        logged.append({"FileName": name, "RelPath": rel})
        results.append({"file": name, "status": "loaded", "reason": "New file loaded"})

    if logged:
        try:
            database.log_input_files(logged, user_id)
        except Exception:  # noqa: BLE001 - logging must not fail the upload
            import traceback
            traceback.print_exc()

    return {"results": results, "saved": saved, "skipped": skipped}


# ==========================================================================
# Format training API
# ==========================================================================

@app.post("/api/train")
def train_start(user_id: Optional[int] = None):
    """Learn (merge) invoice formats from PDFs in the server New_Format folder.
    Super Admin only - the Training screen this action lives on is already
    restricted to Super Admin/Developer in ROLE_MENUS."""
    _require_developer(user_id)
    folders = _require_folders()

    # Back up the current model before training so a failed/partial run
    # can be rolled back.
    backup_name = FormatModel().backup()

    job, error = job_manager.start(
        folders["new_format"],
        folders["output"],
        trained_folder=folders["trained_format"],
        mode="train",
    )

    if error:
        _conflict(error)

    return {
        "job_id": job.job_id,
        "status": job.status,
        "mode": "train",
        "backup": backup_name,
    }


def _train_folder():
    """The New_Format folder (under the Folder Path) that training reads from."""
    folders = config_store.folders(create=True)
    return folders.get("new_format", "") if folders else ""


_VIEW_MEDIA = {
    ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".bmp": "image/bmp", ".webp": "image/webp",
}


@app.get("/api/train/files")
def train_files():
    """List the files in the New_Format folder that are waiting to be trained."""
    folder = _train_folder()
    items = []
    if folder and os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and name.lower().endswith(ACCEPTED_EXTS):
                items.append({"name": name, "size": os.path.getsize(path)})
    return {"folder": folder, "files": items}


def _missing_file_page(name):
    """What the PDF viewer shows when the file is no longer on disk (deleted
    or moved by hand): a readable message instead of raw {"detail": ...}."""
    import html
    from fastapi.responses import HTMLResponse
    safe = html.escape(os.path.basename(str(name or "")))
    return HTMLResponse(status_code=404, content=f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>PDF not available</title>
<style>
  html,body{{height:100%;margin:0}}
  body{{display:flex;align-items:center;justify-content:center;background:#f4f6f9;
        font-family:"Segoe UI",system-ui,sans-serif;color:#1f2937}}
  .box{{max-width:460px;text-align:center;padding:28px 32px;background:#fff;border:1px solid #e2e8f0;
        border-radius:12px;box-shadow:0 4px 18px rgba(15,23,42,.06)}}
  .ico{{font-size:34px;margin-bottom:6px}}
  h1{{font-size:17px;margin:0 0 8px}}
  p{{font-size:13.5px;line-height:1.5;color:#4b5563;margin:6px 0}}
  .file{{font-family:Consolas,monospace;font-size:12.5px;background:#f1f5f9;padding:3px 8px;border-radius:6px;
         display:inline-block;margin:4px 0 8px;word-break:break-all}}
</style></head>
<body><div class="box">
  <div class="ico">📄</div>
  <h1>This PDF is no longer available</h1>
  <div class="file">{safe}</div>
  <p>The file has been deleted or moved out of the PIIPS folders, so it cannot be shown.
     The invoice details saved in PIIPS are not affected.</p>
  <p>To view it again, ask your administrator to put the file back, or upload the PDF again.</p>
</div></body></html>""")


@app.get("/api/train/file")
def train_file(name: str):
    """Serve a New_Format file inline so it can be viewed in the browser."""
    folder = _train_folder()
    safe = os.path.basename(name or "")
    if not safe:
        raise HTTPException(status_code=400, detail="name is required")
    if not folder:
        return _missing_file_page(safe)
    path = os.path.abspath(os.path.join(folder, safe))
    # Only serve files directly inside the New_Format folder (no traversal).
    if os.path.dirname(path) != os.path.abspath(folder) or not os.path.isfile(path):
        return _missing_file_page(safe)
    media = _VIEW_MEDIA.get(os.path.splitext(safe)[1].lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, content_disposition_type="inline")


@app.get("/api/formats")
def list_formats():
    """Return the learned invoice formats."""

    return {"formats": FormatModel().formats}


@app.delete("/api/formats")
def clear_formats(user_id: Optional[int] = None):
    """Forget all trained formats (start clean). Super Admin only - wipes
    every vendor's learned format at once, and the Training screen this
    lives on is already Super Admin/Developer-only in ROLE_MENUS."""
    _require_developer(user_id)
    model = FormatModel()
    model.clear()
    return {"formats": [], "message": "All trained formats cleared"}


class RestoreModel(BaseModel):
    name: str
    user_id: Optional[int] = None


@app.get("/api/backups")
def list_backups():
    """List available model backups (newest first), plus the current live
    model so the UI can show it alongside the backups."""
    from datetime import datetime
    from backend.reading.format_model import MODEL_FILE

    model = FormatModel()
    current = {"formats": len(model.formats), "modified": ""}
    if os.path.exists(MODEL_FILE):
        current["modified"] = datetime.fromtimestamp(
            os.path.getmtime(MODEL_FILE)
        ).strftime("%Y-%m-%d %H:%M:%S")

    return {"backups": FormatModel.list_backups(), "current": current}


@app.post("/api/backups/restore")
def restore_backup(payload: RestoreModel):
    """Restore a chosen model backup. Super Admin only - can silently
    discard every format learned since the chosen backup."""
    _require_developer(payload.user_id)
    model = FormatModel()
    try:
        model.restore(payload.name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Backup not found")

    return {
        "restored": payload.name,
        "formats": model.formats,
        "message": f"Restored {payload.name}",
    }


# ==========================================================================
# Field mapping API  (JSON fields -> Excel columns)
# ==========================================================================

class MappingModel(BaseModel):
    mapping: dict
    user_id: Optional[int] = None


@app.get("/api/mapping")
def get_mapping():
    """Excel columns per sheet, available JSON fields, and saved mapping."""
    from backend.services import excel_export
    return {
        "columns": excel_export.sheet_columns(),
        "fields": excel_export.available_fields(),
        "mapping": excel_export.load_mapping(),
    }


@app.post("/api/mapping")
def save_mapping(payload: MappingModel):
    from backend.services import excel_export
    _require_not_viewer(payload.user_id)
    return {"mapping": excel_export.save_mapping(payload.mapping, payload.user_id)}


# ==========================================================================
# Field (Excel column) management API  (create / reorder / delete)
# ==========================================================================

class FieldsModel(BaseModel):
    columns: dict
    user_id: Optional[int] = None


@app.get("/api/fields")
def get_fields():
    """Effective columns per sheet, plus the original template columns."""
    from backend.services import excel_export
    from backend.db import template_store

    columns = excel_export.sheet_columns()
    mapping = excel_export.load_mapping()

    # A column can be reused across many templates with no single "this
    # invoice's" value to check (unlike the Template edit screen, which
    # only ever looks at the one template being edited) - so "Template" is
    # downgraded to "None" here only when NOT ONE currently-saved template
    # has a non-blank static value for it. Otherwise every unmapped column
    # would show "Template" regardless of whether anything actually uses it.
    templates = template_store.load()["Static_Values"].values()

    def has_any_static(sheet, col):
        return any((t.get(sheet) or {}).get(col, "").strip() for t in templates)

    sources = {}
    for sheet, cols in columns.items():
        sources[sheet] = {}
        for col in cols:
            source = excel_export.field_source(sheet, col, mapping)
            if source == "Template" and not has_any_static(sheet, col):
                source = "None"
            sources[sheet][col] = source
    return {
        "columns": columns,
        "template": excel_export.template_columns(),
        "sources": sources,
    }


@app.post("/api/fields")
def save_fields(payload: FieldsModel):
    """Save customized column lists {sheet: [columns]} (order matters)."""
    from backend.services import excel_export
    _require_not_viewer(payload.user_id)
    return {"columns": excel_export.save_columns(payload.columns, payload.user_id)}


# ==========================================================================
# Business templates API  (entity + name + static values, folder-checked)
# ==========================================================================

class TemplateModel(BaseModel):
    entity: str
    invoice_type: str
    name: str
    po_format: Optional[str] = ""
    static: dict = {}
    user_id: Optional[int] = None
    # Set only when renaming an existing template (Template Edit screen's
    # Template name field) - the key it's being renamed FROM.
    original_key: Optional[str] = None
    allow_scanned_pdfs: bool = False
    # The template's vendors are not GST registered: saved under the
    # UnRegistered level (PT\\SERVICE\\UnRegistered\\Outlocation).
    gst_unregistered: bool = False


class TemplateKeyModel(BaseModel):
    key: str
    user_id: Optional[int] = None


@app.get("/api/templates")
def get_templates():
    from backend.db import template_store
    from backend.services import excel_export

    columns = excel_export.sheet_columns()
    mapping = excel_export.load_mapping()
    sources = {
        sheet: {col: excel_export.field_source(sheet, col, mapping) for col in cols}
        for sheet, cols in columns.items()
    }
    return {
        "entities": template_store.ENTITIES,
        "invoice_types": template_store.INVOICE_TYPES,
        "sheets": template_store.SHEETS,
        "columns": columns,
        "mapping": mapping,
        "sources": sources,
        "templates": template_store.load()["Static_Values"],
    }


@app.post("/api/templates")
def save_template(payload: TemplateModel):
    from backend.db import template_store
    _require_not_viewer(payload.user_id)
    try:
        key, folder = template_store.save_template(
            payload.entity, payload.invoice_type, payload.name, payload.po_format,
            payload.static, payload.user_id, original_key=payload.original_key,
            allow_scanned_pdfs=payload.allow_scanned_pdfs,
            gst_unregistered=payload.gst_unregistered,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"key": key, "folder": folder}


@app.post("/api/templates/delete")
def delete_template(payload: TemplateKeyModel):
    from backend.db import template_store
    _require_not_viewer(payload.user_id)
    try:
        return {"deleted": template_store.delete_template(payload.key, payload.user_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/templates/activate")
def activate_template(payload: TemplateKeyModel):
    from backend.db import template_store
    _require_not_viewer(payload.user_id)
    return {"activated": template_store.activate_template(payload.key, payload.user_id)}


@app.get("/api/templates/history")
def template_history(key: str):
    """Who activated/deactivated this template and when - a query param
    (not a path segment) since a template key contains backslashes."""
    from backend.db import database
    try:
        return {"events": database.get_template_history(key)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


# ==========================================================================
# Authentication API
# ==========================================================================

class LoginModel(BaseModel):
    username: str
    password: str


class ForgotPasswordModel(BaseModel):
    # Several accounts can share one email address, so the form asks for the
    # username AND the email and matches the pair. `username_or_email` is the
    # older single-field form, still accepted.
    username: Optional[str] = ""
    email: Optional[str] = ""
    username_or_email: Optional[str] = ""


class ChangePasswordModel(BaseModel):
    user_id: int
    current_password: str
    new_password: str


def _base_url(request: Request):
    """The app's own public-facing base URL. Prefers the Origin/Referer
    header sent by the caller's browser - that reflects the actual URL the
    admin is signed in on (e.g. https://piips.precisionit.co.in:8010) -
    over request.base_url, which reflects Uvicorn's own view of itself
    behind the IIS reverse proxy (http://127.0.0.1:8000) and is wrong
    unless IIS forwards proxy headers that Uvicorn is configured to trust,
    which it isn't here. Falls back to request.base_url for non-browser
    callers with neither header. Works unmodified on localhost/UAT/Live -
    never hard-coded."""
    origin = request.headers.get("origin")
    if origin:
        return origin.rstrip("/")
    referer = request.headers.get("referer")
    if referer:
        from urllib.parse import urlsplit
        parts = urlsplit(referer)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    return str(request.base_url).rstrip("/")


def _client_ip(request: Request):
    """The caller's address for throttling. Behind the IIS reverse proxy every
    request arrives from the proxy's own (loopback/private) address, which
    would make ALL users share one throttle bucket - so when the direct peer
    is a proxy on this machine/LAN, take the first X-Forwarded-For hop."""
    peer = (request.client.host if request.client else "") or "unknown"
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        import ipaddress
        try:
            addr = ipaddress.ip_address(peer)
            if addr.is_loopback or addr.is_private:
                return forwarded
        except ValueError:
            pass
    return peer


@app.post("/api/login")
def api_login(payload: LoginModel, request: Request):
    from backend.db import database
    username = (payload.username or "").strip()
    # Slow password guessing: 10 attempts / 15 min per client + username.
    throttle_key = f"login:{_client_ip(request)}:{username.lower()}"
    if security.throttled(throttle_key, 10, 15 * 60):
        raise HTTPException(
            status_code=429,
            detail="Too many sign-in attempts. Please wait a few minutes and try again.",
        )
    try:
        user = database.authenticate(username, payload.password or "")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password, or the account is inactive.",
        )
    security.clear_attempts(throttle_key)
    database.record_login(user["user_id"])
    return {**user, "token": security.issue_token(user["user_id"])}

@app.post("/api/logout")
def api_logout(request: Request):
    """Sign the caller out: stamp the logout time, mark them offline and make
    their token unusable."""
    from backend.db import database
    state = request.scope.get("state", {})
    database.record_logout(state.get("user_id"))
    if state.get("token"):
        security.revoke_token(state["token"])
    return {"ok": True}



@app.post("/api/forgot-password")
def api_forgot_password(payload: ForgotPasswordModel, request: Request):
    """Self-service password reset: email a new auto-generated password to
    the account's registered address. Always returns the same generic
    response regardless of whether the account exists, so this endpoint
    can't be used to enumerate valid usernames/emails."""
    from backend.db import database
    from backend.services import mailer

    username = (payload.username or "").strip()
    email = (payload.email or "").strip()
    legacy = (payload.username_or_email or "").strip()
    if legacy and not username and not email:
        if "@" in legacy:
            email = legacy
        else:
            username = legacy
    name_or_email = username or email
    generic = {"ok": True, "message": "If that account exists, a new password has been emailed to it."}
    if not name_or_email:
        return generic
    # Nobody may keep resetting (and mailing) other people's passwords:
    # 5 requests / hour per client, and 3 / hour per target account.
    if (security.throttled(f"forgot:{_client_ip(request)}", 5, 3600)
            or security.throttled(f"forgot-target:{name_or_email.lower()}", 3, 3600)):
        raise HTTPException(
            status_code=429,
            detail="Too many password-reset requests. Please try again later.",
        )

    try:
        if username:
            # The account is named: an email given alongside it must be that
            # account's own, so one shared address can't reset a neighbour.
            user = database.get_user(username)
            if user and email and (user.get("Email") or "").strip().lower() != email.lower():
                user = None
        else:
            matches = database.get_users_by_email(email)
            if len(matches) > 1:
                # Same address on several accounts and no username given: don't
                # guess which one - mail the address its usernames so the owner
                # can ask again with the username.
                names = ", ".join(m["UserName"] for m in matches if m["IsActive"])
                if names:
                    try:
                        mailer.send_mail(
                            email, "Your PIIPS usernames",
                            "<p>Several PIIPS accounts use this email address: <b>"
                            + names + "</b>.</p><p>On the Forgot password screen, enter the "
                            "username you need together with this email address.</p>")
                    except mailer.MailError:
                        pass
                return generic
            user = matches[0] if matches else None
    except Exception:  # noqa: BLE001
        return generic

    if not user or not user["IsActive"] or not user.get("Email"):
        # The caller always gets the same reply (no account enumeration); the
        # reason is logged for whoever runs the server.
        print(f"[forgot-password] no reset sent: no active account with an email "
              f"for username={username!r} email={email!r}")
        return generic

    temp_password = database.generate_temp_password()
    try:
        database.reset_password(user["UserName"], temp_password, force_change=True)
    except Exception:  # noqa: BLE001
        return generic

    try:
        mailer.send_mail(
            user["Email"], "Your PIIPS password was reset",
            mailer.password_reset_email_html(user["UserName"], temp_password, _base_url(request)),
        )
    except mailer.MailError as exc:
        # Same reply either way - the password WAS reset - but say why the mail
        # never arrived (SMTP not configured / login refused / unreachable).
        print(f"[forgot-password] password reset for {user['UserName']!r} but the email "
              f"could not be sent: {exc}")

    return generic


@app.post("/api/change-password")
def api_change_password(payload: ChangePasswordModel):
    """Change a user's own password (requires the current one) - used both
    for the forced first-login change and a normal self-service change."""
    from backend.db import database
    user = database.get_user_by_id(payload.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")
    if not database.verify_password(payload.current_password or "", user["Password"] or ""):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    if (payload.new_password or "").strip().lower() == (user["UserName"] or "").strip().lower():
        raise HTTPException(status_code=400, detail="Your new password can't be the same as your username.")
    try:
        database.reset_password(user["UserName"], payload.new_password, force_change=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    return {"ok": True}


# ==========================================================================
# User management API
# ==========================================================================

class UserCreateModel(BaseModel):
    username: str
    email: Optional[str] = None
    user_type_id: int
    created_by: Optional[int] = None
    # Viewer accounts only: a Super Admin assigns the password directly
    # instead of one being auto-generated and emailed - see api_create_user.
    password: Optional[str] = None
    full_name: Optional[str] = None


class UserActiveModel(BaseModel):
    user_id: int
    is_active: bool
    modified_by: Optional[int] = None


class UserResetPasswordModel(BaseModel):
    user_id: int          # the acting admin/super admin
    target_user_id: int   # whose password is being reset
    new_password: Optional[str] = None   # None = auto-generate


class UserUpdateModel(BaseModel):
    user_id: int          # the acting admin/super admin
    target_user_id: int   # who is being updated
    full_name: Optional[str] = None
    email: Optional[str] = None
    user_type_id: int
    new_password: Optional[str] = None   # blank = keep the current password


class UserChangeTypeModel(BaseModel):
    user_id: int          # the acting admin/super admin
    target_user_id: int   # whose role is being changed
    new_user_type_id: int


def _email_result(email_sent, email_error):
    return {"email_sent": email_sent, "email_error": email_error}


@app.get("/api/users")
def api_list_users():
    from backend.db import database
    try:
        return {
            "users": database.list_users(),
            "user_types": database.list_user_types(),
        }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/users/{target_user_id}/login-history")
def api_user_login_history(target_user_id: int, user_id: Optional[int] = None):
    """One user's login/logout history - Super Admin only, same as the
    User Management screen's own History button."""
    _require_developer(user_id)
    from backend.db import database
    try:
        return {"events": database.get_user_login_history(target_user_id)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.post("/api/users")
def api_create_user(payload: UserCreateModel, request: Request):
    """Create a user. Normally the admin never chooses a password - one is
    always auto-generated and emailed to the address given here. A Viewer
    account is the one exception: it's set up directly by a Super Admin
    with a password of their choosing, no email required, and no welcome
    email sent (see the Viewer-specific rules noted inline below)."""
    from backend.db import database
    from backend.services import mailer

    _require_not_viewer(payload.created_by)
    name = (payload.username or "").strip()
    email = (payload.email or "").strip()
    type_name = next(
        (t["name"] for t in database.list_user_types() if t["id"] == payload.user_type_id), ""
    )
    is_viewer = type_name.strip().lower() == "viewer"

    if not name:
        raise HTTPException(status_code=400, detail="Employee Code is required.")
    if is_viewer:
        # A Viewer's password is assigned directly by the Super Admin
        # creating it, not auto-generated and emailed - there's no welcome
        # email to send, so no email address is required either. The usual
        # complexity policy is skipped too: a Viewer account is commonly
        # set up with a simple, memorable convention (e.g. the employee
        # code as-is), and it's read-only with no email recovery path
        # anyway, unlike a self-service account's own password.
        if not payload.password:
            raise HTTPException(status_code=400, detail="A password is required for a Viewer account.")
    else:
        if not email:
            raise HTTPException(status_code=400, detail="Employee Code and email are required.")
        if "@" not in email or "." not in email.split("@")[-1]:
            raise HTTPException(status_code=400, detail="Enter a valid email address.")

    try:
        # Viewer: the Super Admin's own chosen password (kept). Everyone else:
        # the initial password is simply the username - the user MUST replace
        # it at their first login (must_change_password), so it only ever
        # works once, until they set their own under the full policy.
        temp_password = database.create_user(
            name, payload.user_type_id, email or None, payload.created_by,
            password=payload.password if is_viewer else name,
            force_change=None if is_viewer else True,
            full_name=payload.full_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    if is_viewer:
        return {"ok": True, "email_sent": False, "email_error": None}

    created = database.get_user(name)
    user_type_name = (created or {}).get("UserTypeName", "")

    email_sent, email_error = True, None
    try:
        mailer.send_mail(
            email, "Your PIIPS account is ready",
            mailer.welcome_email_html(name, temp_password, _base_url(request), user_type_name),
        )
    except mailer.MailError as exc:
        email_sent, email_error = False, str(exc)

    return {"ok": True, **_email_result(email_sent, email_error)}


@app.post("/api/users/active")
def api_set_user_active(payload: UserActiveModel, request: Request):
    from backend.db import database
    from backend.services import mailer

    _require_not_viewer(payload.modified_by)
    try:
        user = database.get_user_by_id(payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    if not payload.is_active:
        if payload.modified_by == payload.user_id:
            raise HTTPException(
                status_code=403,
                detail="You can't deactivate your own account.",
            )
        if user and user["UserName"] == database.DEFAULT_SUPER_ADMIN_USERNAME:
            raise HTTPException(
                status_code=403,
                detail=f"'{database.DEFAULT_SUPER_ADMIN_USERNAME}' is the account guaranteed to "
                       "always be available and can't be deactivated.",
            )

    try:
        database.set_user_active(payload.user_id, payload.is_active, payload.modified_by)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    security.forget_user(payload.user_id)

    # A Viewer account is set up by a Super Admin directly (no email on
    # file is even required for one - see api_create_user), so there's no
    # activation/deactivation notice to send either.
    is_viewer = (user or {}).get("UserTypeName", "").strip().lower() == "viewer"

    email_sent, email_error = False, None
    if user and user.get("Email") and not is_viewer:
        html = (
            mailer.activation_email_html(user["UserName"], _base_url(request))
            if payload.is_active
            else mailer.deactivation_email_html(user["UserName"], _base_url(request))
        )
        try:
            mailer.send_mail(user["Email"], "Your PIIPS account status changed", html)
            email_sent = True
        except mailer.MailError as exc:
            email_error = str(exc)

    return {"ok": True, **_email_result(email_sent, email_error)}


@app.post("/api/users/reset-password")
def api_admin_reset_password(payload: UserResetPasswordModel, request: Request):
    """Admin-triggered password reset/assignment for another user (distinct
    from the self-service /api/forgot-password). A Super Admin may target
    anyone, including themselves. An Admin may target only plain User/
    Accounts accounts - never themselves, another Admin, or a Super Admin.
    `new_password` lets the caller assign a specific password directly
    (e.g. the User Management "Change Password" form); omitted, one is
    auto-generated (the per-row "Reset password" action). Either way the
    target must change it on next login, and it's emailed to them."""
    from backend.db import database
    from backend.services import mailer

    caller_role = database.get_user_role(payload.user_id)
    if not caller_role or not caller_role["active"] or caller_role["role"].lower() not in ("admin", "super admin"):
        raise HTTPException(status_code=403, detail="Admin access required.")
    is_super_admin = caller_role["role"].lower() == "super admin"

    target = database.get_user_by_id(payload.target_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    if not is_super_admin:
        target_role = database.get_user_role(payload.target_user_id)
        target_role_name = (target_role["role"] or "").lower() if target_role else ""
        if (payload.target_user_id == payload.user_id
                or target_role_name in ("admin", "super admin")):
            raise HTTPException(
                status_code=403,
                detail="Admins can only change the password of a regular User/Accounts account "
                       "- not their own, another Admin's, or a Super Admin's.",
            )

    target_is_viewer = (target.get("UserTypeName") or "").strip().lower() == "viewer"
    if payload.new_password:
        if is_super_admin:
            # A Super Admin may give ANY user any password of their choosing
            # (no complexity rules - just not empty); the user replaces it under
            # the normal policy at their next login.
            if not payload.new_password.strip() or len(payload.new_password) > 128:
                raise HTTPException(status_code=400, detail="Enter a password (1-128 characters).")
        else:
            try:
                database.validate_password_policy(payload.new_password)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        new_password = payload.new_password
        initial = is_super_admin
    else:
        # Back to the initial credential: password = username, change forced
        # at the next login.
        new_password = target["UserName"]
        initial = True

    try:
        # A Viewer account is a fixed credential the Super Admin hands out (no
        # forced change, same as when it is created); everyone else must
        # change the password at next login.
        database.reset_password(target["UserName"], new_password,
                                force_change=not (is_super_admin and payload.new_password and target_is_viewer),
                                modified_by=payload.user_id, check_policy=not initial)
    except ValueError as exc:      # e.g. Sadmin's password is fixed
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    email_sent, email_error = False, None
    if target.get("Email"):
        try:
            mailer.send_mail(
                target["Email"], "Your PIIPS password was reset",
                mailer.password_reset_email_html(target["UserName"], new_password, _base_url(request)),
            )
            email_sent = True
        except mailer.MailError as exc:
            email_error = str(exc)

    return {"ok": True, **_email_result(email_sent, email_error)}


@app.post("/api/users/change-type")
def api_admin_change_user_type(payload: UserChangeTypeModel):
    """Admin-triggered role change for an existing user, mirroring
    /api/users/reset-password's exact permission rule: a Super Admin may
    retarget anyone (including themselves) to any role. An Admin may only
    retarget a plain User/Accounts account - never themselves, another
    Admin, or a Super Admin - AND may only assign them another plain
    User/Accounts role (never promote anyone to Admin/Super Admin)."""
    from backend.db import database

    caller_role = database.get_user_role(payload.user_id)
    if not caller_role or not caller_role["active"] or caller_role["role"].lower() not in ("admin", "super admin"):
        raise HTTPException(status_code=403, detail="Admin access required.")
    is_super_admin = caller_role["role"].lower() == "super admin"

    target = database.get_user_by_id(payload.target_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    types = {t["id"]: t["name"] for t in database.list_user_types()}
    new_type_name = (types.get(payload.new_user_type_id) or "").lower()
    if not new_type_name:
        raise HTTPException(status_code=400, detail="Unknown user type.")

    if not is_super_admin:
        target_role_name = (target.get("UserTypeName") or "").lower()
        if (payload.target_user_id == payload.user_id
                or target_role_name in ("admin", "super admin")):
            raise HTTPException(
                status_code=403,
                detail="Admins can only change the role of a regular User/Accounts account "
                       "- not their own, another Admin's, or a Super Admin's.",
            )
        if new_type_name in ("admin", "super admin"):
            raise HTTPException(
                status_code=403,
                detail="Admins can only assign the User or Accounts role - promoting to "
                       "Admin or Super Admin requires a Super Admin.",
            )

    try:
        database.set_user_type(payload.target_user_id, payload.new_user_type_id, payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    security.forget_user(payload.target_user_id)

    return {"ok": True, "user_type_name": types[payload.new_user_type_id]}


@app.post("/api/users/update")
def api_admin_update_user(payload: UserUpdateModel, request: Request):
    """Update an existing user's Employee Name, email, type and - only when
    one is entered - password. Same permission rule as reset-password and
    change-type: a Super Admin may update anyone; an Admin only accounts that
    are not their own, another Admin's or a Super Admin's, and may not promote.
    The Employee Code is the login id and is never changed here."""
    from backend.db import database
    from backend.services import mailer

    caller_role = database.get_user_role(payload.user_id)
    if not caller_role or not caller_role["active"] or caller_role["role"].lower() not in ("admin", "super admin"):
        raise HTTPException(status_code=403, detail="Admin access required.")
    is_super_admin = caller_role["role"].lower() == "super admin"

    target = database.get_user_by_id(payload.target_user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    types = {t["id"]: t["name"] for t in database.list_user_types()}
    new_type = (types.get(payload.user_type_id) or "").strip().lower()
    if not new_type:
        raise HTTPException(status_code=400, detail="Unknown user type.")

    if not is_super_admin:
        if (payload.target_user_id == payload.user_id
                or (target.get("UserTypeName") or "").strip().lower() in ("admin", "super admin")):
            raise HTTPException(
                status_code=403,
                detail="Admins can only update a regular user's account - not their own, "
                       "another Admin's, or a Super Admin's.",
            )
        if new_type in ("admin", "super admin"):
            raise HTTPException(
                status_code=403,
                detail="Promoting to Admin or Super Admin requires a Super Admin.",
            )

    full_name = (payload.full_name or "").strip()
    email = (payload.email or "").strip()
    if len(full_name) > 200 or len(email) > 200:
        raise HTTPException(status_code=400, detail="Employee Name and email can't exceed 200 characters.")
    if email:
        if re.search(r"\s", email) or not re.fullmatch(r"[^@]+@[^@]+\.[^@]+", email):
            raise HTTPException(status_code=400, detail="Enter a valid email address.")
    elif new_type != "viewer":
        raise HTTPException(status_code=400, detail="Email is required.")

    new_password = payload.new_password or None
    is_default_admin = target["UserName"] == database.DEFAULT_SUPER_ADMIN_USERNAME
    if is_default_admin and (new_password or payload.user_type_id != target["UserTypeID"]):
        raise HTTPException(
            status_code=400,
            detail=f"The password and user type of '{target['UserName']}' are fixed and can't be changed.",
        )
    if new_password:
        if is_super_admin:
            if not new_password.strip() or len(new_password) > 128:
                raise HTTPException(status_code=400, detail="Enter a password (1-128 characters).")
        else:
            try:
                database.validate_password_policy(new_password)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    try:
        database.update_user(
            payload.target_user_id, full_name, email, payload.user_type_id, new_password,
            # A Viewer's password is a fixed credential a Super Admin hands out.
            force_change=not (is_super_admin and new_type == "viewer"),
            modified_by=payload.user_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    security.forget_user(payload.target_user_id)

    # Not entity "USER": those rows are the login/logout history. The password
    # itself is never logged.
    changed = ["name/email/type saved"] + (["password changed"] if new_password else [])
    database.log_event("USER_UPDATED", user_id=payload.user_id, entity="USERADMIN",
                       detail=f"{target['UserName']}: {', '.join(changed)}")

    # Notify only about a new password - None = no mail was due.
    email_sent, email_error = None, None
    if new_password and email:
        try:
            mailer.send_mail(
                email, "Your PIIPS password was reset",
                mailer.password_reset_email_html(target["UserName"], new_password, _base_url(request)),
            )
            email_sent = True
        except mailer.MailError as exc:
            email_sent, email_error = False, str(exc)

    return {"ok": True, **_email_result(email_sent, email_error)}


class MailSettingsModel(BaseModel):
    user_id: Optional[int] = None
    username: str
    email: str
    password: Optional[str] = None   # blank/None = keep existing
    smtp_host: str
    smtp_port: int


@app.get("/api/mail-settings")
def get_mail_settings_api(user_id: Optional[int] = None):
    from backend.db import database
    _require_developer(user_id)
    s = database.get_mail_settings()
    if not s:
        return {"username": "", "email": "", "smtp_host": "", "smtp_port": 587, "password_set": False}
    return {
        "username": s["UserName"], "email": s["EmailID"],
        "smtp_host": s["SMTPHost"], "smtp_port": s["SMTPPort"],
        "password_set": bool(s["Password"]),
    }


@app.post("/api/mail-settings")
def save_mail_settings_api(payload: MailSettingsModel):
    from backend.db import database
    import smtplib

    _require_developer(payload.user_id)

    username = (payload.username or "").strip()
    email = (payload.email or "").strip()
    host = (payload.smtp_host or "").strip()
    if not username or not email or not host or not payload.smtp_port:
        raise HTTPException(status_code=400, detail="Username, email, SMTP host and port are required.")

    password = payload.password
    current = database.get_mail_settings()
    test_password = password if password else (current["Password"] if current else "")
    if not test_password:
        raise HTTPException(status_code=400, detail="Password is required.")

    try:
        with smtplib.SMTP(host, int(payload.smtp_port), timeout=15) as smtp:
            smtp.starttls()
            smtp.login(email, test_password)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not connect: {exc}")

    database.save_mail_settings(username, email, password, host, payload.smtp_port)
    return {"ok": True}


# ==========================================================================
# Announcements (Super Admin only) - site-wide notices for every user
# ==========================================================================

ANNOUNCEMENT_MEDIA_DIR = os.path.join(BASE_DIR, "announcement_media")
os.makedirs(ANNOUNCEMENT_MEDIA_DIR, exist_ok=True)
_ANNOUNCEMENT_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp")


@app.get("/api/announcements/active")
def api_active_announcements():
    """Announcements every logged-in user should currently see - no role
    gate, any authenticated session can call this."""
    from backend.db import database
    try:
        return {"announcements": database.get_active_announcements()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.get("/api/announcements")
def api_list_announcements(user_id: Optional[int] = None):
    """All announcements, including expired/stopped (Super Admin management view)."""
    from backend.db import database
    _require_developer(user_id)
    try:
        return {"announcements": database.list_announcements()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")


@app.post("/api/announcements")
def api_create_announcement(
    request: Request,
    title: str = Form(...),
    body_text: str = Form(""),
    video_url: str = Form(""),
    end_datetime: str = Form(...),   # "YYYY-MM-DDTHH:MM" from <input type="datetime-local">
    user_id: Optional[int] = Form(None),
    image: Optional[UploadFile] = File(None),
):
    """Create a site-wide announcement (Super Admin only). Content is
    flexible - plain text, an optional uploaded image (a screenshot, a
    QR code, whatever), and/or an optional video URL, all shown together
    in the notification banner every user sees until end_datetime passes
    or a Super Admin stops it early."""
    from backend.db import database

    # Multipart forms aren't inspected by the auth middleware - take the
    # acting user from the verified token instead of the client-sent field.
    user_id = request.scope["state"]["user_id"]
    _require_developer(user_id)

    title = title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required.")
    if not end_datetime:
        raise HTTPException(status_code=400, detail="End date/time is required.")
    end_dt = end_datetime.replace("T", " ")
    if len(end_dt) == 16:   # "YYYY-MM-DD HH:MM" -> add seconds
        end_dt += ":00"

    image_path = None
    if image is not None and image.filename:
        ext = os.path.splitext(image.filename)[1].lower()
        if ext not in _ANNOUNCEMENT_IMAGE_EXTS:
            raise HTTPException(status_code=400, detail=f"Unsupported image type: {ext or '(none)'}")
        stored_name = f"{uuid.uuid4().hex}{ext}"
        dest = os.path.join(ANNOUNCEMENT_MEDIA_DIR, stored_name)
        with open(dest, "wb") as f:
            shutil.copyfileobj(image.file, f)
        image_path = stored_name

    try:
        new_id = database.create_announcement(
            title, body_text.strip() or None, image_path, video_url.strip() or None, end_dt, user_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    return {"ok": True, "id": new_id}


class AnnouncementStopModel(BaseModel):
    user_id: Optional[int] = None


@app.post("/api/announcements/{announcement_id}/stop")
def api_stop_announcement(announcement_id: int, payload: AnnouncementStopModel):
    """Stop/remove an announcement immediately (Super Admin only)."""
    from backend.db import database
    _require_developer(payload.user_id)
    try:
        n = database.stop_announcement(announcement_id, payload.user_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Database error: {exc}")
    if not n:
        raise HTTPException(status_code=404, detail="Announcement not found.")
    return {"ok": True}

# ---------------------------------------------------------------- PIIPS GPT chat
# PIIPS GPT is a separate application (its own API on this server). PIIPS calls
# it with PIIPS's own company key, kept in config.json under "gpt_api":
#   {"url": "http://127.0.0.1:8770", "key": "<PIIPS key from PIIPS GPT>"}
# The key never reaches the browser. GPT shows PIIPS users only global data and
# what PIIPS itself taught it.

class GptAsk(BaseModel):
    text: str
    chat: Optional[str] = None     # the browser's chat id ("New chat" makes a new one)


class GptConfig(BaseModel):
    user_id: int
    enabled: Optional[bool] = None
    ask_url: Optional[str] = None       # Cortex "ask a question" API
    new_url: Optional[str] = None       # Cortex "open a chat / mint a new chat id" API
    refresh_url: Optional[str] = None   # Cortex "start a new chat (refresh the id)" API
    url: Optional[str] = None           # legacy single address (kept for older callers)
    key: Optional[str] = None           # PIIPS's access key for Cortex (blank = keep the saved one)
    db_access: Optional[bool] = None    # Super Admin lets / forbids the chat reading live PIIPS database tables


# Default Cortex endpoints (one per API). These point at the CORTEX server (not PIIPS itself):
# localhost:5000 is PIIPS, so forwarding there would loop. The Cortex brain listens on 8770.
_GPT_ROOT = "http://127.0.0.1:8770"
_GPT_DEFAULTS = {
    "ask_url": _GPT_ROOT + "/api/gpt/ask",
    "new_url": _GPT_ROOT + "/api/gpt/new",
    "refresh_url": _GPT_ROOT + "/api/gpt/refresh",
}


def _gpt_urls(gpt: dict) -> dict:
    """The three Cortex endpoint URLs, filling any blank from an older single 'url' or the default."""
    legacy = (gpt.get("url") or "").strip()
    base = legacy.rsplit("/api/", 1)[0] if "/api/" in legacy else legacy.rstrip("/")
    out = {}
    for name, default in _GPT_DEFAULTS.items():
        val = (gpt.get(name) or "").strip()
        if not val and base:                          # derive from a legacy base address
            val = base + default[default.index("/api/"):]
        out[name] = val or default
    return out


@app.get("/api/gpt/config")
def gpt_config_get():
    """Is the chat on, is it set up, and (for the settings screen) each API address. The key is never sent out."""
    gpt = config_store.load_config().get("gpt_api") or {}
    return {"enabled": bool(gpt.get("enabled")), "configured": bool((gpt.get("key") or "").strip()),
            "db_access": bool(gpt.get("db_access")), **_gpt_urls(gpt)}


@app.post("/api/gpt/config")
def gpt_config_set(payload: GptConfig, request: Request):
    """Super Admin only: set the Cortex API addresses and key, and turn the chat on or off for everyone."""
    _require_developer(request.scope["state"]["user_id"])
    gpt = dict(config_store.load_config().get("gpt_api") or {})
    for name in ("ask_url", "new_url", "refresh_url"):
        val = getattr(payload, name)
        if val is not None:
            gpt[name] = val.strip() or _GPT_DEFAULTS[name]
    if payload.url is not None:
        gpt["url"] = payload.url.strip()
    if payload.key:                                   # blank = keep the saved key
        gpt["key"] = payload.key.strip()
    if payload.enabled is not None:
        gpt["enabled"] = bool(payload.enabled)
    if payload.db_access is not None:
        gpt["db_access"] = bool(payload.db_access)
    config_store.save_config({"gpt_api": gpt})
    return {"enabled": bool(gpt.get("enabled")), "configured": bool((gpt.get("key") or "").strip()),
            "db_access": bool(gpt.get("db_access")), **_gpt_urls(gpt)}


def _cortex_post(endpoint: str, obj: dict, timeout: int = 120):
    """POST to a Cortex endpoint URL with PIIPS's access key, translating failures into clear messages."""
    import json as _json
    import urllib.request
    import urllib.error
    gpt = config_store.load_config().get("gpt_api") or {}
    key = (gpt.get("key") or "").strip()
    if not gpt.get("enabled"):
        raise HTTPException(status_code=403, detail="The Cortex chat is switched off.")
    if not key:
        raise HTTPException(status_code=503, detail="Cortex is not set up yet. Enter the Cortex access key in API Configuration.")
    # Every call to Cortex carries the access key (X-Brain-Key header). The key stays on this server
    # and never reaches the browser; Cortex validates it and, without it, does not answer.
    req = urllib.request.Request(endpoint, data=_json.dumps(obj).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "X-Brain-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 409:                             # the chat id expired (a new chat was started)
            raise HTTPException(status_code=409, detail="This chat has ended. Start a new chat.")
        brain_msg = ""                                # Cortex sends a plain reason (e.g. "no active licence") - show it
        try:
            brain_msg = (_json.loads(e.read().decode("utf-8")) or {}).get("error", "")
        except Exception:  # noqa: BLE001
            brain_msg = ""
        if e.code in (401, 403):                      # key missing / invalid / deactivated -> tell them to fix it
            detail = ("Cortex is not active — its access key is missing, invalid or has been deactivated. "
                      "Please enter a valid Cortex access key in API Configuration to activate Cortex.")
        else:
            detail = brain_msg or f"Cortex refused the request ({e.code})."
        raise HTTPException(status_code=502, detail=detail)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="Cortex is not reachable right now. Check the Cortex address and that Cortex is running.")


@app.post("/api/gpt/new")
def gpt_new(request: Request):
    """Open a chat: ask Cortex to mint a fresh chat id for THIS logged-in user. Cortex ties the id to
    PIIPS's access key + this user, so every user has their own live chat even on the same key."""
    user_id = request.scope["state"]["user_id"]
    urls = _gpt_urls(config_store.load_config().get("gpt_api") or {})
    data = _cortex_post(urls["new_url"], {"user": f"piips-{user_id}"}, timeout=15)
    return {"session": data.get("session") or ""}


@app.post("/api/gpt/refresh")
def gpt_refresh(request: Request):
    """Start a new chat: ask Cortex to refresh (replace) this user's chat id. The old id is then
    expired in Cortex and can no longer be used."""
    user_id = request.scope["state"]["user_id"]
    urls = _gpt_urls(config_store.load_config().get("gpt_api") or {})
    data = _cortex_post(urls["refresh_url"], {"user": f"piips-{user_id}"}, timeout=15)
    return {"session": data.get("session") or ""}


@app.post("/api/gpt/ask")
def gpt_ask(payload: GptAsk, request: Request):
    user_id = request.scope["state"]["user_id"]
    text = (payload.text or "").strip()[:2000]
    if not text:
        raise HTTPException(status_code=400, detail="Type a question first.")
    # The chat id comes from /api/gpt/new (Cortex-minted). Pass the logged-in user too, so Cortex keeps
    # each user's chat separate and expires an old chat once the user starts a new one.
    chat = re.sub(r"[^\w-]", "", payload.chat or "")[:40] or "main"
    urls = _gpt_urls(config_store.load_config().get("gpt_api") or {})
    data = _cortex_post(urls["ask_url"],
                        {"text": text, "session": chat, "user": f"piips-{user_id}"}, timeout=120)
    # "open" carries any links Cortex suggests; the browser's details drawer shows them.
    return {"lines": data.get("lines", []), "thought": data.get("thought", []), "open": data.get("open", [])}


@app.get("/api/gpt/picture/{name}")
def gpt_picture(name: str, request: Request):
    """Proxy a Cortex topic picture to the browser. The answer's "Picture: /api/picture/<name>" lines
    point here (rewritten to /api/gpt/picture/<name>); PIIPS fetches the image from Cortex WITH the access
    key (a browser <img> cannot send the key header) and streams the bytes back. Key stays on the server."""
    import urllib.request
    import urllib.error
    gpt = config_store.load_config().get("gpt_api") or {}
    key = (gpt.get("key") or "").strip()
    if not gpt.get("enabled") or not key:
        raise HTTPException(status_code=404, detail="No picture.")
    safe = re.sub(r"[^\w.-]", "", name or "")[:80]
    base = (gpt.get("ask_url") or _GPT_DEFAULTS["ask_url"]).rsplit("/api/", 1)[0]
    req = urllib.request.Request(base + "/api/picture/" + safe, headers={"X-Brain-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return Response(content=r.read(), media_type=r.headers.get("Content-Type", "image/jpeg"))
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=404, detail="No picture.")



if os.path.isdir(ANNOUNCEMENT_MEDIA_DIR):
    app.mount(
        "/announcement_media",
        StaticFiles(directory=ANNOUNCEMENT_MEDIA_DIR),
        name="announcement_media",
    )


# ==========================================================================
# Static frontend (React build)
# ==========================================================================
# Serve the built React app at the site root. The API routes above are
# registered first, so they take precedence; every other path falls
# through to the SPA (html=True serves index.html for "/").

FRONTEND_DIST = os.path.join(BASE_DIR, "frontend", "dist")

if os.path.isdir(FRONTEND_DIST):
    app.mount(
        "/",
        StaticFiles(directory=FRONTEND_DIST, html=True),
        name="frontend",
    )
