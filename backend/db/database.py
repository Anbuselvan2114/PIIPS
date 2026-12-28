"""
SQL Server access for PIIPS.

Connects using the connection string saved in config.json (db_connection),
which is in .NET SqlClient format; it's converted to a pyodbc connection
string here (ODBC Driver 17 for SQL Server).
"""

import binascii
import hashlib
import json
import os
import re
import secrets
import string

import pyodbc

from backend.db import config_store
from backend.db import secret_store


ODBC_DRIVER = "ODBC Driver 17 for SQL Server"

# A Data Mismatch/Excluded/New Template/Buyer Order No Doesn't Exist
# invoice left unresolved this long auto-parks as Manually Updated (see
# usp_ExpireStaleUnresolved / expire_stale_unresolved) - permanently,
# never reprocessable again. Unsupported gets the same treatment by
# filesystem age instead, since it never gets a database row at all (see
# config_store.expire_stale_files).
STALE_STATUS_EXPIRY_DAYS = 90


# Ordered status values for tbl_status.
STATUS_VALUES = [
    "NEW TEMPLATE",       # unrecognized-format PDFs, previously untracked entirely
    "DUPLICATE",
    "UNSUPPORTED",
    "INITIATED",
    "EXTRACTED",
    "BUYER ORDER NO DOESN'T EXIST",
    "G/L CODE DOESN'T EXIST",  # EXPENSES only - no hand-written GL Code
                               # could be read/matched to its line item(s)
                               # (see gl_code.py/processor.py) - reprocessable,
                               # unlike most other park-and-fix statuses
                               # (see _REPROCESSABLE_STATUSES): the fix is a
                               # corrected scan, re-uploaded.
    "SF PROCESSED",
    "PENDING IN SF",
    "DATA MISMATCH",      # renamed from "INCOMPLETE DATA" - see migration below
    "READY TO LOAD",
    "LOADED",
    "POSTED",
    "COMPLETED",
    "EXCLUDED",
    "REJECTED BY ACCOUNTS",
    "MANUALLY UPDATED",   # a Data Mismatch left unresolved past the retry
                           # window (see usp_ExpireStaleUnresolved) -
                           # permanently parked, never reprocessable again
]

# User type values for tbl_UserType. "Accounts" runs the Load/Post/Complete
# lifecycle; "Viewer" can see every menu/page but never change anything -
# every mutating endpoint rejects it via app.py's _require_not_viewer
# (see ROLE_MENUS in the frontend App.jsx).
USER_TYPE_VALUES = ["User", "Admin", "Super Admin", "Accounts", "Viewer"]

# Invoice type values for tbl_InvoiceType (formerly the free-text "GRN" /
# "NON-GRN" strings baked into template/folder paths — PART = GRN, SERVICE =
# NON-GRN). EXPENSES is a split-off of SERVICE (same no-Service-First
# processing, but its Purchase Line "No." is a hand-written GL Code that
# varies per line item, instead of SERVICE's one fixed template value —
# see excel_export._freight_line_override/field_source and processor.py's
# invoice_type in ("SERVICE", "EXPENSES") branch).
INVOICE_TYPE_VALUES = ["PART", "SERVICE", "EXPENSES"]

# VALUES(...) list for seeding tbl_status (single quotes escaped).
_STATUS_SEED_VALUES = ", ".join(
    "('" + v.replace("'", "''") + "')" for v in STATUS_VALUES
)

# (StatusName, position) pairs for syncing tbl_status.DisplayOrder to
# STATUS_VALUES' own order on every startup - see the DisplayOrder DDL
# step below (decouples display order from StatusId, an IDENTITY frozen
# at whenever a status was first seeded on a given database).
_STATUS_DISPLAY_ORDER_VALUES = ", ".join(
    "('" + v.replace("'", "''") + f"', {i})" for i, v in enumerate(STATUS_VALUES)
)

# VALUES(...) list for seeding tbl_InvoiceType (single quotes escaped).
_INVOICE_TYPE_SEED_VALUES = ", ".join(
    "('" + v.replace("'", "''") + "')" for v in INVOICE_TYPE_VALUES
)


def _conn_val(raw, *keys):
    """Read a value from a .NET-style connection string by key (any alias)."""
    for key in keys:
        m = re.search(rf"{re.escape(key)}\s*=\s*([^;]+)", raw or "", re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def parse_dotnet_connection(raw):
    """Break a .NET-style connection string into its parts. Windows auth is
    inferred when no User Id is present (matching how the pyodbc string is
    built). The password is included for internal use — never return it to a
    client.
    Sample: parse_dotnet_connection('Data Source=SQLSVR01;Initial Catalog=PIIPS;Integrated Security=True;')"""
    server = _conn_val(raw, "Data Source", "Server", "Addr", "Address")
    database = _conn_val(raw, "Initial Catalog", "Database")
    uid = _conn_val(raw, "User Id", "Uid", "User")
    pwd = _conn_val(raw, "Password", "Pwd")
    return {
        "server": server,
        "database": database,
        "uid": uid,
        "password": pwd,
        "has_password": bool(pwd),
        "trusted": not bool(uid),
    }


def build_dotnet_connection(server, database, uid="", pwd="", trusted=False):
    """Build a .NET-style connection string (the format stored in config).
    Sample: build_dotnet_connection('SQLSVR01', 'PIIPS', 'appuser', 'S3cret!', False)"""
    parts = [f"Data Source={server}", f"Initial Catalog={database}"]
    if trusted or not uid:
        parts.append("Integrated Security=True")
    else:
        parts += [f"User Id={uid}", f"Password={pwd or ''}"]
    return ";".join(parts) + ";"


def _pyodbc_from_dotnet(raw):
    """Convert a .NET-style connection string into a pyodbc string."""
    p = parse_dotnet_connection(raw)
    if not p["server"] or not p["database"]:
        raise RuntimeError("db_connection is not configured (server/database missing).")

    parts = [
        f"DRIVER={{{ODBC_DRIVER}}}",
        f"SERVER={p['server']}",
        f"DATABASE={p['database']}",
        "TrustServerCertificate=yes",
    ]
    if p["uid"]:
        parts += [f"UID={p['uid']}", f"PWD={p['password']}"]
    else:
        parts.append("Trusted_Connection=yes")

    return ";".join(parts) + ";"


def _pyodbc_connection_string():
    """Convert the configured .NET-style db_connection into a pyodbc string."""
    return _pyodbc_from_dotnet(config_store.load_config().get("db_connection", "") or "")


def test_connection(dotnet_conn, timeout=8):
    """Try to connect with the given .NET-style string. Returns (ok, error).
    Sample: test_connection('Data Source=SQLSVR01;Initial Catalog=PIIPS;Integrated Security=True;', 8)"""
    try:
        conn = pyodbc.connect(_pyodbc_from_dotnet(dotnet_conn), timeout=timeout)
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        conn.close()
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def get_connection(timeout=15):
    """Open a pyodbc connection to the configured database. Sample: get_connection(15)"""
    return pyodbc.connect(_pyodbc_connection_string(), timeout=timeout)


def _q(name):
    """Safely bracket-quote a SQL identifier."""
    return "[" + str(name).replace("]", "]]") + "]"


def _ensure_table(cur, table, columns, extra=None):
    """Create the table if missing (Id + CreatedAt), then add any missing
    data columns (NVARCHAR(MAX)) plus any `extra` columns {name: ddl}."""
    cur.execute("SELECT 1 FROM sys.tables WHERE name = ?", table)
    if not cur.fetchone():
        cur.execute(
            f"CREATE TABLE {_q(table)} "
            f"(Id INT IDENTITY(1,1) PRIMARY KEY, "
            f"CreatedAt DATETIME NOT NULL DEFAULT GETDATE())"
        )

    cur.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?)", table)
    # Compare case-insensitively — SQL Server identifiers are case-insensitive,
    # so a column stored as 'Purchase_Header_ID' must not be re-added because
    # the requested name differs only in case.
    existing = {r[0].lower() for r in cur.fetchall()}
    for col in columns:
        if col.lower() not in existing:
            cur.execute(f"ALTER TABLE {_q(table)} ADD {_q(col)} NVARCHAR(MAX) NULL")
    for col, ddl in (extra or {}).items():
        if col.lower() not in existing:
            cur.execute(f"ALTER TABLE {_q(table)} ADD {_q(col)} {ddl}")


def _norm(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return v
    return str(v)


def save_grouped(data, batch_name=None, tracker=None):
    """
    Bulk-insert Header/Line/Reservation rows for one processing batch through
    dbo.usp_SaveInvoiceBatch. Every row is handed to the procedure as JSON in
    a single call (not one INSERT per row); the procedure captures each
    inserted Purchase Header Id and stamps it onto that invoice's lines and
    reservations, preserving the parent link. Returns {table: rows_inserted}.

    `tracker` (optional) drives the purchase-tracker rows (one per header):
        {"started_by": int|None, "started_at": iso-str|None,
         "status": "processed",
         "initiators": [ {"id": int|None, "at": iso-str|None} | None, ... ]}
    The initiators list is aligned with `data["groups"]` (one entry per
    invoice/header).

    Sample: save_grouped(grouped, 'PIIPS_Batch_20260722_101500', tracker)

    [No.] (header) / [Document No.] (line) / [Source ID] (reservation) are
    deliberately saved blank — a real, unique Document No. is only minted
    at Excel-download time (see fetch_batch/_assign_document_numbers),
    resolving PO_Number_Format live from the template rather than storing
    it on the header at all. This mutates `data`'s groups in place — safe
    here since the caller (processor.py's _save_to_db) builds `data` fresh
    for this call and doesn't read it again afterward; in particular the
    mandatory-field completeness check (ready vs incomplete) already ran
    before this function is called, so blanking them now doesn't affect
    that classification — only the DB write.
    """
    for g in data.get("groups", []):
        header = g.get("header") or {}
        header["No."] = ""
        for line in g.get("lines") or []:
            line["Document No."] = ""
        for res in g.get("reservations") or []:
            res["Source ID"] = ""

    cols = data["columns"]
    ph_cols = list(cols["Purchase Header"])
    pl_cols = list(cols["Purchase Line"])
    re_cols = list(cols["Reservation Entry"])
    header_cols = ph_cols + ["InvoiceNo"]   # BatchName now lives on the tracker

    tracker = tracker or {}
    initiators = tracker.get("initiators") or []
    rels = tracker.get("rels") or []
    statuses = tracker.get("statuses") or []
    isactives = tracker.get("isactives") or []
    synced = tracker.get("synced") or []
    buyer_orders = tracker.get("buyer_orders") or []
    jsons = tracker.get("jsons") or []
    filenames = tracker.get("filenames") or []
    formats = tracker.get("formats") or []
    invoice_types = tracker.get("invoice_types") or []
    page_starts = tracker.get("page_starts") or []
    page_ends = tracker.get("page_ends") or []

    counts = {"tbl_Purchase_Header": 0, "tbl_Purchase_Line": 0, "tbl_Reservation_Entry": 0}

    # Build the JSON payloads, linking child rows to their header via _gid
    # (the group index) so the procedure can resolve the FK after insert.
    headers, lines, reservations = [], [], []
    for gid, g in enumerate(data.get("groups", [])):
        header = {c: _norm(g["header"].get(c)) for c in ph_cols}
        header["InvoiceNo"] = g.get("invoice_no")
        header["_BatchName"] = batch_name       # -> tracker.BatchName
        header["_gid"] = gid
        init = initiators[gid] if gid < len(initiators) else None
        header["_InitById"] = (init or {}).get("id")
        header["_InitAt"] = (init or {}).get("at")
        header["_rel"] = rels[gid] if gid < len(rels) else None
        header["_StatusName"] = statuses[gid] if gid < len(statuses) else tracker.get("status")
        active = isactives[gid] if gid < len(isactives) else True
        header["_IsActive"] = 1 if active else 0
        header["_Synced"] = 1 if (synced[gid] if gid < len(synced) else False) else 0
        header["_BuyerOrderNo"] = buyer_orders[gid] if gid < len(buyer_orders) else None
        header["_SourceJson"] = jsons[gid] if gid < len(jsons) else None
        header["_FileName"] = filenames[gid] if gid < len(filenames) else None
        header["_Format"] = formats[gid] if gid < len(formats) else None
        header["_TemplateKey"] = template_key_from_rel(header["_rel"])
        header["_InvoiceType"] = invoice_types[gid] if gid < len(invoice_types) else None
        header["_PageStart"] = page_starts[gid] if gid < len(page_starts) else None
        header["_PageEnd"] = page_ends[gid] if gid < len(page_ends) else None
        headers.append(header)
        for line in g["lines"]:
            row = {c: _norm(line.get(c)) for c in pl_cols}
            row["_gid"] = gid
            lines.append(row)
        for res in g["reservations"]:
            row = {c: _norm(res.get(c)) for c in re_cols}
            row["_gid"] = gid
            reservations.append(row)

    if not headers:
        return counts

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        # DDL (idempotent): create the tables and add any user-defined
        # columns. Schema changes stay in Python; only the row inserts run
        # through the procedure.
        _ensure_table(cur, "tbl_Purchase_Header", ph_cols,
                      extra={"InvoiceNo": "NVARCHAR(200) NULL"})
        _ensure_table(cur, "tbl_Purchase_Line", pl_cols, extra={"Purchase_Header_ID": "INT NULL"})
        _ensure_table(cur, "tbl_Reservation_Entry", re_cols, extra={"Purchase_Header_ID": "INT NULL"})
        conn.commit()

        cur.execute(
            "EXEC dbo.usp_SaveInvoiceBatch ?, ?, ?, ?, ?, ?, ?, ?, ?",
            json.dumps(header_cols), json.dumps(pl_cols), json.dumps(re_cols),
            json.dumps(headers), json.dumps(lines), json.dumps(reservations),
            tracker.get("started_by"), tracker.get("started_at"),
            tracker.get("status"),
        )
        conn.commit()
    finally:
        conn.close()

    counts["tbl_Purchase_Header"] = len(headers)
    counts["tbl_Purchase_Line"] = len(lines)
    counts["tbl_Reservation_Entry"] = len(reservations)
    return counts


def resync_pending(batch_name=None, user_id=None):
    """
    Re-attempt Service First for records still "pending in SF" (status 5).
    Reloads each record's extracted JSON, re-calls the API, and — when the
    part is now available — rebuilds that header's reservation rows and
    promotes the tracker (Ready to Load / sf processed) with a fresh
    SyncedDatetime. `batch_name`, when given, also moves each promoted
    record into that batch (same as reprocess_reworkable_header does for a
    re-uploaded Data Mismatch/New Template/Excluded file - a record that
    finally clears here belongs to the run that cleared it, not left
    behind in whatever batch it was originally saved under). Returns
    {"promoted": n, "errors": [reason, ...]}.

    Sample: resync_pending(batch_name='PIIPS_Batch_20260902_120000')
    """
    ensure_menu_schema()

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetPendingSync")
        targets = [(r[0], r[1], r[2]) for r in cur.fetchall()]
    finally:
        conn.close()
    if not targets:
        return {"promoted": 0, "errors": []}

    from backend.services import service_api
    from backend.services import excel_export
    from backend.db import template_store

    output_folder = (config_store.folders(create=False) or {}).get("output", "")

    promoted, errors = 0, []
    for header_id, _po, json_path in targets:
        if not json_path or not os.path.isfile(json_path):
            continue
        try:
            with open(json_path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, json.JSONDecodeError):
            continue

        verdict = service_api.enrich_invoice(data)
        if not data.get("sf_items"):
            continue  # still not received in SF — leave pending

        # Re-attach the template's static values (derived from the output
        # path <Output>/<entity>/<name>/...) so reservation constants apply.
        static, _ = template_store.static_for_path(output_folder, json_path)
        data["_static"] = static

        grouped = excel_export.build_rows_grouped([data])
        group = grouped["groups"][0] if grouped["groups"] else {"reservations": []}
        re_cols = grouped["columns"]["Reservation Entry"]

        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                "EXEC dbo.usp_ReplaceReservation ?, ?, ?, ?, ?, ?, ?",
                header_id, json.dumps(re_cols), json.dumps(group["reservations"]),
                verdict["status"], 1 if verdict["is_active"] else 0, 1, batch_name,
            )
            conn.commit()
        finally:
            conn.close()

        promoted += 1
        errors.extend(verdict["errors"])
        log_event("STATUS_CHANGED", header_id=header_id, user_id=user_id,
                  from_status="PENDING IN SF", to_status=verdict["status"],
                  detail="Service First now has the part - re-checked automatically during a processing run")

    return {"promoted": promoted, "errors": errors}


def expire_stale_unresolved(days=None):
    """Park every Data Mismatch/Excluded/New Template/Buyer Order No
    Doesn't Exist invoice that's sat unresolved for more than `days`
    (default STALE_STATUS_EXPIRY_DAYS) as Manually Updated - permanently:
    it drops out of batch status entirely
    (_BATCH_IGNORED_STATUSES) and, since Manually Updated is deliberately
    never in _REPROCESSABLE_STATUSES, a later re-upload of the same invoice
    falls through to DUPLICATE instead of merging in place. An
    Unsupported file that could not be read at all has no database row - see
    config_store.expire_stale_files for that. Returns the FileName of every row
    expired (the caller - processor.py's _expire_stale_unresolved - moves
    each PDF into the Manually Updated folder to match; this function only
    ever touches the DB).

    Sample: expire_stale_unresolved()"""
    ensure_menu_schema()
    days = STALE_STATUS_EXPIRY_DAYS if days is None else days
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ExpireStaleUnresolved ?", days)
        filenames = [r[0] for r in cur.fetchall() if r[0]]
        conn.commit()
        if filenames:
            try:
                ph = ", ".join("?" for _ in filenames)
                cur.execute(
                    "SELECT pt.Purchase_Header_ID FROM dbo.tbl_Purchase_Tracker pt "
                    "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
                    f"WHERE s.StatusName = 'MANUALLY UPDATED' AND pt.FileName IN ({ph}) "
                    "AND pt.LastModifiedDatetime >= DATEADD(minute, -5, GETDATE())", *filenames)
                for (hid,) in cur.fetchall():
                    log_event("STATUS_CHANGED", header_id=hid, to_status="MANUALLY UPDATED",
                              detail=f"Left unresolved for over {days} days - parked automatically")
            except Exception:  # noqa: BLE001
                pass
        return filenames
    finally:
        conn.close()


def apply_manual_buyer_order(header_id, order_no, user_id=None):
    """Set a manually-entered Buyer's Order No. on a parked invoice and
    re-validate it (Buyer Order Entry menu).
    Sample: apply_manual_buyer_order(42, 'SPRPUR/2026/04/27-83650', 7)

    Reloads the invoice's extracted JSON, writes the PO, clears the doubtful
    flag, re-runs Service First (enrich_invoice), rebuilds reservation rows when
    the part is now available, and updates the tracker status / IsActive so a
    clean invoice becomes active (status = 1). Returns
    {file_name, new_status, is_active, reason}, or None if the invoice row is
    missing."""
    order_no = (order_no or "").strip()
    if not order_no:
        return None
    ensure_menu_schema()

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT SourceJson, FileName FROM dbo.tbl_Purchase_Tracker "
            "WHERE Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    json_path, file_name = row[0], row[1]

    from backend.services import service_api
    from backend.services import excel_export
    from backend.db import template_store

    data = None
    if json_path and os.path.isfile(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, json.JSONDecodeError):
            data = None
    if data is None:
        return {"file_name": file_name, "new_status": None,
                "is_active": False, "reason": "Extracted JSON not found"}

    # Apply the user-supplied PO and clear the doubtful flag, then re-validate.
    data["buyer_order_no"] = order_no
    data["buyer_order_doubtful"] = False
    verdict = service_api.enrich_invoice(data)

    # Persist the corrected JSON so a later re-sync sees the PO.
    try:
        with open(json_path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, indent=4, ensure_ascii=False)
    except OSError:
        pass

    output_folder = (config_store.folders(create=False) or {}).get("output", "")
    static, _ = template_store.static_for_path(output_folder, json_path)
    data["_static"] = static
    invoice_type = _invoice_type_from_source_json(json_path)

    # If the part is now received in SF, rebuild this header's reservation rows.
    if data.get("sf_items"):
        grouped = excel_export.build_rows_grouped([data])
        group = grouped["groups"][0] if grouped["groups"] else {"reservations": []}
        re_cols = grouped["columns"]["Reservation Entry"]
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                "EXEC dbo.usp_ReplaceReservation ?, ?, ?, ?, ?, ?",
                header_id, json.dumps(re_cols), json.dumps(group["reservations"]),
                verdict["status"], 1 if verdict["is_active"] else 0, 1,
            )
            conn.commit()
        finally:
            conn.close()

    # Re-entering the PO re-runs Service First, which can (re)supply ANY of
    # its own header/line fields (vendor code, Location Code, HSN/GST
    # columns, ...) or pick up a Template value that's since changed - sync
    # all of them back to the database now, since this re-validation path
    # otherwise only ever touches the PO/status columns (see
    # set_buyer_order_no).
    _sync_resolved_fields(header_id, data, invoice_type=invoice_type)

    # Update the tracker PO / status / IsActive / IsSynced and the header column.
    res = set_buyer_order_no(header_id, order_no, verdict, user_id)
    return {
        "file_name": (res or {}).get("file_name", file_name),
        "new_status": verdict["status"],
        "is_active": verdict["is_active"],
        "reason": verdict.get("reason", ""),
    }


def apply_manual_vendor_code(header_id, vendor_code, user_id=None):
    """Set a manually-entered NAV vendor code on a parked SERVICE invoice
    (Vendor Code Entry menu).
    Sample: apply_manual_vendor_code(42, 'V00123', 7)

    SERVICE invoices never call Service First at all (see service_api.py),
    so unlike apply_manual_buyer_order there is nothing to re-enrich or any
    reservation to rebuild - filling the code is itself sufficient to clear
    the park. Reloads the invoice's extracted JSON, writes the code, and
    updates the tracker status / IsActive so it becomes READY TO LOAD.
    Returns {file_name, new_status, is_active, reason}, or None if the
    invoice row is missing."""
    vendor_code = (vendor_code or "").strip()
    if not vendor_code:
        return None
    ensure_menu_schema()

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT SourceJson, FileName FROM dbo.tbl_Purchase_Tracker "
            "WHERE Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    json_path, file_name = row[0], row[1]

    data = None
    if json_path and os.path.isfile(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, json.JSONDecodeError):
            data = None
    if data is None:
        return {"file_name": file_name, "new_status": None,
                "is_active": False, "reason": "Extracted JSON not found"}

    data["Nav_VendorCode"] = vendor_code
    data["Pay_to_Vendor_No"] = vendor_code
    try:
        with open(json_path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, indent=4, ensure_ascii=False)
    except OSError:
        pass

    # Filling the code clears ITS OWN park, but this invoice may still be
    # missing some other mandatory field entirely unrelated to the code
    # (e.g. Ship-to Address unreadable on the same poor scan) - re-check
    # the full mandatory-field set (the same one processor.py's own gate
    # runs after a normal processing pass) rather than assuming complete,
    # so a still-incomplete invoice is correctly re-parked at DATA MISMATCH
    # instead of wrongly promoted straight to READY TO LOAD.
    from backend.services import excel_export
    from backend.db import template_store
    output_folder = (config_store.folders(create=False) or {}).get("output", "")
    static, _ = template_store.static_for_path(output_folder, json_path)
    data["_static"] = static
    field_mapping = excel_export.load_mapping()
    grouped = excel_export.build_rows_grouped([data])
    group = grouped["groups"][0] if grouped["groups"] else {"header": {}, "lines": [], "reservations": []}
    header_for_check = dict(group.get("header", {}))
    header_for_check["InvoiceNo"] = data.get("invoice_no", "")
    missing = excel_export.missing_required_fields(
        header_for_check, group.get("lines", []), group.get("reservations", []),
        field_mapping, invoice_type="SERVICE",
    )
    missing_names = sorted({m["field"] for m in missing})
    if missing_names:
        verdict = {"status": "DATA MISMATCH", "is_active": False, "is_synced": False,
                   "reason": "Missing required field(s): " + ", ".join(missing_names)}
    else:
        verdict = {"status": "READY TO LOAD", "is_active": True, "is_synced": False}
    res = set_nav_vendor_code(header_id, vendor_code, verdict, user_id)
    return {
        "file_name": (res or {}).get("file_name", file_name),
        "new_status": verdict["status"],
        "is_active": verdict["is_active"],
        "reason": verdict.get("reason", ""),
    }


def status_id(name):
    """StatusId for a status name (case-insensitive), or None.
    Sample: status_id('READY TO LOAD')"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT StatusId FROM dbo.tbl_status WHERE StatusName = ?", name)
        r = cur.fetchone()
        return r[0] if r else None
    finally:
        conn.close()


def template_key_from_rel(rel):
    """The upload template of a file from its path under Input: its first
    three folders. Sample: template_key_from_rel("PT/EXPENSES/Services_Chennai/a.pdf")
    -> "PT\\EXPENSES\\Services_Chennai"; "" when the path has no template folders."""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    # A GST-unregistered vendor template is one level deeper:
    # "PT/SERVICE/UnRegistered/Outlocation/a.pdf" -> "PT\\SERVICE\\UnRegistered\\Outlocation".
    # Only that exact third folder; registered paths are read as before.
    if len(parts) >= 5 and parts[2].lower() == "unregistered":
        return "\\".join(parts[:4])
    return "\\".join(parts[:3]) if len(parts) >= 4 else ""


def status_counts(templates=None):
    """[{"status_id", "status", "count"}] — count of purchase headers grouped
    by their tracker status (for the dashboard pie chart), only those of the
    upload templates in `templates` when given.
    Sample: status_counts(); status_counts(["PT\\EXPENSES\\Services_Chennai"])"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_StatusCounts @Templates = ?",
                    json.dumps(list(templates)) if templates else None)
        return [{"status_id": r[0], "status": r[1], "count": r[2]} for r in cur.fetchall()]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Reports menu (Super Admin only - see app.py's _require_developer gate on
# every /api/reports endpoint). Each entry's "proc" is a stored procedure in
# _MENU_PROC_DDL that takes no parameters and returns exactly one result
# set - the report's shape is read generically off cursor.description at run
# time (run_report), never hardcoded here, so a new report only ever needs a
# new dict entry plus its own proc, nothing else in this module to touch.
REPORTS = {
    "batch_loaded_posted": {
        "name": "Batch Loaded vs Posted Timing",
        "description": "For every batch that has reached Loaded or further: "
                        "when it was loaded, its first and last Posted "
                        "invoice, and the day-spread between them.",
        "proc": "usp_Report_BatchLoadedPosted",
    },
    "invoice_stage_sla": {
        "name": "Invoice Stage-wise SLA",
        "description": "One row per invoice (not per batch): the date it "
                        "reached each lifecycle stage - Created, Loaded, "
                        "Posted, Completed - and how many days it took to "
                        "move from each stage to the next.",
        "proc": "usp_Report_InvoiceStageSLA",
    },
}


def list_reports():
    """[{"key", "name", "description"}] for the Reports menu's list screen.
    Sample: list_reports()"""
    return [{"key": k, "name": v["name"], "description": v["description"]}
            for k, v in REPORTS.items()]


def run_report(key):
    """Execute a registered report's stored procedure and return its result
    generically: {"columns": [...], "rows": [[...], ...]} - column names and
    row shape come straight off cursor.description/fetchall, never assumed
    ahead of time, so this one function serves every report in REPORTS.
    Returns None if `key` isn't a registered report (caller should 404).
    Sample: run_report('batch_loaded_posted')"""
    report = REPORTS.get(key)
    if not report:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(f"EXEC dbo.{report['proc']}")
        columns = [d[0] for d in cur.description]
        rows = [list(r) for r in cur.fetchall()]
        return {"columns": columns, "rows": rows}
    finally:
        conn.close()


def log_input_files(files, initiated_by=None):
    """Record uploaded files (who copied them in File Explorer) with status
    'initiated'. `files` is a list of {"RelPath":.., "FileName":..}. Bulk
    insert via dbo.usp_LogInputFiles (one call).
    Sample: log_input_files([{'RelPath': 'SPR/Bosch/inv1.pdf', 'FileName': 'inv1.pdf'}], 7)"""
    files = [f for f in (files or []) if f.get("FileName")]
    if not files:
        return
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_LogInputFiles ?, ?", json.dumps(files), initiated_by)
        conn.commit()
    finally:
        conn.close()


def get_initiators(relpaths):
    """{relpath: {"id": InitiatedByID, "at": iso-datetime}} — the most recent
    uploader for each requested relative path.
    Sample: get_initiators(['SPR/Bosch/inv1.pdf', 'SPR/Bosch/inv2.pdf'])"""
    relpaths = [p for p in (relpaths or []) if p]
    if not relpaths:
        return {}
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetInitiators ?", json.dumps(relpaths))
        out = {}
        for relpath, uid, at in cur.fetchall():
            out[relpath] = {"id": uid, "at": at.isoformat() if at is not None else None}
        return out
    finally:
        conn.close()


def get_initiated_files(relpaths):
    """{relpath: {"file", "by_id", "by_name", "at"}} for the requested paths
    that were already initiated (uploaded) before. Used to skip duplicates on
    upload and show who initiated each one.
    Sample: get_initiated_files(['SPR/Bosch/inv1.pdf'])"""
    relpaths = [p for p in (relpaths or []) if p]
    if not relpaths:
        return {}
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetInitiatedFiles ?", json.dumps(relpaths))
        out = {}
        for relpath, fname, uid, uname, at in cur.fetchall():
            out[relpath] = {
                "file": fname,
                "by_id": uid,
                "by_name": uname,
                "at": at.isoformat() if at is not None else None,
            }
        return out
    finally:
        conn.close()


def reset_input_files(relpaths):
    """Set StatusID = 0 on the input-file log rows for the given relative
    paths (files moved to New_Format), so any user can upload them again.
    Sample: reset_input_files(['SPR/Bosch/inv1.pdf'])"""
    relpaths = [p for p in (relpaths or []) if p]
    if not relpaths:
        return
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ResetInputFiles ?", json.dumps(relpaths))
        conn.commit()
    finally:
        conn.close()


def latest_input_file_log(filename):
    """{"id", "relpath", "header_id", "status_id"} for the most recent
    upload-log row with this FileName (File Explorer's retry action, which
    only knows a bare filename - the file is sitting in a status folder, not
    under its original RelPath anymore). None if it was never logged (e.g.
    placed on disk by something other than the upload endpoint).
    Sample: latest_input_file_log('inv1.pdf')"""
    filename = (filename or "").strip()
    if not filename:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetLatestInputLogByFileName ?", filename)
        row = cur.fetchone()
        if not row:
            return None
        log_id, relpath, header_id, status_id = row
        return {"id": log_id, "relpath": relpath, "header_id": header_id, "status_id": status_id}
    finally:
        conn.close()


def mark_input_file_initiated(log_id):
    """Flip one upload-log row (by Id) back to a real 'INITIATED' status and
    detach it from whatever header it used to point at (File Explorer's
    retry action, after the PDF has been moved back into Input).
    Sample: mark_input_file_initiated(42)"""
    if not log_id:
        return 0
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_MarkInputFileInitiated ?", log_id)
        row = cur.fetchone()
        conn.commit()
        return (row[0] if row else 0) or 0
    finally:
        conn.close()


def get_processed_invoices():
    """
    {(invoice_no, template_format_lower, buyer_order_no_lower): {
        "batch": earliest_batch, "header_id": int, "reprocessable": bool}}
    for every invoice already saved in tbl_Purchase_Header (any batch) -
    keyed on the combination of Invoice No., vendor (TemplateFormat - format
    detection is keyed on seller GSTIN, so one format = one vendor) and
    Buyer's Order No. together (not Invoice No. alone - the same bill/
    invoice number must not repeat for the SAME vendor, but a different
    vendor, or the same vendor's invoices against different POs, can
    legitimately reuse the same invoice number). Used to skip re-processing
    an invoice that is already in the
    database - unless its only existing record is in one of
    _REPROCESSABLE_STATUSES (Excluded/New Template/Unsupported), in which
    case the caller re-processes it into that same header instead of
    flagging a duplicate (see processor.py and reprocess_reworkable_header).
    A header currently at PENDING IN SF is left out of this map entirely
    (see usp_GetProcessedInvoices), so a re-upload of it finds no match at
    all and is processed as a brand new, independent invoice instead of
    either merging or flagging a duplicate. Backfills InvoiceNo from the
    mapped 'Vendor Invoice No.' column for rows saved before InvoiceNo
    existed.

    Sample: get_processed_invoices()
    """
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetProcessedInvoices")
        out = {}
        for (inv_no, batch, header_id, is_reprocessable, buyer_order_no, template_format,
             filename, po_unresolved) in cur.fetchall():
            po = str(buyer_order_no or "").strip().lower()
            fmt = str(template_format or "").strip().lower()
            out[(inv_no, fmt, po)] = {
                "batch": batch, "header_id": header_id, "filename": filename,
                "reprocessable": bool(is_reprocessable),
                "po_unresolved": bool(po_unresolved),
            }
        return out
    finally:
        conn.close()



def vendor_history():
    """{vendor GSTIN: {"invoice_no": [...], "name": [...], "pin": [...]}} of
    the invoices users already accepted (Loaded, Posted, Completed). proof.py
    uses it only to REJECT a scanned value that contradicts it - an earlier
    value is never copied into a new invoice. A name or PIN counts once two
    invoices carry it, so one old mistake is not taken as a fact.
    Sample: vendor_history()["33ANNPG3407B1ZL"]["pin"] -> ["620018"]"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT h.[Vendor GST Reg. No.], h.[Vendor Invoice No.], h.[Buy-from Vendor Name], "
            "       h.[Buy-from Post Code] "
            "FROM dbo.tbl_Purchase_Header h "
            "JOIN dbo.tbl_Purchase_Tracker t ON t.Purchase_Header_ID = h.Id "
            "JOIN dbo.tbl_Status s ON s.StatusId = t.StatusID "
            "WHERE s.StatusName IN ('LOADED', 'POSTED', 'COMPLETED') "
            "  AND ISNULL(t.IsDeleted, 0) = 0 AND ISNULL(h.[Vendor GST Reg. No.], '') <> ''")
        seen = {}
        for gstin, number, name, pin in cur.fetchall():
            vendor = seen.setdefault(gstin.strip(), {"invoice_no": {}, "name": {}, "pin": {}})
            for kind, value in (("invoice_no", number), ("name", name), ("pin", pin)):
                value = str(value or "").strip()
                if value:
                    vendor[kind][value] = vendor[kind].get(value, 0) + 1
        # Address + PIN of the vendor's last 100 accepted invoices: proof.py
        # completes a misread scanned PIN only from bills with the SAME
        # address (see proof.complete_pin).
        addresses = {}
        cur.execute(
            "SELECT g, a1, a2, p, s1, s2, sp FROM ("
            "  SELECT h.[Vendor GST Reg. No.] g, h.[Buy-from Address] a1, h.[Buy-from Address 2] a2, "
            "         h.[Buy-from Post Code] p, h.[Ship-to Address] s1, h.[Ship-to Address 2] s2, "
            "         h.[Ship-to Post Code] sp, "
            "         ROW_NUMBER() OVER (PARTITION BY h.[Vendor GST Reg. No.] ORDER BY h.Id DESC) n "
            "  FROM dbo.tbl_Purchase_Header h "
            "  JOIN dbo.tbl_Purchase_Tracker t ON t.Purchase_Header_ID = h.Id "
            "  JOIN dbo.tbl_Status s ON s.StatusId = t.StatusID "
            "  WHERE s.StatusName IN ('LOADED', 'POSTED', 'COMPLETED') "
            "    AND ISNULL(t.IsDeleted, 0) = 0 AND ISNULL(h.[Vendor GST Reg. No.], '') <> '') x "
            "WHERE n <= 100")
        for gstin, a1, a2, pin, s1, s2, ship_pin in cur.fetchall():
            entry = addresses.setdefault(gstin.strip(), {"vendor_addresses": [], "ship_addresses": []})
            entry["vendor_addresses"].append((f"{a1 or ''} {a2 or ''}", str(pin or "").strip()))
            entry["ship_addresses"].append((f"{s1 or ''} {s2 or ''}", str(ship_pin or "").strip()))
        return {gstin: {"invoice_no": list(v["invoice_no"]),
                        "name": [n for n, count in v["name"].items() if count >= 2],
                        "pin": [p for p, count in v["pin"].items() if count >= 2],
                        **addresses.get(gstin, {})}
                for gstin, v in seen.items()}
    finally:
        conn.close()


# Statuses an existing header may be re-processed FROM (in place, same
# header/batch/No.) instead of the re-upload being parked as a DUPLICATE -
# see reprocess_reworkable_header. Each represents an invoice that never
# reached a real, final outcome the first time - Excluded is a deliberate
# drop (a real re-inclusion - see _mark_batch_reincluded); New Template
# means the format wasn't usable last time; Unsupported means the format
# matched but something essential (e.g. the Vendor Invoice No.) couldn't be
# read - in every case, a fresh upload deserves a fresh look rather than
# being told it's a duplicate of itself. This re-processing only ever
# happens when a USER deliberately re-uploads that exact file and starts a
# run - nothing here pulls a file back in on its own (see processor.py's
# main loop, which is the only caller, driven by whatever the user just
# uploaded).
# DATA MISMATCH is deliberately NOT in this list - its intended fix path
# is the Part Description Mapping menu (correct the description/part on
# Service First's own side, then Update or Recheck All re-validates it in
# place), not a re-upload; re-uploading the same PDF would just re-run the
# same extraction against the same still-wrong Service First data and land
# right back at DATA MISMATCH, so a re-upload now falls through to
# DUPLICATE like any other already-processed invoice, steering the user
# back to Part Description Mapping instead of a pointless reprocess.
# PENDING IN SF is likewise deliberately NOT in this list (removed - it
# used to be): that status is purely a timing issue on Service First's own
# side (it hasn't received/processed the reservation yet), not something
# wrong with THIS invoice's own record worth merging fresh data onto. A
# re-upload of a Pending In SF invoice is no longer treated as a duplicate
# OR merged into the existing row - see get_processed_invoices/
# usp_GetProcessedInvoices, which now excludes a Pending In SF header from
# the "already processed" map entirely, so the re-upload is processed as a
# genuinely new, independent invoice (its own header, its own batch, its
# own Document No. once downloaded), leaving the original Pending In SF
# record exactly as it was - effectively parked out of the way, the same
# way an Excluded invoice doesn't block a fresh upload either.
# MANUALLY UPDATED is likewise NOT in this list - it's what Excluded/New
# Template/Data Mismatch becomes once usp_ExpireStaleUnresolved parks it as
# permanently unresolved; a re-upload of a Manually Updated invoice must
# fall through to DUPLICATE, never merge back in.
# KEEP IN SYNC with usp_GetProcessedInvoices' own copy of this list.
# G/L CODE DOESN'T EXIST (EXPENSES only - see processor.py) is included for
# the same reason EXCLUDED/NEW TEMPLATE/UNSUPPORTED are: its fix is a
# corrected scan re-uploaded, not a web-form edit, so a re-upload must merge
# into the existing header rather than being flagged a duplicate.
# BUYER ORDER NO DOESN'T EXIST (PART) is included too: its fix can be the
# same PDF re-uploaded with the PO typed at the end of its file name (see
# buyer_order.po_from_filename), which must update this record, not add a
# second one. Because that re-upload carries a different PO than the saved
# (blank/doubtful) one, processor.py matches it on Invoice No. + vendor
# alone (PoUnresolved below), never on the PO.
_REPROCESSABLE_STATUSES = ("EXCLUDED", "NEW TEMPLATE", "UNSUPPORTED", "G/L CODE DOESN'T EXIST",
                           "BUYER ORDER NO DOESN'T EXIST")


def reprocess_reworkable_header(existing_header_id, new_header_id):
    """After a fresh save_grouped() insert created `new_header_id` for an
    invoice whose only prior record (`existing_header_id`) is in one of
    _REPROCESSABLE_STATUSES, merge the newly-inserted row's data back onto
    the EXISTING Header and Tracker rows in place (same Id - the invoice a
    user has been looking at stays the same record, genuinely updated, not
    replaced by a new one), replace its Line/Reservation children with the
    freshly-inserted ones (re-parented onto the existing header - counts
    can legitimately differ from before, so there's no stable old-row-to-
    new-row identity to update against), then discard the now-empty
    temporary new_header_id shell. Re-checks the existing tracker's status
    itself (not just trusting a caller's earlier read) so this can never
    silently overwrite a live invoice under any other status. The existing
    header's [No.] is preserved as-is (not overwritten by the new insert's
    blank one) - re-processing brings in fresh extracted data, not a fresh
    Document No.; whatever it already had (even blank) is left exactly as
    it is, to be minted fresh at the next download of whichever batch it
    ends up in regardless (see fetch_batch/_assign_document_numbers, which
    always re-mints on every download). BatchName, however, IS overwritten
    - a reprocessed invoice moves into the batch of the run that just
    reprocessed it (e.g. re-uploaded and re-Started alongside genuinely new
    files), not left behind in whatever batch it belonged to before.
    Sample: reprocess_reworkable_header(42, 57)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT s.StatusName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "WHERE pt.Purchase_Header_ID = ?",
            existing_header_id,
        )
        row = cur.fetchone()
        existing_status = (row[0] or "").strip().upper() if row else ""
        if not row or existing_status not in _REPROCESSABLE_STATUSES:
            return False

        # ---- Header: copy every real data column from new -> existing,
        # EXCEPT [No.] - re-processing brings in fresh extracted data, not
        # a fresh Document No.; whatever No. this invoice already had (even
        # blank) is left exactly as it is, to be minted at the next
        # download of whichever batch it ends up in (see fetch_batch) ----
        cur.execute(
            "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('dbo.tbl_Purchase_Header')")
        h_cols = [r[0] for r in cur.fetchall() if r[0] not in ("Id", "CreatedAt", "No.")]
        if h_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in h_cols)} FROM dbo.tbl_Purchase_Header WHERE Id = ?",
                new_header_id,
            )
            new_row = cur.fetchone()
            if new_row:
                set_clause = ", ".join(f"{_q(c)} = ?" for c in h_cols)
                cur.execute(
                    f"UPDATE dbo.tbl_Purchase_Header SET {set_clause} WHERE Id = ?",
                    *new_row, existing_header_id,
                )

        # ---- Line / Reservation: existing children replaced wholesale by
        # the freshly-inserted ones, re-parented onto the existing header ----
        for child_table in ("tbl_Purchase_Line", "tbl_Reservation_Entry"):
            cur.execute(f"DELETE FROM dbo.{child_table} WHERE Purchase_Header_ID = ?", existing_header_id)
            cur.execute(
                f"UPDATE dbo.{child_table} SET Purchase_Header_ID = ? WHERE Purchase_Header_ID = ?",
                existing_header_id, new_header_id,
            )

        # ---- Tracker: copy the new tracker's fields onto the EXISTING
        # tracker row in place (clears IsExcluded/PriorStatusID, adopts the
        # fresh verdict/status), then drop the temporary new tracker.
        # BatchName IS included here (not excluded) - a reprocessed invoice
        # moves into the batch of the run that just reprocessed it, same as
        # any genuinely new file in that same run, rather than staying
        # associated with whatever batch it belonged to before ----
        cur.execute(
            "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('dbo.tbl_Purchase_Tracker')")
        t_cols = [r[0] for r in cur.fetchall()
                  if r[0] not in ("Id", "Purchase_Header_ID", "CreatedById", "CreatedDatetime")]
        if t_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in t_cols)} FROM dbo.tbl_Purchase_Tracker "
                "WHERE Purchase_Header_ID = ?",
                new_header_id,
            )
            new_row = cur.fetchone()
            if new_row:
                set_clause = ", ".join(f"{_q(c)} = ?" for c in t_cols)
                cur.execute(
                    f"UPDATE dbo.tbl_Purchase_Tracker SET {set_clause} WHERE Purchase_Header_ID = ?",
                    *new_row, existing_header_id,
                )

        cur.execute(
            "UPDATE dbo.tbl_InputFile_Log SET Purchase_Header_ID = ? WHERE Purchase_Header_ID = ?",
            existing_header_id, new_header_id,
        )
        cur.execute("DELETE FROM dbo.tbl_Purchase_Tracker WHERE Purchase_Header_ID = ?", new_header_id)
        cur.execute("DELETE FROM dbo.tbl_Purchase_Header WHERE Id = ?", new_header_id)
        # No _mark_batch_reincluded call here: since the invoice now moves
        # into the NEW batch entirely (see the BatchName note above), its
        # OLD batch no longer contains it at all - marking the old batch
        # "reincluded" wouldn't reflect anything real about it anymore,
        # and the new batch is freshly Created and already
        # displays accurately as such.
        conn.commit()
        return True
    finally:
        conn.close()


# Any invoice reaching one of these means the batch's Document No.
# sequence may already be partly committed (Loaded into Navision, or
# deliberately dropped) - see _batch_status_and_lock/batch_is_locked.
# Excluded is deliberately NOT here: it's ignored entirely (see
# _BATCH_IGNORED_STATUSES) and never locks the batch on its own - the
# batch's lock state is always driven by its currently-included invoices.
_BATCH_LOCK_STATUSES = ("LOADED", "POSTED", "COMPLETED", "REJECTED BY ACCOUNTS")


# Statuses ignored entirely when deciding whether a batch is "cleared" (see
# _batch_is_cleared) or computing its status label (see
# _batch_status_and_lock). Each is either inert (Excluded/Duplicate never
# need further action - a duplicate is already handled under a different
# header) or off on its own separate resolution path (New Template needs
# retraining, Data Mismatch needs a data fix, Pending In SF needs Service
# First to catch up, Manually Updated is permanently parked and will never
# move again - see usp_ExpireStaleUnresolved, Unsupported needs either a
# proper non-scanned copy of the file or allow_scanned_pdfs_* turned on)
# that shouldn't hold up this batch's own status label, or any batch behind
# it, indefinitely - e.g. 9 real invoices Loaded plus 1 still Pending In SF
# must show the batch as LOADED, not stuck looking unresolved forever
# waiting on a part SF may take days to receive. Same reasoning for
# Unsupported: a batch with everything else Completed but one Unsupported
# invoice sitting in it must still show COMPLETED, not stay IN PROGRESS
# forever over a file nothing further can be done with until it's fixed and
# re-uploaded as its own, separate, new invoice.
_BATCH_IGNORED_STATUSES = (
    "EXCLUDED", "NEW TEMPLATE", "DUPLICATE", "DATA MISMATCH", "PENDING IN SF",
    "MANUALLY UPDATED", "UNSUPPORTED",
)


def _batch_is_cleared(counts):
    """True if every invoice in a batch NOT in _BATCH_IGNORED_STATUSES has
    reached LOADED/POSTED/COMPLETED/REJECTED BY ACCOUNTS, OR none of them
    have reached that far YET (still sitting at Ready To Load, say) - a
    batch that hasn't started doesn't hold up a later batch either. Only
    PARTIAL progress - some invoices Loaded/Posted/Completed/Rejected,
    others still sitting at Ready To Load - counts as not cleared, since
    that's real, unfinished work for this batch specifically. Rejected By
    Accounts counts toward "cleared" (not just Loaded+) because a rejection
    doesn't get ahead of a later batch's own Document Nos. the way genuine
    unstarted work would - it already has its number; it just needs someone
    to fix and reload the one invoice, which shouldn't hold up every other
    batch behind it (see _batch_status_and_lock's REJECTED/lenient-label
    handling for the same reasoning)."""
    counted_total = sum(c for s, c in counts.items() if s not in _BATCH_IGNORED_STATUSES)
    cleared = (counts.get("LOADED", 0) + counts.get("POSTED", 0)
               + counts.get("COMPLETED", 0) + counts.get("REJECTED BY ACCOUNTS", 0))
    return cleared == 0 or cleared == counted_total


def _batch_status_and_lock(counts, downloaded, ever_reincluded=False):
    """(batch_status, locked) derived from a batch's {status: count} map and
    whether it's ever been downloaded. Precedence: Excluded > Completed >
    Loaded/Posted (all at least Loaded) > In Progress > Downloaded > Created. The label
    is always computed from the batch's currently-INCLUDED invoices -
    Excluded ones are ignored entirely (see _BATCH_IGNORED_STATUSES) and
    never lock the batch or move its label off of what the remaining
    invoices would show on their own.
    - Created: nothing downloaded yet, nothing moved on.
    - Downloaded: the Excel has been pulled at least once, nothing moved on
      (an Excluded invoice sitting alongside all-Ready-To-Load invoices
      does NOT change this - it's ignored).
    - Loaded / Posted / Completed: every invoice outside
      _BATCH_IGNORED_STATUSES has reached at least Loaded (see
      _batch_is_cleared); the label is the LEAST advanced stage among them -
      3 Loaded + 2 Posted is "Loaded", 3 Posted + 2 Completed is "Posted".
      One Loaded invoice plus any number of Excluded/Data Mismatch/
      Duplicate/New Template invoices still counts as "Loaded".
    - In Progress: at least one invoice (outside _BATCH_IGNORED_STATUSES)
      has reached Loaded/Posted/Completed/Rejected but NOT every one has
      reached Loaded yet (see batch_is_locked/_batch_is_cleared) - real,
      partial progress. No more downloading or Document No./Entry No.
      renumbering for the WHOLE batch, since part of its sequence may
      already be committed. A batch where NOTHING has moved past Ready To
      Load yet is NOT "in progress" even if it has Excluded/Data Mismatch/
      Duplicate rows sitting in it - those don't represent real work
      started on this batch.
    - Excluded: every invoice in the batch is Excluded (none Completed) -
      the whole batch was dropped, not finished.
    - Completed: every invoice is Completed or Excluded (at least one
      actually Completed).
    A batch that has ever had a re-inclusion (ever_reincluded - see
    _batch_ever_reincluded, set by both the manual Include button and
    reprocessing an Excluded invoice back to a real status) is ALWAYS shown
    as at least Downloaded, taking priority even over "In Progress" - e.g.
    a batch already Loaded except for one invoice that got re-included and
    is sitting at Ready To Load again still shows Downloaded, not In
    Progress, since the point of including a file back in is exactly to
    download the batch again and mint IT a fresh number - the already-
    Loaded invoices elsewhere still keep the batch 'locked' (returned
    separately), so nothing about them gets renumbered by that download."""
    total = sum(counts.values())
    locked = any(counts.get(s, 0) > 0 for s in _BATCH_LOCK_STATUSES)
    if total > 0 and counts.get("EXCLUDED", 0) == total:
        return "EXCLUDED", locked

    completed_or_excluded = counts.get("COMPLETED", 0) + counts.get("EXCLUDED", 0)
    if total > 0 and completed_or_excluded == total:
        return "COMPLETED", locked

    # Every invoice left in this batch is in a parked/ignored status - all
    # MANUALLY UPDATED, all Data Mismatch, or a mix of ignored statuses
    # (anything in _BATCH_IGNORED_STATUSES other than the all-Excluded case
    # already handled above). There is no live invoice a future download
    # could mint a Document No. for, so - exactly like an all-Excluded batch -
    # this batch must NOT keep holding up a later batch on the same Document
    # No. format. Without this it falls through to "DOWNLOADED" below (it
    # still carries a tbl_BatchDownload row) and blocks forever even though
    # its work is finished/parked. Label it by its most common parked status
    # so the Dashboard still shows what happened; any label other than
    # DOWNLOADED/IN PROGRESS drops it out of the per-format block set (see
    # list_batches 'busy_by').
    if total > 0 and sum(c for s, c in counts.items()
                         if s not in _BATCH_IGNORED_STATUSES) == 0:
        parked = max((kv for kv in counts.items() if kv[1] > 0),
                     key=lambda kv: kv[1])[0]
        return parked, locked

    # Rejected By Accounts is folded into the LOADED tier for this label,
    # not treated as its own stage or ignored: an invoice must have already
    # been Loaded to be rejected, and needs exactly the same next step a
    # plain Loaded invoice does (fix it, then Load/Post it again) - so it
    # belongs at the Loaded tier, same as a Loaded invoice would. 9 Posted +
    # 1 Rejected shows "Loaded" (the least advanced tier reached, same rule
    # as 3 Loaded + 2 Posted = Loaded); all 10 Rejected also shows "Loaded"
    # for the same reason - every one of them needs the same next action.
    # _batch_is_cleared already folds Rejected into "cleared" the same way.
    counted_total = sum(c for s, c in counts.items() if s not in _BATCH_IGNORED_STATUSES)
    effective_loaded = counts.get("LOADED", 0) + counts.get("REJECTED BY ACCOUNTS", 0)
    reached = {
        s for s, c in (
            ("LOADED", effective_loaded),
            ("POSTED", counts.get("POSTED", 0)),
            ("COMPLETED", counts.get("COMPLETED", 0)),
        ) if c > 0
    }
    if counted_total > 0 and reached and _batch_is_cleared(counts):
        # Every counted invoice is at least Loaded (or Rejected, folded in
        # above): the batch shows the least advanced stage among them.
        return next(s for s in ("LOADED", "POSTED", "COMPLETED") if s in reached), locked
    if ever_reincluded:
        return "DOWNLOADED", locked
    if locked:
        return "IN PROGRESS", locked
    if downloaded:
        return "DOWNLOADED", locked
    return "CREATED", locked


def list_batches():
    """Batches (newest first), each with a per-status count map keyed by status
    name (one entry per StatusID that occurs in the batch's tracker rows),
    plus a derived batch_status ('CREATED' / 'DOWNLOADED' / 'LOADED' / 'POSTED' /
    'COMPLETED' / 'EXCLUDED' - see _batch_status_and_lock), 'locked' (Document No./Entry No.
    renumbering must be disabled - see batch_is_locked), and
    'blocked_by' (names of EARLIER, not-yet-cleared batches that must reach
    Loaded/Posted/Completed - see _batch_is_cleared - before THIS batch may
    be downloaded at all; batches must download in order so a later
    batch's Document Nos. never get ahead of an earlier one still pending).
    Sample: list_batches()
    Returns [{batch, created, headers, exportable, counts, batch_status, locked,
    blocked_by, doc_no_first, doc_no_last, entry_no_first, entry_no_last}] - the
    last four are the actual minted Document No./Entry No. range across the
    batch's invoices (None if nothing's been minted yet, e.g. still at Ready
    to Load)."""
    ensure_menu_schema()
    # tbl_BatchDownload's LastDocNo/LastEntryNo columns (below) are added by
    # this same migration that mark_batch_downloaded/get_batch_download_
    # history already call - on a fresh deploy where nothing else has
    # triggered it yet, _table_exists alone isn't enough: the table can
    # exist without these columns, and the SELECT below would error with
    # "Invalid column name" and take the whole batch list down with it.
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ListBatches")

        # Result set 1: per-batch summary (ordered newest first).
        order, by_batch = [], {}
        for r in cur.fetchall():
            batch = r[0]
            by_batch[batch] = {
                "batch": batch,
                "created": str(r[1]) if r[1] is not None else "",
                "headers": r[2] or 0,
                "exportable": r[3] or 0,
                "counts": {},
            }
            order.append(batch)

        # Result set 2: per (batch, status) tracker-row counts.
        cur.nextset()
        for r in cur.fetchall():
            batch, _sid, sname, cnt = r[0], r[1], r[2], r[3]
            if batch in by_batch and sname:
                by_batch[batch]["counts"][sname] = cnt or 0

        downloaded = set()
        last_numbers = {}
        if _table_exists(cur, "tbl_BatchDownload") and order:
            placeholders = ", ".join("?" for _ in order)
            cur.execute(
                f"SELECT BatchName, LastDocNo, LastEntryNo FROM dbo.tbl_BatchDownload "
                f"WHERE BatchName IN ({placeholders})",
                *order)
            for bn, doc_no, entry_no in cur.fetchall():
                downloaded.add(bn)
                last_numbers[bn] = (doc_no, entry_no)

        reincluded = set()
        if _table_exists(cur, "tbl_BatchReIncluded") and order:
            placeholders = ", ".join("?" for _ in order)
            cur.execute(
                f"SELECT BatchName FROM dbo.tbl_BatchReIncluded WHERE BatchName IN ({placeholders})",
                *order)
            reincluded = {r[0] for r in cur.fetchall()}

        # First/last Document No. / Entry No. actually minted for each batch
        # - shown on the Dashboard once a batch is past Ready to Load (no
        # longer has its own editable override box, see Dashboard.jsx), so a
        # Super Admin can see the real range without opening History. "No."
        # only exists once the field mapping has produced it (same guard
        # every other header-column query uses); Document No. sorts
        # correctly as a plain string since every mint is the same fixed-
        # width zero-padded prefix (see _assign_document_numbers) - MIN/MAX
        # need no numeric parsing here, only the frontend's own display
        # strips the prefix.
        doc_no_range = {}
        if order and _hdr_col(cur, "No."):
            placeholders = ", ".join("?" for _ in order)
            cur.execute(
                f"SELECT pt.BatchName, MIN(h.[No.]), MAX(h.[No.]) "
                f"FROM dbo.tbl_Purchase_Tracker pt "
                f"JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID "
                f"WHERE pt.BatchName IN ({placeholders}) AND h.[No.] IS NOT NULL AND h.[No.] <> '' "
                f"GROUP BY pt.BatchName",
                *order)
            doc_no_range = {bn: (first, last) for bn, first, last in cur.fetchall()}

        # Entry No. is a plain integer (no prefix) minted onto every
        # Reservation Entry row of the batch (see _mint_entry_numbers) - cast
        # for a numeric MIN/MAX rather than a string one, which would sort
        # "10" before "9".
        entry_no_range = {}
        if order and _table_exists(cur, "tbl_Reservation_Entry"):
            placeholders = ", ".join("?" for _ in order)
            cur.execute(
                f"SELECT pt.BatchName, MIN(TRY_CAST(r.[Entry No.] AS INT)), "
                f"       MAX(TRY_CAST(r.[Entry No.] AS INT)) "
                f"FROM dbo.tbl_Purchase_Tracker pt "
                f"JOIN dbo.tbl_Reservation_Entry r ON r.Purchase_Header_ID = pt.Purchase_Header_ID "
                f"WHERE pt.BatchName IN ({placeholders}) AND r.[Entry No.] IS NOT NULL AND r.[Entry No.] <> '' "
                f"GROUP BY pt.BatchName",
                *order)
            entry_no_range = {bn: (first, last) for bn, first, last in cur.fetchall()}

        for batch in order:
            row = by_batch[batch]
            row["batch_status"], row["locked"] = _batch_status_and_lock(
                row["counts"], batch in downloaded, batch in reincluded)
            last_doc_no, last_entry_no = last_numbers.get(batch, (None, None))
            row["last_doc_no"] = last_doc_no
            row["last_entry_no"] = last_entry_no
            row["doc_no_first"], row["doc_no_last"] = doc_no_range.get(batch, (None, None))
            row["entry_no_first"], row["entry_no_last"] = entry_no_range.get(batch, (None, None))

        # `order` is BatchName DESC (newest first), so everything AFTER a
        # batch in this list was created BEFORE it - exactly the "earlier
        # batches" a download must wait on. Batches must clear in creation
        # order, so this is computed once here rather than left to the
        # caller to get right.
        # Both download rules apply only between batches whose templates
        # share a Document No. format (template PO Number Format): batches
        # on a different format number their own series, so their teams
        # can download side by side; two templates on the SAME format
        # still wait for each other.
        series = _batch_series(cur, order)
        for b in order:
            by_batch[b]["series"] = sorted(series.get(b) or {"*"})

        def shares(a, b):
            sa, sb = series.get(a) or {"*"}, series.get(b) or {"*"}
            return "*" in sa or "*" in sb or bool(sa & sb)

        cleared = {b: _batch_is_cleared(by_batch[b]["counts"]) for b in order}
        for i, batch in enumerate(order):
            earlier = order[i + 1:]
            by_batch[batch]["blocked_by"] = [b for b in earlier if not cleared[b] and shares(batch, b)]
            # Other batches on the same Document No. format sitting
            # Downloaded / In Progress: only one per format may be out.
            by_batch[batch]["busy_by"] = [
                b for b in order
                if b != batch and by_batch[b].get("batch_status") in ("DOWNLOADED", "IN PROGRESS")
                and shares(batch, b)]

        # Returned oldest-first: the batch that needs attention first (to
        # unblock everything newer) leads the list.
        return [by_batch[b] for b in reversed(order)]
    finally:
        conn.close()


def _batch_series(cur, batch_names):
    """{batch: {Document No. format}} - the PO Number Format of each
    batch's invoices' templates (tracker TemplateKey), else of the template
    its batch name ends with. A batch whose format can't be told gets
    {"*"}: it is treated as sharing a format with every batch (the safe,
    old behaviour). Sample: _batch_series(cur, ["PIIPS_Batch_..._PT_PART_Services_Chennai"])
    -> {"PIIPS_Batch_..._PT_PART_Services_Chennai": {"PIIPSPO-2627-"}}"""
    if not batch_names:
        return {}
    cur.execute("SELECT TemplateKey, ISNULL(PONumberFormat, '') FROM dbo.tbl_Template")
    fmt_by_key = {k: (f or "").strip() for k, f in cur.fetchall() if k}
    cur.execute(
        "SELECT DISTINCT pt.BatchName, ISNULL(pt.TemplateKey, '') FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
        "WHERE pt.BatchName IN (SELECT [value] FROM OPENJSON(?))",
        json.dumps(list(batch_names)))
    out = {b: set() for b in batch_names}
    unresolved = set()
    for batch, key in cur.fetchall():
        fmt = fmt_by_key.get(key)
        if fmt:
            out.setdefault(batch, set()).add(fmt)
        else:
            unresolved.add(batch)
    # Invoices with no (or an unknown) template: fall back to the batch
    # name's template suffix ("..._PT_PART_Services_Chennai"), longest first.
    by_suffix = sorted(((k.replace("\\", "_"), f) for k, f in fmt_by_key.items() if f),
                       key=lambda kv: -len(kv[0]))
    for batch in batch_names:
        if out[batch] and batch not in unresolved:
            continue
        hit = next((f for suffix, f in by_suffix if batch.endswith(suffix)), None)
        if hit:
            out[batch].add(hit)
        else:
            out[batch] = {"*"}
    return out


def is_batch_locked(batch_name):
    """Public wrapper for batch_is_locked() - opens its own connection.
    Sample: is_batch_locked('PIIPS_Batch_20260722_101500')"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        return batch_is_locked(conn.cursor(), batch_name)
    finally:
        conn.close()


def batch_invoice_type(batch_name):
    """This batch's own invoice type ('PART'/'SERVICE'/'EXPENSES'), or None
    if the batch has no rows at all. A batch is always one single invoice
    type - minted per <Entity>\\<InvoiceType>\\<Name> template key (see
    processor.py's _batch_name_for) - so one row is all there ever is.
    Sample: batch_invoice_type('PIIPS_Batch_20260722_101500_PT_EXPENSES_Services_Chennai')
        -> 'EXPENSES'"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT TOP 1 it.InvoiceTypeName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
            "WHERE pt.BatchName = ?",
            batch_name,
        )
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def mark_batch_downloaded(batch_name, user_id=None, doc_no=None, entry_no=None):
    """Record that a batch's Excel was just downloaded (for the Dashboard's
    Batch Status column - see list_batches). Upserts one row per batch.
    `doc_no`/`entry_no` are this download's actual first minted Document
    No./Entry No. (not necessarily a user-typed override - see app.py's
    download_batch, which passes whatever ended up in the exported sheet
    either way) - stored on tbl_BatchDownload so the Dashboard can
    pre-fill its Document No./Entry No. boxes with what was last used
    (see list_batches' last_doc_no/last_entry_no), and included in this
    download's own tbl_Audit_Event row so Batch History shows exactly
    what was downloaded, not just when.
    Sample: mark_batch_downloaded('PIIPS_Batch_20260722_101500', doc_no='PIIPSPO-2627-000001', entry_no='1001')"""
    if not batch_name:
        return
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if not _table_exists(cur, "tbl_BatchDownload"):
            return
        cur.execute(
            "UPDATE dbo.tbl_BatchDownload SET LastDownloadedAt = GETDATE(), "
            "DownloadCount = DownloadCount + 1, LastDocNo = ?, LastEntryNo = ? "
            "WHERE BatchName = ?",
            doc_no, entry_no, batch_name)
        if cur.rowcount == 0:
            cur.execute(
                "INSERT INTO dbo.tbl_BatchDownload "
                "(BatchName, FirstDownloadedAt, LastDownloadedAt, DownloadCount, LastDocNo, LastEntryNo) "
                "VALUES (?, GETDATE(), GETDATE(), 1, ?, ?)",
                batch_name, doc_no, entry_no)
        conn.commit()
    finally:
        conn.close()
    detail = "Batch Excel downloaded"
    if doc_no or entry_no:
        detail += f" (Document No. {doc_no or '—'}, Entry No. {entry_no or '—'})"
    log_event("BATCH_DOWNLOADED", batch=batch_name, user_id=user_id, entity="BATCH",
              detail=detail)


def get_batch_download_history(batch_name, limit=200):
    """Who/when created this batch (BATCH_PROCESSED, logged once per batch
    by the processing run itself) and every subsequent download it's had
    (BATCH_DOWNLOADED, with whatever Document No./Entry No. that download
    used) - the Dashboard's per-batch History button (Super Admin only).
    A batch that's never been downloaded still shows its own creation
    event here instead of an empty list - BATCH_PROCESSED was always being
    logged (see processor.py's batch-finish step), this just wasn't
    reading it back. Reads tbl_Audit_Event WHERE Entity='BATCH' AND
    BatchName=batch_name, newest first.
    Sample: get_batch_download_history('PIIPS_Batch_20260722_101500')"""
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT a.Id, a.EventDatetime, a.Action, a.Detail, COALESCE(NULLIF(u.FullName, ''), u.UserName) AS UserName "
            "FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId "
            "WHERE a.Entity = 'BATCH' AND a.Action IN ('BATCH_PROCESSED', 'BATCH_DOWNLOADED') "
            "AND a.BatchName = ? "
            "ORDER BY a.EventDatetime DESC", batch_name)
        cols = ["Id", "EventDatetime", "Action", "Detail", "UserName"]
        out = [dict(zip(cols, r)) for r in cur.fetchall()][:limit]
        for row in out:
            row["EventDatetime"] = row["EventDatetime"].strftime("%d-%m-%Y %H:%M:%S") if row["EventDatetime"] else ""
        return out
    finally:
        conn.close()


def list_statuses():
    """Ordered [(StatusId, StatusName), ...] from tbl_status — used to render a
    stable column per status in the dashboard batches table.
    Sample: list_statuses()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if not _table_exists(cur, "tbl_status"):
            return []
        cur.execute("SELECT StatusId, StatusName FROM dbo.tbl_status ORDER BY StatusId")
        return [(r[0], r[1]) for r in cur.fetchall()]
    finally:
        conn.close()


# Same pattern as excel_export._DOC_NO_SUFFIX_RE - splits a doc number into
# its prefix and trailing numeric sequence (e.g. "PO-2627-000010" ->
# ("PO-2627-", "000010")) so a changed PO_Number_Format can be re-applied
# to an existing sequence without disturbing the sequence itself.
_DOC_NO_SUFFIX_RE = re.compile(r"^(.*?)(\d+)$")


def _next_doc_no_seq(cur, po_fmt, exclude_header_ids=None):
    """Next sequence number for a PO_Number_Format prefix, continuing from
    the highest number already used in tbl_Purchase_Header.[No.] under that
    exact prefix - never restarting at 1 for a fresh batch/run - so two
    separate downloads that happen to share a prefix can never mint the
    same Document No.

    `exclude_header_ids` (the header(s) about to be re-minted in this very
    call - see _assign_document_numbers, which re-mints every header in the
    batch on every download, even ones that already have a number) are left
    out of the "already used" scan. Without this, a batch's own current
    numbers would always count against itself, so a re-download could never
    reuse the range an Excluded sibling just freed (see set_excluded, which
    clears an Excluded invoice's [No.] entirely) - the remaining included
    invoices would just keep climbing to ever-higher numbers on every
    re-download instead of closing the gap and staying in their original
    order."""
    like_escaped = po_fmt.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    exclude_ids = {h for h in (exclude_header_ids or []) if h is not None}
    cur.execute(
        "SELECT Id, [No.] FROM dbo.tbl_Purchase_Header WHERE [No.] LIKE ? ESCAPE '\\'",
        like_escaped + "%",
    )
    best = 0
    for header_id, no in cur.fetchall():
        if header_id in exclude_ids or not no or not no.startswith(po_fmt):
            continue
        suffix = no[len(po_fmt):]
        if suffix.isdigit():
            best = max(best, int(suffix))
    return best + 1


def _batch_ever_reincluded(cur, batch_name):
    """True if this batch has ever had a previously-Excluded invoice
    Included back in (see set_excluded/_mark_batch_reincluded). Once that
    happens the batch is shown as at least Downloaded (not locked) even if
    every remaining invoice reverts to a pre-Loaded status (e.g. Ready To
    Load) - a re-inclusion is a real action taken on the batch, so it
    shouldn't quietly look freshly Created again.
    Sample: _batch_ever_reincluded(cur, 'PIIPS_Batch_20260722_101500')"""
    if not _table_exists(cur, "tbl_BatchReIncluded"):
        return False
    cur.execute("SELECT 1 FROM dbo.tbl_BatchReIncluded WHERE BatchName = ?", batch_name)
    return cur.fetchone() is not None


def _mark_batch_reincluded(cur, batch_name):
    """Record that batch_name has had a re-inclusion - see
    _batch_ever_reincluded. Idempotent; call within an already-open
    transaction (the caller commits)."""
    if not batch_name or not _table_exists(cur, "tbl_BatchReIncluded"):
        return
    cur.execute("SELECT 1 FROM dbo.tbl_BatchReIncluded WHERE BatchName = ?", batch_name)
    if cur.fetchone() is None:
        cur.execute(
            "INSERT INTO dbo.tbl_BatchReIncluded (BatchName, MarkedAt) VALUES (?, GETDATE())",
            batch_name)


def batch_is_locked(cur, batch_name):
    """True once at least one invoice in this batch has reached a status in
    _BATCH_LOCK_STATUSES (Loaded/Posted/Completed/Rejected). Excluded never
    locks the batch on its own - it's ignored entirely (see
    _BATCH_IGNORED_STATUSES) so the batch's lock state is always driven by
    its currently-INCLUDED invoices. From the locked point some of the
    batch's Document Nos. may already be committed in Navision (or
    deliberately dropped), so its [No.] sequence is frozen: fetch_batch
    must never renumber it on a re-download, and the whole batch can no
    longer be downloaded or have its Document No./Entry No. renumbered
    (see download_batch) - see also _batch_status_and_lock, which derives
    the same condition from counts already in hand. A re-inclusion
    (_batch_ever_reincluded) does NOT lock the batch - the point of
    including a file back in is to be able to download the batch again and
    mint it a fresh number.
    Sample: batch_is_locked(cur, 'PIIPS_Batch_20260722_101500')"""
    placeholders = ", ".join("?" for _ in _BATCH_LOCK_STATUSES)
    cur.execute(
        "SELECT COUNT(*) FROM dbo.tbl_Purchase_Tracker pt "
        "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
        f"WHERE pt.BatchName = ? AND s.StatusName IN ({placeholders})",
        batch_name, *_BATCH_LOCK_STATUSES)
    return cur.fetchone()[0] > 0


def _po_number_formats_for_headers(cur, header_ids):
    """{header_id: PO_Number_Format} resolved LIVE from each header's
    template, via its source file's path (tbl_InputFile_Log.RelPath ->
    template_store) - PO_Number_Format is never stored on
    tbl_Purchase_Header, so this always reflects the template's current
    setting, not a stale value frozen at processing time. A header whose
    template can't be resolved (deleted since, or no matching file log
    row) is simply absent from the result.

    Resolved via the header's own tbl_Purchase_Tracker.FileName, not a
    direct tbl_InputFile_Log.Purchase_Header_ID lookup: one physical
    upload can be split into several headers (a multi-page/multi-invoice
    batch PDF), but tbl_InputFile_Log still has just ONE row per upload
    ("one row per uploaded file"), FK'd to only the first header it
    produced - every sibling header sharing that same file must resolve
    through that same log row too, or they're wrongly reported as
    unresolvable."""
    header_ids = [h for h in header_ids if h is not None]
    if not header_ids:
        return {}
    placeholders = ",".join("?" * len(header_ids))
    # The header's own tracker TemplateKey (set from the folder it was
    # uploaded into when it was processed) comes first. The same PDF name
    # can have upload-log rows under several templates (e.g. tried under
    # Outlocation, then uploaded under Expenses), so a by-file-name lookup
    # alone could pick the wrong template's Document No. format.
    has_tkey = bool(_existing_cols(cur, "tbl_Purchase_Tracker", ["TemplateKey"]))
    cur.execute(
        f"SELECT Purchase_Header_ID, FileName"
        f"{', TemplateKey' if has_tkey else ''} FROM tbl_Purchase_Tracker "
        f"WHERE Purchase_Header_ID IN ({placeholders})",
        *header_ids,
    )
    filename_by_header, tkey_by_header = {}, {}
    for r in cur.fetchall():
        if r[1]:
            filename_by_header[r[0]] = r[1]
        if has_tkey and r[2] and str(r[2]).strip():
            tkey_by_header[r[0]] = str(r[2]).strip()

    # Fallback for headers with no TemplateKey: the LATEST upload of that
    # file name (not an arbitrary one).
    relpath_by_filename = {}
    filenames = list({fn for h, fn in filename_by_header.items() if h not in tkey_by_header})
    if filenames:
        fn_placeholders = ",".join("?" * len(filenames))
        cur.execute(
            f"SELECT FileName, RelPath FROM tbl_InputFile_Log "
            f"WHERE FileName IN ({fn_placeholders}) AND RelPath IS NOT NULL "
            f"ORDER BY InitiatedDatetime DESC, Id DESC",
            *filenames,
        )
        for fname, relpath in cur.fetchall():
            relpath_by_filename.setdefault(fname, relpath)

    if not tkey_by_header and not relpath_by_filename:
        return {}
    from backend.db import template_store
    current_templates = get_templates_data()
    result = {}
    for header_id in header_ids:
        key = tkey_by_header.get(header_id)
        if not key:
            rel = relpath_by_filename.get(filename_by_header.get(header_id))
            if not rel:
                continue
            entity, invoice_type, name = template_store.entity_type_name_from_relpath(rel)
            if entity is None:
                continue
            key = f"{entity}\\{invoice_type}\\{name}"
        current = current_templates.get(key)
        if current is None:
            continue
        result[header_id] = current.get("PO_Number_Format", "") or ""
    return result


def _find_no_collision(cur, id_to_no, batch_name=None):
    """Check a proposed {header_id: no} mapping against every header
    ALREADY in the table before it's written. Returns (no, other_batch)
    for the first Document No. that's already in use by a header in a
    DIFFERENT batch, or None if the whole mapping is safe to write. Used by
    both the default per-download minting (_assign_document_numbers) and a
    user's custom renumber (write_document_numbers) so a duplicate Document
    No. across two batches is refused outright rather than silently
    written - see the callers for what happens on a collision.

    Pass `batch_name` (the batch the caller is writing) so a match that
    belongs to that SAME batch is never treated as a collision. Without
    this, re-downloading a batch that has an Excluded invoice (which
    permanently keeps its own old Document No. - usp_FetchBatch's @idset
    stops offering it for re-minting once Excluded) could see its own
    sibling's frozen number and refuse the whole re-download, reporting
    that batch as colliding "with another batch" that is, confusingly,
    itself."""
    for header_id, no in id_to_no.items():
        if not no:
            continue
        cur.execute(
            "SELECT TOP 1 pt.BatchName FROM dbo.tbl_Purchase_Header h "
            "LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = h.Id "
            "WHERE h.[No.] = ? AND h.Id <> ?",
            no, header_id)
        row = cur.fetchone()
        if row and (not batch_name or (row[0] or "") != batch_name):
            return no, row[0]
    return None


def _no_collision_error(no, other_batch):
    return ValueError(
        f"The No. '{no}' is already processed with another batch"
        + (f" ('{other_batch}')" if other_batch else "")
        + " - download aborted, nothing was changed. Refresh and try again."
    )


def _assign_document_numbers(cur, header_rows, batch_name=None):
    """Mint a FRESH, real, globally-unique Document No. for every header
    row passed in - every call re-mints, even a header that already has
    one (see fetch_batch, which skips calling this entirely once the batch
    is locked) - continuing each header's live template PO_Number_Format's
    sequence from whatever's already used OUTSIDE this same set of headers,
    and writes it directly to tbl_Purchase_Header.[No.] (propagated onto
    that header's tbl_Purchase_Line.[Document No.] / tbl_Reservation_Entry.
    [Source ID] rows). Mutates each row's "No."/"PO_Number_Format" in
    place; PO_Number_Format is resolved live here, never stored.

    Headers are numbered in ascending Id (original creation) order - so
    excluding one invoice and re-downloading closes the gap it leaves and
    keeps the rest in their original relative order, rather than each
    header just climbing to an ever-higher number on every re-download
    (see _next_doc_no_seq, which excludes this same header set from its
    own "already used" scan so a batch's own current numbers never block
    reusing the range an Excluded sibling just freed - see set_excluded).

    Computes every header's new number FIRST and checks the whole set for
    a collision against another batch's already-persisted [No.] (see
    _find_no_collision, passed this same `batch_name` so a match that's
    actually one of this batch's OWN other headers is never treated as a
    collision) before writing anything - raises ValueError and writes
    nothing at all if one is found (a concurrent download's race), rather
    than silently letting two batches share a Document No.

    Document No. always comes from the invoice's own template - never a
    made-up fallback - so a header whose live PO_Number_Format can't be
    resolved at all is refused outright instead of silently using its
    vendor Invoice No. (which looked like an arbitrary/random number next
    to the expected PO-format sequence). In normal use this is unreachable:
    template_store.save_template refuses to rename a template that already
    has batches/invoices under it, and a UI "Delete" only deactivates a
    template (keeps the row, so its PO_Number_Format stays resolvable) -
    this only fires if a template row was hard-deleted or renamed outside
    the app entirely while invoices still referenced its old path."""
    header_rows = sorted(header_rows, key=lambda r: r.get("Id") or 0)
    header_ids = [row.get("Id") for row in header_rows]
    po_fmt_by_header = _po_number_formats_for_headers(cur, header_ids)
    unresolved = [
        row for row in header_rows
        if row.get("Id") is not None and not po_fmt_by_header.get(row.get("Id"))
    ]
    if unresolved:
        listing = "\n".join(
            f"- {(row.get('InvoiceNo') or ('header #' + str(row.get('Id')))).strip()}"
            for row in unresolved
        )
        raise ValueError(
            "Can't mint a Document No. for the following invoice(s) - their "
            "template's PO Number Format is blank, or the template has been "
            "renamed/deleted since they were processed:\n"
            f"{listing}\nFix the template (set/restore its PO Number Format), "
            "then try the download again."
        )

    seq_by_prefix = {}
    proposed = {}
    for row in header_rows:
        header_id = row.get("Id")
        if header_id is None:
            continue
        po_fmt = po_fmt_by_header[header_id]
        row["PO_Number_Format"] = po_fmt
        if po_fmt not in seq_by_prefix:
            seq_by_prefix[po_fmt] = _next_doc_no_seq(cur, po_fmt, header_ids)
        new_no = f"{po_fmt}{seq_by_prefix[po_fmt]:06d}"
        seq_by_prefix[po_fmt] += 1
        proposed[header_id] = new_no

    collision = _find_no_collision(cur, proposed, batch_name)
    if collision:
        raise _no_collision_error(*collision)

    for row in header_rows:
        header_id = row.get("Id")
        if header_id not in proposed:
            continue
        new_no = proposed[header_id]
        row["No."] = new_no
        cur.execute("UPDATE dbo.tbl_Purchase_Header SET [No.] = ? WHERE Id = ?", new_no, header_id)
        if _existing_cols(cur, "tbl_Purchase_Line", ["Document No."]):
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Line SET [Document No.] = ? WHERE Purchase_Header_ID = ?",
                new_no, header_id)
        if _table_exists(cur, "tbl_Reservation_Entry") and _existing_cols(cur, "tbl_Reservation_Entry", ["Source ID"]):
            cur.execute(
                "UPDATE dbo.tbl_Reservation_Entry SET [Source ID] = ? WHERE Purchase_Header_ID = ?",
                new_no, header_id)


def write_document_numbers(id_to_no, batch_name=None):
    """Bulk-write an explicit {header_id: no} mapping straight to
    tbl_Purchase_Header.[No.] (used for a user-chosen custom renumber, see
    excel_export.renumber_batch), propagating each value onto that header's
    Purchase_Line.[Document No.] and Reservation_Entry.[Source ID] rows the
    same way. Checks the whole mapping against every other header's
    already-persisted [No.] first (see _find_no_collision) and writes
    nothing at all - raising ValueError instead - if a custom-chosen number
    collides with one another batch already has. Pass `batch_name` (the
    batch being renumbered) so a match against one of its OWN other headers
    is never treated as a collision.
    Sample: write_document_numbers({42: 'PO-2627-000010'}, 'PIIPS_Batch_20260722_101500')"""
    pairs = [(int(i), n) for i, n in (id_to_no or {}).items() if i is not None and n]
    if not pairs:
        return
    conn = get_connection()
    try:
        cur = conn.cursor()
        collision = _find_no_collision(cur, dict(pairs), batch_name)
        if collision:
            raise _no_collision_error(*collision)
        cur.executemany(
            "UPDATE dbo.tbl_Purchase_Header SET [No.] = ? WHERE Id = ?",
            [(n, i) for i, n in pairs])
        cur.executemany(
            "UPDATE dbo.tbl_Purchase_Line SET [Document No.] = ? WHERE Purchase_Header_ID = ?",
            [(n, i) for i, n in pairs])
        if _table_exists(cur, "tbl_Reservation_Entry"):
            cur.executemany(
                "UPDATE dbo.tbl_Reservation_Entry SET [Source ID] = ? WHERE Purchase_Header_ID = ?",
                [(n, i) for i, n in pairs])
        conn.commit()
    finally:
        conn.close()


def _find_entry_no_collision(cur, id_to_entry_no, batch_name=None):
    """Reservation Entry counterpart to _find_no_collision: checks a
    proposed {reservation_row_id: entry_no} mapping against every
    reservation row ALREADY in the table. Returns (entry_no, other_batch)
    for the first Entry No. already in use by a row in a DIFFERENT batch,
    or None if the whole mapping is safe to write. Pass `batch_name` so a
    match belonging to that SAME batch (e.g. an Excluded sibling's
    permanently-frozen Entry No.) is never treated as a collision - see
    _find_no_collision's docstring for why."""
    for row_id, entry_no in id_to_entry_no.items():
        if not entry_no:
            continue
        cur.execute(
            "SELECT TOP 1 pt.BatchName FROM dbo.tbl_Reservation_Entry r "
            "LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = r.Purchase_Header_ID "
            "WHERE r.[Entry No.] = ? AND r.Id <> ?",
            str(entry_no), row_id)
        row = cur.fetchone()
        if row and (not batch_name or (row[0] or "") != batch_name):
            return entry_no, row[0]
    return None


def _entry_no_collision_error(entry_no, other_batch):
    return ValueError(
        f"The Entry No. '{entry_no}' is already processed with another batch"
        + (f" ('{other_batch}')" if other_batch else "")
        + " - download aborted, nothing was changed. Refresh and try again."
    )


def _next_entry_no_seq(cur, exclude_row_ids=None):
    """Next sequential integer for Entry No., continuing from the highest
    already used in tbl_Reservation_Entry.[Entry No.] - never restarting at
    1 for a fresh batch/run, so two separate downloads can never mint the
    same Entry No. Unlike Document No. this has no prefix, just a plain
    running integer.

    `exclude_row_ids` (the reservation rows about to be re-minted in this
    very call) are left out of the scan - see _next_doc_no_seq's own
    docstring for why: without this, a batch's own current numbers would
    always count against itself and could never reuse the range an
    Excluded sibling's row just freed (see set_excluded)."""
    exclude_ids = {r for r in (exclude_row_ids or []) if r is not None}
    cur.execute(
        "SELECT Id, [Entry No.] FROM dbo.tbl_Reservation_Entry "
        "WHERE [Entry No.] IS NOT NULL AND [Entry No.] <> ''")
    best = 0
    for row_id, v in cur.fetchall():
        if row_id in exclude_ids:
            continue
        try:
            best = max(best, int(str(v).strip()))
        except (TypeError, ValueError):
            continue
    return best + 1


def _assign_entry_numbers(cur, res_rows, batch_name=None):
    """Mint a FRESH, real, globally-unique Entry No. for every reservation
    row passed in - every call re-mints, even a row that already has one
    (see fetch_batch, which skips calling this entirely once the batch is
    locked) - continuing the running sequence from whatever's already used
    outside this same set of rows (see _next_entry_no_seq), and writes it
    directly to tbl_Reservation_Entry.[Entry No.]. Rows are numbered in
    ascending Id order, same reasoning as _assign_document_numbers: excluding
    one invoice and re-downloading closes the gap it leaves instead of
    every remaining row climbing to an ever-higher number each time.
    Mutates each row's "Entry No." in place. Computes every row's new
    number first and checks the whole set for a collision against another
    batch's already-persisted Entry No. (see _find_entry_no_collision,
    passed this same `batch_name` so a match that's one of this batch's OWN
    other rows is never treated as a collision) before writing anything -
    raises ValueError and writes nothing at all if one is found, rather
    than silently letting two batches share an Entry No."""
    res_rows = sorted(res_rows, key=lambda r: r.get("Id") or 0)
    row_ids = [row.get("Id") for row in res_rows]
    seq = None
    proposed = {}
    for row in res_rows:
        row_id = row.get("Id")
        if row_id is None:
            continue
        if seq is None:
            seq = _next_entry_no_seq(cur, row_ids)
        proposed[row_id] = str(seq)
        seq += 1

    collision = _find_entry_no_collision(cur, proposed, batch_name)
    if collision:
        raise _entry_no_collision_error(*collision)

    for row_id, entry_no in proposed.items():
        cur.execute("UPDATE dbo.tbl_Reservation_Entry SET [Entry No.] = ? WHERE Id = ?", entry_no, row_id)
    for row in res_rows:
        row_id = row.get("Id")
        if row_id in proposed:
            row["Entry No."] = proposed[row_id]


def write_entry_numbers(id_to_entry_no, batch_name=None):
    """Bulk-write an explicit {reservation_row_id: entry_no} mapping
    straight to tbl_Reservation_Entry.[Entry No.] (used for a user-chosen
    custom renumber, see excel_export.renumber_batch). Checks the whole
    mapping against every other row's already-persisted Entry No. first
    (see _find_entry_no_collision) and writes nothing at all - raising
    ValueError instead - if a custom-chosen number collides with one
    another batch already has. Pass `batch_name` (the batch being
    renumbered) so a match against one of its OWN other rows is never
    treated as a collision.
    Sample: write_entry_numbers({7: '1001'}, 'PIIPS_Batch_20260722_101500')"""
    pairs = [(int(i), str(n)) for i, n in (id_to_entry_no or {}).items() if i is not None and n]
    if not pairs:
        return
    conn = get_connection()
    try:
        cur = conn.cursor()
        collision = _find_entry_no_collision(cur, dict(pairs), batch_name)
        if collision:
            raise _entry_no_collision_error(*collision)
        cur.executemany(
            "UPDATE dbo.tbl_Reservation_Entry SET [Entry No.] = ? WHERE Id = ?",
            [(n, i) for i, n in pairs])
        conn.commit()
    finally:
        conn.close()


def precheck_number_collisions(id_to_no, id_to_entry_no, batch_name=None):
    """Check a proposed Document No. mapping AND a proposed Entry No.
    mapping for collisions in one shared connection, before either
    write_document_numbers or write_entry_numbers runs. A custom renumber
    sets both at once via two separate calls that each commit
    independently - without this upfront check, a Document No. write could
    succeed and commit, only for the paired Entry No. write to then hit a
    collision and abort, leaving the Document No. change persisted despite
    the overall request failing with "nothing was changed". Pass
    `batch_name` (the batch being renumbered) so a match against one of its
    OWN other rows is never treated as a collision. Raises ValueError on
    the first collision found (of either kind); returns None if both
    mappings are safe to write.
    Sample: precheck_number_collisions({42: 'PO-2627-000010'}, {7: '1001'}, 'PIIPS_Batch_20260722_101500')"""
    no_pairs = [(int(i), n) for i, n in (id_to_no or {}).items() if i is not None and n]
    entry_pairs = [(int(i), str(n)) for i, n in (id_to_entry_no or {}).items() if i is not None and n]
    if not no_pairs and not entry_pairs:
        return
    conn = get_connection()
    try:
        cur = conn.cursor()
        if no_pairs:
            collision = _find_no_collision(cur, dict(no_pairs), batch_name)
            if collision:
                raise _no_collision_error(*collision)
        if entry_pairs:
            collision = _find_entry_no_collision(cur, dict(entry_pairs), batch_name)
            if collision:
                raise _entry_no_collision_error(*collision)
    finally:
        conn.close()


def fetch_batch(batch_name, sheet_cols):
    """
    Read a batch's rows from the 3 tables into {sheet: {columns, rows}}
    ready for excel_export.build_workbook_from_sheets. `sheet_cols` is the
    effective {sheet: [columns]} mapping. usp_FetchBatch returns three
    result sets (header, line, reservation), each with only the columns that
    actually exist on the table — restricted to headers not yet advanced
    past READY TO LOAD (see usp_FetchBatch's @idset).

    Every download re-mints and re-writes a fresh [No.] directly to
    tbl_Purchase_Header.[No.] for every header in the batch (propagated
    onto tbl_Purchase_Line.[Document No.] / tbl_Reservation_Entry.
    [Source ID]) - see _assign_document_numbers, which resolves each
    header's PO_Number_Format LIVE from its template (never stored) and
    continues that prefix's sequence from whatever's already used across
    the whole table, so it can never collide with a number minted by an
    earlier, separate download. EXCEPTION: once any invoice in this batch
    has reached LOADED/POSTED/COMPLETED/REJECTED BY ACCOUNTS, the whole
    batch's numbering is frozen (see batch_is_locked) - some of its numbers
    may already be committed in Navision, so a re-download must leave every
    [No.] exactly as it is. The rows are then re-read straight from the
    table so the export reflects exactly what's now persisted.
    advance_status's Load step never generates [No.] - it only
    duplicate-checks it.

    [Entry No.] on Reservation Entry works exactly the same way now: every
    download re-mints and re-writes a fresh one directly to
    tbl_Reservation_Entry.[Entry No.] (see _assign_entry_numbers), under
    the same batch_is_locked exception as [No.].

    Sample: fetch_batch('PIIPS_Batch_20260722_101500', {'Purchase Header': ['InvoiceNo'], 'Purchase Line': ['Description'], 'Reservation Entry': ['Serial No.']})
    """
    ensure_menu_schema()

    header_cols = list(sheet_cols.get("Purchase Header", []))
    line_cols = list(sheet_cols.get("Purchase Line", []))
    res_cols = list(sheet_cols.get("Reservation Entry", []))

    # Internal-only columns needed below — usp_FetchBatch includes whatever's
    # requested that actually exists as a real column, so this piggybacks on
    # the same dynamic-column mechanism without any SQL changes. Deduped so
    # a column already in the caller's own requested list isn't asked for
    # twice.
    header_req = list(dict.fromkeys(header_cols + ["Id", "No.", "InvoiceNo"]))
    line_req = list(dict.fromkeys(line_cols + ["Purchase_Header_ID", "Document No."]))
    res_req = list(dict.fromkeys(res_cols + ["Id", "Purchase_Header_ID", "Source ID", "Entry No."]))

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_FetchBatch ?, ?, ?, ?",
            batch_name,
            json.dumps(header_req),
            json.dumps(line_req),
            json.dumps(res_req),
        )

        def read_rows():
            names = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchall()
            if names == ["_empty"]:
                return []
            return [dict(zip(names, r)) for r in fetched]

        ph_r = read_rows()
        cur.nextset()
        pl_r = read_rows()
        cur.nextset()
        re_r = read_rows()

        # A re-download of a batch that already has at least one invoice
        # past Ready to Load (or Rejected) must never touch [No.] again —
        # see batch_is_locked. Otherwise mint fresh numbers for everything
        # still in the batch, then re-read all three result sets fresh
        # from the database so the export reflects exactly what's now
        # persisted (rather than an in-memory guess).
        if not batch_is_locked(cur, batch_name):
            _assign_document_numbers(cur, ph_r, batch_name)
            _assign_entry_numbers(cur, re_r, batch_name)
            conn.commit()

            cur.execute(
                "EXEC dbo.usp_FetchBatch ?, ?, ?, ?",
                batch_name,
                json.dumps(header_req),
                json.dumps(line_req),
                json.dumps(res_req),
            )
            ph_r = read_rows()
            cur.nextset()
            pl_r = read_rows()
            cur.nextset()
            re_r = read_rows()

        for row in ph_r:
            # Re-applied here (not just at save time in excel_export.py's
            # _link_override) so a download is correct even for invoices
            # saved before this prefix-strip existed - re.sub is a no-op on
            # a value that's already clean.
            if "Consignment Note No." in row:
                row["Consignment Note No."] = re.sub(
                    r"^[S5]PRPUR/?", "", row.get("Consignment Note No.") or "",
                    flags=re.IGNORECASE)

        # A freight/courier/forwarding line has no Navision item master
        # entry - BC books it as a fixed service line. Re-applied here (not
        # just at save time in excel_export.py's _freight_line_override) so
        # a download is correct even for a batch saved before this fix, same
        # reasoning as Consignment Note No. above.
        part_header_ids = set()
        if any(row.get("Type") == "Charge (Item)" for row in pl_r):
            cur.execute(
                "SELECT pt.Purchase_Header_ID FROM tbl_Purchase_Tracker pt "
                "JOIN tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
                "WHERE pt.BatchName = ? AND it.InvoiceTypeName = 'PART'",
                batch_name,
            )
            part_header_ids = {r[0] for r in cur.fetchall()}

        for row in pl_r:
            if (row.get("Type") == "Charge (Item)"
                    and row.get("Purchase_Header_ID") in part_header_ids):
                if "No." in row:
                    row["No."] = "FRIEGHT IN"
                if "GST Group Type" in row:
                    row["GST Group Type"] = "Service"
                if "GST Group Code" in row:
                    try:
                        rate = float(row.get("GST %") or 0)
                    except (TypeError, ValueError):
                        rate = 0
                    # `if rate else "Service"` would collapse a genuine
                    # 0% (falsy) back down to the bare fallback, losing
                    # the rate a freight line with no GST is legitimately
                    # supposed to show ("Service 0%", not just "Service").
                    row["GST Group Code"] = f"Service {rate:g}%"

        for row in re_r:
            # Forced here too (not just at save time), same reasoning as
            # Consignment Note No. above - a row saved before this fix
            # still has the old "Order" text rather than BC's numeric
            # Document Type option value.
            if "Source Subtype" in row:
                row["Source Subtype"] = "1"

        return {
            "Purchase Header": {"columns": header_cols, "rows": ph_r},
            "Purchase Line": {"columns": line_cols, "rows": pl_r},
            "Reservation Entry": {"columns": res_cols, "rows": re_r},
        }
    finally:
        conn.close()


def fetch_batch_readonly(batch_name, sheet_cols):
    """Read a batch's rows from the 3 tables, EXACTLY as currently persisted
    - a pure export, with none of fetch_batch()'s side effects: no [No.]/
    [Entry No.] minting and no write of any kind. Only READY TO LOAD
    invoices come back, the same rule as the normal download (see
    usp_FetchBatchAll's own @idset) - duplicates, loaded invoices and every
    other status are left out. Same
    {sheet: {columns, rows}} shape as fetch_batch, ready for excel_export.
    build_workbook_from_sheets - for the Dashboard's Super-Admin-only "just
    download the batch's existing data" button (app.py's /api/batches/
    export), which is deliberately NOT the same action as a real batch
    download (fetch_batch): nothing here ever mints a number, locks
    anything, or marks the batch downloaded.
    Sample: fetch_batch_readonly('PIIPS_Batch_20260722_101500', {'Purchase Header': ['InvoiceNo'], 'Purchase Line': ['Description'], 'Reservation Entry': ['Serial No.']})
    """
    ensure_menu_schema()

    header_cols = list(sheet_cols.get("Purchase Header", []))
    line_cols = list(sheet_cols.get("Purchase Line", []))
    res_cols = list(sheet_cols.get("Reservation Entry", []))

    header_req = list(dict.fromkeys(header_cols + ["Id", "No.", "InvoiceNo"]))
    line_req = list(dict.fromkeys(line_cols + ["Purchase_Header_ID", "Document No."]))
    res_req = list(dict.fromkeys(res_cols + ["Id", "Purchase_Header_ID", "Source ID", "Entry No."]))

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_FetchBatchAll ?, ?, ?, ?",
            batch_name,
            json.dumps(header_req),
            json.dumps(line_req),
            json.dumps(res_req),
        )

        def read_rows():
            names = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchall()
            if names == ["_empty"]:
                return []
            return [dict(zip(names, r)) for r in fetched]

        ph_r = read_rows()
        cur.nextset()
        pl_r = read_rows()
        cur.nextset()
        re_r = read_rows()

        # Same display-correctness fixups fetch_batch applies (these fix how
        # old/pre-existing rows render, not anything that writes to the DB).
        for row in ph_r:
            if "Consignment Note No." in row:
                row["Consignment Note No."] = re.sub(
                    r"^[S5]PRPUR/?", "", row.get("Consignment Note No.") or "",
                    flags=re.IGNORECASE)

        part_header_ids = set()
        if any(row.get("Type") == "Charge (Item)" for row in pl_r):
            cur.execute(
                "SELECT pt.Purchase_Header_ID FROM tbl_Purchase_Tracker pt "
                "JOIN tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
                "WHERE pt.BatchName = ? AND it.InvoiceTypeName = 'PART'",
                batch_name,
            )
            part_header_ids = {r[0] for r in cur.fetchall()}

        for row in pl_r:
            if (row.get("Type") == "Charge (Item)"
                    and row.get("Purchase_Header_ID") in part_header_ids):
                if "No." in row:
                    row["No."] = "FRIEGHT IN"
                if "GST Group Type" in row:
                    row["GST Group Type"] = "Service"
                if "GST Group Code" in row:
                    try:
                        rate = float(row.get("GST %") or 0)
                    except (TypeError, ValueError):
                        rate = 0
                    row["GST Group Code"] = f"Service {rate:g}%"

        for row in re_r:
            if "Source Subtype" in row:
                row["Source Subtype"] = "1"

        return {
            "Purchase Header": {"columns": header_cols, "rows": ph_r},
            "Purchase Line": {"columns": line_cols, "rows": pl_r},
            "Reservation Entry": {"columns": res_cols, "rows": re_r},
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Invoice lists for the dashboard pop-ups (by status / by batch) and the
# per-invoice include / exclude action.
# ---------------------------------------------------------------------------

def _hdr_col(cur, name):
    cur.execute("SELECT COL_LENGTH('dbo.tbl_Purchase_Header', ?)", name)
    return cur.fetchone()[0] is not None


def _line_col(cur, name):
    cur.execute("SELECT COL_LENGTH('dbo.tbl_Purchase_Line', ?)", name)
    return cur.fetchone()[0] is not None


def _invoice_type_from_source_json(path):
    """'PART'/'SERVICE' parsed from a SourceJson path
    (.../Output/<entity>/<invoice_type>/<name>/<file>.json), or '' if it
    can't be resolved (e.g. path too short, or predates the invoice-type
    folder structure)."""
    if not path:
        return ""
    parts = re.split(r"[\\/]+", path)
    # "Output" on older installs, "OUTPUT" now
    upper = [p.upper() for p in parts]
    try:
        i = upper.index("OUTPUT")
    except ValueError:
        return ""
    return parts[i + 2] if len(parts) > i + 2 else ""


def _page_from_source_json(path):
    """Best-effort 1-based page number from a SourceJson filename's "_N"
    suffix (see processor.py's `suffix = f"_{ctx['group_idx'] + 1}"` at
    save time) - used only as a LAST-RESORT fallback in _invoice_list when
    a row predates the real PageStart/PageEnd tracker columns (NULL there).
    group_idx is a group index, not necessarily a real page number once an
    invoice can span multiple physical pages (see ocr_engine.py's
    _merge_group) - a single-invoice file (no suffix) falls back to page 1."""
    if not path:
        return 1
    stem = re.sub(r"\.json$", "", os.path.basename(path), flags=re.IGNORECASE)
    m = re.search(r"_(\d+)$", stem)
    return int(m.group(1)) if m else 1


def _saved_sf_problem(json_path):
    """The wrong-mapping reason Service First's last check left in the
    invoice's JSON (see service_api._swapped_mapping_problem), or ""."""
    try:
        with open(json_path, "r", encoding="utf-8") as fp:
            return str(json.load(fp).get("sf_problem") or "")
    except (OSError, ValueError, TypeError):
        return ""


def _part_line_problems(cur, header_ids):
    """{header_id: [{"text", "item"?}, ...]} - in plain words, what is wrong
    between a PART invoice's lines and what Service First received: a line
    Service First does not know, or an item billed for more units than were
    received (see service_api._received_quantity_problem). Read from the
    saved rows, so it also explains invoices processed earlier.
    Sample: _part_line_problems(cur, [9733])"""
    out = {}
    ids = [int(h) for h in header_ids]
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        lines, received = {}, {}
        cur.execute(
            "SELECT Purchase_Header_ID, [No.], [Description], [Quantity] FROM dbo.tbl_Purchase_Line "
            f"WITH (NOLOCK) WHERE [Type] = 'Item' AND Purchase_Header_ID IN ({marks}) ORDER BY Id", *chunk)
        for hid, no, desc, qty in cur.fetchall():
            try:
                qty = max(1, int(float(qty or 1)))
            except (TypeError, ValueError):
                qty = 1
            lines.setdefault(hid, []).append((str(no or "").strip(), str(desc or "").strip(), qty))
        cur.execute(
            "SELECT Purchase_Header_ID, [Item No.], COUNT(*) FROM dbo.tbl_Reservation_Entry WITH (NOLOCK) "
            f"WHERE Purchase_Header_ID IN ({marks}) GROUP BY Purchase_Header_ID, [Item No.]", *chunk)
        for hid, no, count in cur.fetchall():
            received.setdefault(hid, {})[str(no or "").strip()] = count
        for hid in chunk:
            got = {k.lower(): (k, n) for k, n in received.get(hid, {}).items() if k}
            if not got:
                out[hid] = [{"text": "Service First has not received any part for this "
                                     "Buyer's Order No. yet."}]
                continue
            found, billed = [], {}
            for no, desc, qty in lines.get(hid, []):
                if not no:
                    found.append({"text": f'"{desc}": Service First does not know this description. '
                                          "Set it in Part Description Mapping."})
                else:
                    entry = billed.setdefault(no.lower(), [no, 0, []])
                    entry[1] += qty
                    entry[2].append(desc)
            others = [f"{k} ({n})" for key, (k, n) in got.items() if key not in billed]
            for key, (no, qty, descs) in billed.items():
                have = got.get(key, ("", 0))[1]
                if qty > have:
                    names = ", ".join(f'"{d}"' for d in descs)
                    text = (f"{names}: the bill has {qty}, but Service First received "
                            f"{have or 'none'} of item {no}.")
                    if others:
                        text += (" Received on this PO but not matched to any line: "
                                 + ", ".join(others) + ".")
                    found.append({"text": text, "item": key})
            if found:
                out[hid] = found
    return out


def _invoice_list(where_sql, params):
    """One row per tracked invoice matching `where_sql` (a few display columns
    for the dashboard pop-ups)."""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if not _table_exists(cur, "tbl_Purchase_Tracker"):
            return []
        vendor = "h.[Buy-from Vendor Name]" if _hdr_col(cur, "Buy-from Vendor Name") else "CAST(NULL AS NVARCHAR(400))"
        gst = "h.[Vendor GST Reg. No.]" if _hdr_col(cur, "Vendor GST Reg. No.") else "CAST(NULL AS NVARCHAR(50))"
        ddate = "h.[Document Date]" if _hdr_col(cur, "Document Date") else "CAST(NULL AS NVARCHAR(50))"
        docno = "h.[No.]" if _hdr_col(cur, "No.") else "CAST(NULL AS NVARCHAR(50))"
        vcode = "h.[Buy-from Vendor No.]" if _hdr_col(cur, "Buy-from Vendor No.") else "CAST(NULL AS NVARCHAR(50))"
        # NOLOCK: pure display (Dashboard pop-ups, Lifecycle page listings) -
        # never gates a write decision itself (advance_status/lifecycle_advance
        # re-check fresh data at submit time), so a dirty/stale read here is
        # harmless and keeps this off the numbering/status write path.
        sql = (
            "SELECT h.Id, h.InvoiceNo, pt.BatchName, pt.FileName, pt.TemplateFormat, "
            "s.StatusName, pt.IsActive, pt.IsSynced, ISNULL(pt.IsExcluded, 0), "
            f"{vendor}, {gst}, {ddate}, pt.Id, pt.SourceJson, {docno}, pt.RejectRemark, "
            f"pt.PageStart, pt.PageEnd, {vcode} "
            "FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
            "JOIN dbo.tbl_Purchase_Header h WITH (NOLOCK) ON h.Id = pt.Purchase_Header_ID "
            "LEFT JOIN dbo.tbl_status s WITH (NOLOCK) ON s.StatusId = pt.StatusID "
            f"WHERE ISNULL(pt.IsDeleted, 0) = 0 AND ({where_sql}) ORDER BY h.Id"
        )
        cur.execute(sql, *params)
        out = []
        for r in cur.fetchall():
            # PageStart/PageEnd are the real, stored page range (see
            # ocr_engine.py's _merge_group) - a pre-migration row (both
            # NULL) falls back to the old filename-suffix guess, best-effort.
            page_start = r[16] if r[16] is not None else _page_from_source_json(r[13])
            page_end = r[17] if r[17] is not None else page_start
            out.append({
                "header_id": r[0], "invoice_no": r[1], "batch": r[2],
                "file_name": r[3], "format": r[4], "status": r[5],
                "is_active": bool(r[6]) if r[6] is not None else None,
                "is_synced": bool(r[7]) if r[7] is not None else None,
                "is_excluded": bool(r[8]),
                "vendor": r[9], "vendor_gst": r[10],
                "doc_date": str(r[11]) if r[11] else "",
                "tracker_id": r[12],
                "invoice_type": _invoice_type_from_source_json(r[13]),
                "page": page_start,
                "page_start": page_start,
                "page_end": page_end,
                "navision_doc_no": r[14] or "",
                "reject_remark": r[15] or "",
                # Whatever PIIPS already extracted (possibly blank, possibly
                # a doubtful best-guess - see vendor_code.py) - Vendor Code
                # Entry pre-fills its input with this instead of starting
                # blank, so confirming a value that's already correct is
                # just Save, not retyping it from scratch.
                "vendor_code": r[18] or "",
                "_json": r[13],
            })
        json_paths = {o["header_id"]: o.pop("_json") for o in out}
        # Why a Data Mismatch invoice is parked, for the Reason column.
        parked = [o for o in out if o["status"] == "DATA MISMATCH"
                  and (o["invoice_type"] or "").strip().upper() not in ("SERVICE", "EXPENSES")]
        if parked:
            problems = _part_line_problems(cur, [o["header_id"] for o in parked])
            for o in parked:
                sf_problem = _saved_sf_problem(json_paths.get(o["header_id"]))
                o["reason"] = " ".join(
                    [p["text"] for p in problems.get(o["header_id"], [])]
                    + ([sf_problem] if sf_problem else [])) \
                    or "A required value is missing - open Fields to see which."
        from backend.db import config_store
        from backend.reading import proof
        from backend.reading.vendor_code import MISSING_REASON
        unsupported = [o for o in out if o["status"] == "UNSUPPORTED" and not o["vendor_code"].strip()]
        kept = config_store.unsupported_reasons() if unsupported else {}
        for o in unsupported:
            # An unclear handwritten code says so; otherwise there was none.
            why = str(kept.get(o["file_name"]) or "")
            o["reason"] = why if why.startswith(proof.POOR_PDF) else MISSING_REASON
        return out
    finally:
        conn.close()


def _table_exists(cur, table):
    cur.execute("SELECT 1 FROM sys.tables WHERE name = ?", table)
    return cur.fetchone() is not None


def search_invoices_by_number(query, limit=200):
    """Invoices whose Invoice No. contains `query` (Invoice Search menu) -
    same display shape as _invoice_list (file name, vendor, batch, file
    status, ...), plus each row's own batch_status (see list_batches -
    CREATED/DOWNLOADED/IN PROGRESS/LOADED/POSTED/COMPLETED/EXCLUDED), so a
    user can see which batch an invoice is in and how that batch itself is
    progressing without a separate lookup. Blank query returns nothing (no
    "browse everything" mode - this is a targeted lookup by number).
    Sample: search_invoices_by_number('AVS/26-27/00668')"""
    q = (query or "").strip()
    if not q:
        return []
    rows = _invoice_list("h.InvoiceNo LIKE ?", [f"%{q}%"])[:limit]
    if not rows:
        return rows
    batch_status_by_name = {b["batch"]: b["batch_status"] for b in list_batches()}
    for r in rows:
        r["batch_status"] = batch_status_by_name.get(r["batch"], "")
    return rows


def completed_invoices(limit=None):
    """Every invoice whose tracker status is COMPLETED AND whose archive
    copy actually exists in <Folder Path>/ALL_INVOICES - the "Completed
    Invoices" menu's own list, same display shape as
    search_invoices_by_number (file name, vendor, batch, batch status,
    file status, ...). The DB gives the rich, reliable metadata (and the
    ORIGINAL file/page range for View); the ALL_INVOICES folder is what
    actually gates which rows show up here, matching that folder's own
    filename convention "<Invoice No.>_<Vendor Name><ext>" (see
    config_store.copy_pdf_to_all_invoices / app.py's lifecycle_advance,
    which builds that same name) rather than parsing invoice no./vendor
    back out of a filename, which would be ambiguous either way.

    Also includes "orphan" rows - a file physically present in
    ALL_INVOICES whose database row no longer exists at all (its batch was
    deleted outright, e.g. via a direct SQL delete script, which only ever
    touches the database, never this archive folder) but DID genuinely
    reach COMPLETED via PIIPS, confirmed against a real STATUS_CHANGED
    audit row (not just its mere presence in the folder - a file that
    landed there any other way, or was never actually completed through
    the app, is never shown). An orphan has none of the rich DB metadata
    (invoice_no/vendor/batch/status all blank) and a distinct NEGATIVE
    header_id (real headers are always positive) so it stays visible/
    viewable/downloadable instead of silently disappearing just because
    its database trail is gone, while the frontend can still tell it apart
    from a real row (no History/Details for it).
    Sample: completed_invoices()"""
    rows = _invoice_list("s.StatusName = 'COMPLETED'", [])
    # No early return here even when `rows` is empty: if every COMPLETED
    # header was deleted (not just some), orphans are now this function's
    # ONLY possible output - returning early would silently hide every
    # genuinely-completed-then-deleted invoice, defeating the whole reason
    # the orphan branch below exists in the first place.

    base = (config_store.load_config().get("folder_path") or "").strip()
    all_invoices_dir = os.path.join(base, config_store.ALL_INVOICES_DIR) if base else ""
    try:
        present = set(os.listdir(all_invoices_dir)) if all_invoices_dir and os.path.isdir(all_invoices_dir) else set()
    except OSError:
        present = set()

    def archived_name(r):
        inv_no = config_store._safe_folder(r.get("invoice_no") or "NoInvoiceNo")
        vendor = config_store._safe_folder(r.get("vendor") or "UnknownVendor")
        ext = os.path.splitext(r.get("file_name") or "")[1] or ".pdf"
        return f"{inv_no}_{vendor}{ext}"

    matched = {archived_name(r) for r in rows}
    rows = [r for r in rows if archived_name(r) in present]
    batch_status_by_name = {b["batch"]: b["batch_status"] for b in list_batches()}
    for r in rows:
        r["batch_status"] = batch_status_by_name.get(r["batch"], "")
        # Shown in the File Name column in place of the original upload
        # name - this IS the ALL_INVOICES archive copy's own name, which
        # is the whole point of this menu. "file_name" itself is left
        # untouched: View/Download still fetch the ORIGINAL file (by its
        # own name/page range) from its status folder, not this copy.
        r["archived_name"] = archived_name(r)

    # Orphans: an ALL_INVOICES file with no surviving database row at all
    # (e.g. its whole batch was deleted by a direct SQL script - see this
    # session's batch-delete scripts - which only ever touches the DB, never
    # this archive folder). The row's real invoice_no/vendor/batch are gone
    # with the deleted record, so there's nothing reliable to show for them
    # (parsing them back out of the archived filename would be the same
    # ambiguous guess this function's own docstring already rules out
    # elsewhere) - these rows exist purely so the file itself stays
    # reachable (View/Download) and visible, not silently invisible just
    # because its database trail was deleted. header_id is a distinct
    # negative placeholder (never a real header - those are always
    # positive) so the frontend's per-row selection/History-button gating
    # doesn't collide multiple orphans onto one id.
    #
    # A file merely sitting in ALL_INVOICES is NOT by itself proof it was
    # ever completed via PIIPS - only a genuine COMPLETED STATUS_CHANGED
    # audit row is that proof, and advance_status's own log_event call
    # already captures that header's FileName/InvoiceNo into the audit row
    # (via _audit_ctx) at the moment of completion, before any later
    # deletion - so it survives even once the header itself is gone.
    # Matched by invoice-no PREFIX (not full archived_name) since the audit
    # row never recorded the vendor half of that name; a file whose prefix
    # doesn't correspond to any genuine COMPLETED invoice no. is left out
    # entirely rather than shown on the strength of its mere presence.
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT InvoiceNo FROM dbo.tbl_Audit_Event "
            "WHERE Action = 'STATUS_CHANGED' AND ToStatus = 'COMPLETED' AND InvoiceNo IS NOT NULL"
        )
        completed_invoice_prefixes = [
            config_store._safe_folder(r[0]) + "_" for r in cur.fetchall() if r[0]
        ]
    finally:
        conn.close()
    candidates = present - matched
    orphan_names = sorted(
        name for name in candidates
        if any(name.startswith(p) for p in completed_invoice_prefixes)
    )
    for i, name in enumerate(orphan_names):
        rows.append({
            "header_id": -(i + 1),
            "invoice_no": "",
            "batch": "",
            "file_name": name,
            "archived_name": name,
            "format": "",
            "status": "",
            "batch_status": "",
            "is_active": False,
            "is_synced": False,
            "is_excluded": False,
            "vendor": "",
            "vendor_gst": "",
            "doc_date": "",
            "tracker_id": None,
            "invoice_type": "",
            "page": None,
            "page_start": None,
            "page_end": None,
            "navision_doc_no": "",
            "reject_remark": "",
            "vendor_code": "",
        })

    return rows[:limit] if limit else rows


_SCHEDULE_COLS = ("Id", "Name", "TemplateKeys", "Kind", "TimesOfDay", "IntervalMinutes", "WindowFrom",
                  "WindowTo", "Weekdays", "IsActive", "LastRunAt", "LastJobId", "LastResult",
                  "CreatedById", "CreatedDatetime", "ModifiedById", "ModifiedDatetime")


def list_schedules():
    """Every schedule not deleted (Scheduler menu), oldest first, JSON
    columns decoded. Sample: list_schedules() -> [{"id": 1, "name": "Daily 1 PM", "kind": "daily", ...}]"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT s." + ", s.".join(_SCHEDULE_COLS) + ", u.UserName FROM dbo.tbl_Schedule s "
                    "LEFT JOIN dbo.tbl_User u ON u.UserId = s.CreatedById "
                    "WHERE ISNULL(s.IsDeleted, 0) = 0 ORDER BY s.Id")
        out = []
        for r in cur.fetchall():
            d = dict(zip(_SCHEDULE_COLS, r))
            out.append({
                "id": d["Id"], "name": d["Name"], "kind": d["Kind"],
                "template_keys": json.loads(d["TemplateKeys"] or "[]"),
                "times": json.loads(d["TimesOfDay"] or "[]"),
                "interval_minutes": d["IntervalMinutes"],
                "window_from": d["WindowFrom"] or "", "window_to": d["WindowTo"] or "",
                "weekdays": json.loads(d["Weekdays"] or "[]"),
                "active": bool(d["IsActive"]),
                "last_run_at": d["LastRunAt"], "last_job_id": d["LastJobId"] or "",
                "last_result": d["LastResult"] or "",
                "created_by": d["CreatedById"], "created_by_name": r[-1] or "",
                "created_at": d["CreatedDatetime"], "modified_at": d["ModifiedDatetime"],
            })
        return out
    finally:
        conn.close()


def save_schedule(schedule, user_id):
    """Create (no "id") or update a schedule; returns its id. Editing resets
    the timetable from now (ModifiedDatetime), so an edit never triggers a
    catch-up run of times before it.
    Sample: save_schedule({"name": "Daily 1 PM", "kind": "daily", "times": ["13:00"],
                           "template_keys": [], "weekdays": []}, 11) -> 3"""
    ensure_menu_schema()
    vals = (schedule["name"], json.dumps(schedule.get("template_keys") or []), schedule["kind"],
            json.dumps(schedule.get("times") or []), schedule.get("interval_minutes"),
            schedule.get("window_from") or None, schedule.get("window_to") or None,
            json.dumps(schedule.get("weekdays") or []), 1 if schedule.get("active", True) else 0)
    conn = get_connection()
    try:
        cur = conn.cursor()
        if schedule.get("id"):
            cur.execute("UPDATE dbo.tbl_Schedule SET Name=?, TemplateKeys=?, Kind=?, TimesOfDay=?, "
                        "IntervalMinutes=?, WindowFrom=?, WindowTo=?, Weekdays=?, IsActive=?, "
                        "ModifiedById=?, ModifiedDatetime=GETDATE() WHERE Id=? AND ISNULL(IsDeleted,0)=0",
                        *vals, user_id, int(schedule["id"]))
            new_id = int(schedule["id"])
        else:
            cur.execute("INSERT INTO dbo.tbl_Schedule (Name, TemplateKeys, Kind, TimesOfDay, IntervalMinutes, "
                        "WindowFrom, WindowTo, Weekdays, IsActive, CreatedById) "
                        "OUTPUT inserted.Id VALUES (?,?,?,?,?,?,?,?,?,?)", *vals, user_id)
            new_id = int(cur.fetchone()[0])
        conn.commit()
        return new_id
    finally:
        conn.close()


def set_schedule_active(schedule_id, active, user_id):
    """Switch a schedule on/off. Switching on restarts its timetable from now.
    Sample: set_schedule_active(3, False, 11)"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE dbo.tbl_Schedule SET IsActive=?, ModifiedById=?, ModifiedDatetime=GETDATE() "
                    "WHERE Id=?", 1 if active else 0, user_id, int(schedule_id))
        conn.commit()
    finally:
        conn.close()


def delete_schedule(schedule_id, user_id):
    """Soft-delete a schedule. Sample: delete_schedule(3, 11)"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE dbo.tbl_Schedule SET IsDeleted=1, IsActive=0, ModifiedById=?, "
                    "ModifiedDatetime=GETDATE() WHERE Id=?", user_id, int(schedule_id))
        conn.commit()
    finally:
        conn.close()


def mark_schedule_run(schedule_id, job_id=None, result=None, ran_at=None):
    """Record a schedule's run: when (ran_at; None = leave), its job, a
    short result line. Sample: mark_schedule_run(3, "a1b2c3", "Started: 12 files", datetime.now())"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        if ran_at is not None:
            cur.execute("UPDATE dbo.tbl_Schedule SET LastRunAt=?, LastJobId=?, LastResult=? WHERE Id=?",
                        ran_at, job_id, (result or "")[:500], int(schedule_id))
        else:
            cur.execute("UPDATE dbo.tbl_Schedule SET LastResult=? WHERE Id=?",
                        (result or "")[:500], int(schedule_id))
        conn.commit()
    finally:
        conn.close()


def header_template_keys(header_ids):
    """{header_id: upload template} for these invoices (tracker TemplateKey).
    Sample: header_template_keys([12, 13]) -> {12: "PT\\EXPENSES\\Services_Chennai"}"""
    ids = [int(i) for i in header_ids or [] if i is not None]
    if not ids:
        return {}
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT Purchase_Header_ID, TemplateKey FROM dbo.tbl_Purchase_Tracker WITH (NOLOCK) "
                    "WHERE Purchase_Header_ID IN (SELECT CAST([value] AS INT) FROM OPENJSON(?))",
                    json.dumps(ids))
        return {r[0]: r[1] or "" for r in cur.fetchall()}
    finally:
        conn.close()


def file_template_keys():
    """{file name: upload template} from each file's latest upload record
    (for files with no invoice row, e.g. Unsupported).
    Sample: file_template_keys() -> {"a.pdf": "PT\\EXPENSES\\Services_Chennai"}"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT FileName, RelPath FROM dbo.tbl_InputFile_Log WITH (NOLOCK) "
                    "ORDER BY InitiatedDatetime, Id")
        return {r[0]: template_key_from_rel(r[1]) for r in cur.fetchall()}
    finally:
        conn.close()


def batches_of_templates(templates):
    """Names of the batches holding invoices of these upload templates.
    Sample: batches_of_templates(["PT\\EXPENSES\\Services_Chennai"]) -> {"PIIPS_Batch_..."}"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT BatchName FROM dbo.tbl_Purchase_Tracker WITH (NOLOCK) "
                    "WHERE TemplateKey IN (SELECT [value] FROM OPENJSON(?))", json.dumps(list(templates)))
        return {r[0] for r in cur.fetchall()}
    finally:
        conn.close()


def backfill_template_keys():
    """Fill TemplateKey on invoices saved before it existed, from their
    file's upload record (once; rows already set are left alone).
    Sample: backfill_template_keys() -> 41"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT pt.Id, pt.Purchase_Header_ID, pt.FileName FROM dbo.tbl_Purchase_Tracker pt "
                    "WHERE pt.TemplateKey IS NULL")
        todo = cur.fetchall()
        if not todo:
            return 0
        cur.execute("SELECT FileName, RelPath, Purchase_Header_ID FROM dbo.tbl_InputFile_Log "
                    "ORDER BY InitiatedDatetime, Id")
        by_header, by_file = {}, {}
        for name, rel, hid in cur.fetchall():
            key = template_key_from_rel(rel)
            if key:
                by_file[name] = key
                if hid:
                    by_header[hid] = key
        n = 0
        for tid, hid, name in todo:
            key = by_header.get(hid) or by_file.get(name)
            if key:
                cur.execute("UPDATE dbo.tbl_Purchase_Tracker SET TemplateKey = ? WHERE Id = ?", key, tid)
                n += 1
        conn.commit()
        return n
    finally:
        conn.close()


def invoices_by_status(status_id):
    """Invoices whose tracker status is `status_id` (pie-slice pop-up).
    Sample: invoices_by_status(5)"""
    return _invoice_list("pt.StatusID = ?", [int(status_id)])


def invoices_by_batch(batch_name):
    """Every invoice in a batch (Dashboard batches table's per-status
    drill-down pop-up). Deliberately NOT filtered by IsActive: every
    non-terminal status (BUYER ORDER NO DOESN'T EXIST, PENDING IN SF,
    DATA MISMATCH) is saved with IsActive=0 by evaluate_invoice() - it
    marks "not yet validated/ready", not "hide this row". Filtering on it
    here used to make the popup disagree with the status column's own
    count (e.g. count shows 3, popup opens to 0) for exactly the statuses
    someone clicking in is most likely trying to review.
    Sample: invoices_by_batch('PIIPS_Batch_20260722_101500')"""
    return _invoice_list("pt.BatchName = ?", [batch_name])


def invoices_by_statuses(status_names, active_only=False):
    """Invoices whose tracker status is one of `status_names` (Buyer Order Entry
    and the Load/Post/Complete lifecycle pages). Excluded invoices are skipped;
    `active_only` additionally restricts to IsActive = 1 (the lifecycle pages
    only act on active invoices).
    Sample: invoices_by_statuses(['READY TO LOAD', 'LOADED'], active_only=True)"""
    names = [n for n in (status_names or []) if n]
    if not names:
        return []
    placeholders = ", ".join("?" for _ in names)
    where = f"s.StatusName IN ({placeholders}) AND ISNULL(pt.IsExcluded, 0) = 0"
    if active_only:
        where += " AND pt.IsActive = 1"
    return _invoice_list(where, names)


def unsupported_file_of(header_id, status="UNSUPPORTED"):
    """File name of an invoice at `status` that is the only one read from that
    file, else ''. Sample: unsupported_file_of(42, "BUYER ORDER NO DOESN'T EXIST")"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.FileName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "WHERE pt.Purchase_Header_ID = ? AND s.StatusName = ? "
            "AND NOT EXISTS (SELECT 1 FROM dbo.tbl_Purchase_Tracker o "
            "                WHERE o.FileName = pt.FileName AND o.StatusID = pt.StatusID "
            "                  AND ISNULL(o.IsDeleted, 0) = 0 "
            "                  AND o.Purchase_Header_ID <> pt.Purchase_Header_ID)", header_id, status)
        row = cur.fetchone()
        return (row[0] or "") if row else ""
    finally:
        conn.close()


def invoices_vendor_code_missing():
    """SERVICE/EXPENSES invoices parked at UNSUPPORTED (DATA MISMATCH on older
    records) over a missing NAV vendor code (Vendor Code Entry menu). There's
    no dedicated status for this (see processor.py's shared SERVICE/EXPENSES
    verdict branch) so this is found directly by
    the blank vendor code column instead of a status name; the same column
    apply_manual_vendor_code/set_nav_vendor_code writes once it's keyed in.
    Sample: invoices_vendor_code_missing()"""
    where = (
        "s.StatusName IN ('UNSUPPORTED', 'DATA MISMATCH') AND ISNULL(pt.IsExcluded, 0) = 0 "
        "AND pt.InvoiceTypeID IN (SELECT InvoiceTypeId FROM dbo.tbl_InvoiceType "
        "                         WHERE InvoiceTypeName IN ('SERVICE', 'EXPENSES')) "
        "AND (h.[Pay-to Vendor No.] IS NULL OR h.[Pay-to Vendor No.] = '')"
    )
    return _invoice_list(where, [])


# The menu keys each role can see BEFORE a Super Admin has ever saved the
# "Screen Access" menu - i.e. what every existing deployment already
# behaves like today. Used only to seed tbl_RoleMenu the first time it's
# empty (see get_role_menus), so nothing changes for anyone until a Super
# Admin actually visits that menu and saves something. Keep in sync with
# frontend/src/App.jsx's MENU list if a menu key is ever renamed - this is
# a one-time seed, not read on every request, so a stale key here only
# matters for a brand new deployment's first run.
_ROLE_MENU_DEFAULTS = {
    "admin": ["dashboard", "input", "manual", "invoicesearch", "buyerorder", "partdescupdate",
              "load", "post", "complete",
              "configuration", "apiconfig", "template", "createfield", "users"],
    # NAV Vendor Code Entry and Completed Invoices are deliberately not
    # listed for any role here EXCEPT viewer (see its own entry below) -
    # access removed menu-wide otherwise (still reachable by Super Admin/
    # Developer, which always sees every menu regardless of this table).
    "user": ["dashboard", "input", "manual", "invoicesearch", "buyerorder", "partdescupdate", "load"],
    "accounts": ["dashboard", "input", "manual", "invoicesearch", "post", "complete"],
    # The whole "Super Admin" sidebar group (vendorcode/completedinvoices/
    # reports) is granted to viewer too - each is just a list/report to look
    # at, nothing viewer's own read-only restriction (_require_not_viewer)
    # doesn't already cover, and their endpoints were updated alongside this
    # to allow Viewer too (see app.py's _require_developer_or_viewer).
    "viewer": ["dashboard", "input", "invoicesearch", "buyerorder", "partdescupdate", "load", "post", "complete",
               "vendorcode", "completedinvoices", "reports"],
}


def get_role_menus():
    """{role_name: [menu_key, ...]} for every configurable role (never
    'super admin'/'developer' - see tbl_RoleMenu's own comment). Seeds the
    table from _ROLE_MENU_DEFAULTS the first time it's empty.
    Sample: get_role_menus()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM dbo.tbl_RoleMenu")
        if cur.fetchone()[0] == 0:
            for role, keys in _ROLE_MENU_DEFAULTS.items():
                for key in keys:
                    cur.execute(
                        "INSERT INTO dbo.tbl_RoleMenu (RoleName, MenuKey) VALUES (?, ?)",
                        role, key)
            conn.commit()
        cur.execute("SELECT RoleName, MenuKey FROM dbo.tbl_RoleMenu ORDER BY RoleName, Id")
        out = {}
        for role, key in cur.fetchall():
            out.setdefault(role, []).append(key)
        return out
    finally:
        conn.close()


def save_role_menus(mapping, user_id=None):
    """Replace the whole role -> menu-keys mapping (Screen Access menu's
    Save button). `mapping` is {role_name: [menu_key, ...]}; a 'super
    admin'/'developer' entry, if present, is silently dropped - that role
    always sees every menu and is never stored. Returns the mapping as
    actually saved (via get_role_menus).
    Sample: save_role_menus({'admin': ['dashboard', 'input']}, user_id=7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM dbo.tbl_RoleMenu")
        for role, keys in (mapping or {}).items():
            role = (role or "").strip().lower()
            if not role or role in ("super admin", "developer"):
                continue
            for key in keys or []:
                key = (key or "").strip()
                if key:
                    cur.execute(
                        "INSERT INTO dbo.tbl_RoleMenu (RoleName, MenuKey) VALUES (?, ?)",
                        role, key)
        conn.commit()
    finally:
        conn.close()
    return get_role_menus()


def buyer_order_nos_for_status(status_name):
    """Distinct, non-blank Buyer's Order Nos for invoices currently at
    `status_name` - feeds the Service First GetPurchaseLineSpecification-
    MismatchRecord lookup for the Part Description Update menu.
    Sample: buyer_order_nos_for_status('DATA MISMATCH')"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT pt.BuyerOrderNo "
            "FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
            "JOIN dbo.tbl_Status s WITH (NOLOCK) ON s.StatusId = pt.StatusID "
            "WHERE s.StatusName = ? AND ISNULL(pt.IsExcluded, 0) = 0 "
            "AND pt.BuyerOrderNo IS NOT NULL AND pt.BuyerOrderNo <> ''",
            status_name,
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def invoice_details_by_buyer_order(order_nos, status_name=None):
    """{BuyerOrderNo: {"descriptions": [...], "invoices": [{"InvoiceNo",
    "FileName", "StartedDatetime"}, ...]}} for the given POs - PIIPS's own
    invoice(s) for each PO (Purchase Details column; StartedDatetime = when
    the file was processed/Started) and their saved Purchase Line
    Description text (Part Description Update screen's autocomplete),
    matching a Service First row's PurchaseOrderNo against what's actually
    in PIIPS for that same PO. "descriptions" excludes "Charge (Item)"
    lines (Freight Outward/Courier) - those aren't real parts, so they're
    never valid matches for a Service First part row and shouldn't be
    offered as a selectable description.
    A PO can carry multiple tracker rows across earlier re-uploads/re-runs
    (superseded ones parked DUPLICATE) - pass `status_name` (the same status
    the caller scoped `order_nos` to) to only surface the invoice(s) that
    are still actually at that status, instead of every stale sibling ever
    filed under this PO.
    Sample: invoice_details_by_buyer_order(['SPRPUR/2026/04/27-83650'], 'DATA MISMATCH')"""
    order_nos = [str(n).strip() for n in (order_nos or []) if n and str(n).strip()]
    if not order_nos:
        return {}
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        placeholders = ", ".join("?" for _ in order_nos)
        where = f"pt.BuyerOrderNo IN ({placeholders})"
        params = list(order_nos)
        if status_name:
            where += " AND s.StatusName = ?"
            params.append(status_name)
        cur.execute(
            "SELECT DISTINCT pt.BuyerOrderNo, h.InvoiceNo, pt.FileName, pt.StartedDatetime, "
            "  pl.[Description], pl.[Type] "
            "FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
            "JOIN dbo.tbl_Purchase_Header h WITH (NOLOCK) ON h.Id = pt.Purchase_Header_ID "
            "JOIN dbo.tbl_Status s WITH (NOLOCK) ON s.StatusId = pt.StatusID "
            "LEFT JOIN dbo.tbl_Purchase_Line pl WITH (NOLOCK) "
            "  ON pl.Purchase_Header_ID = pt.Purchase_Header_ID "
            f"WHERE {where}",
            params,
        )
        by_po = {}
        for po, invoice_no, file_name, started_at, desc, line_type in cur.fetchall():
            entry = by_po.setdefault(po, {"descriptions": [], "invoices": []})
            if desc and (line_type or "").strip() != "Charge (Item)":
                if desc not in entry["descriptions"]:
                    entry["descriptions"].append(desc)
            pair = {"InvoiceNo": invoice_no or "", "FileName": file_name or "",
                     "StartedDatetime": started_at.isoformat() if started_at is not None else ""}
            if pair not in entry["invoices"]:
                entry["invoices"].append(pair)
        return by_po
    finally:
        conn.close()


def purchase_header_id_for_invoice(buyer_order_no, file_name, status_name):
    """Purchase_Header_ID of the ACTIVE tracker row matching this exact
    (BuyerOrderNo, FileName) pair at the given status - None if there's no
    match or more than one (an ambiguous match is skipped rather than
    guessed at). Used by the one-time Part Description cleanup migration
    (app.py) to find exactly which invoice a Part Description Mapping
    screen row's PdfInvoices entry refers to, without touching any other
    invoice that happens to share a filename.
    Sample: purchase_header_id_for_invoice('SPRPUR/2026/04/27-83650', 'inv1.pdf', 'DATA MISMATCH')"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        # NOT filtered by IsActive: every non-terminal status (including
        # DATA MISMATCH, the only status this is ever called with) is
        # saved with IsActive=0 by evaluate_invoice() - see
        # invoices_by_batch's own note on this. The (BuyerOrderNo,
        # FileName, StatusName) triple plus the len(rows)==1 check below
        # is what keeps this scoped to exactly one invoice.
        cur.execute(
            "SELECT pt.Purchase_Header_ID "
            "FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
            "JOIN dbo.tbl_Status s WITH (NOLOCK) ON s.StatusId = pt.StatusID "
            "WHERE pt.BuyerOrderNo = ? AND pt.FileName = ? AND s.StatusName = ?",
            buyer_order_no, file_name, status_name,
        )
        rows = cur.fetchall()
        return rows[0][0] if len(rows) == 1 else None
    finally:
        conn.close()


def data_mismatch_headers(status_names=("DATA MISMATCH",)):
    """[{"header_id", "file_name", "source_json", "invoice_type",
    "buyer_order_no", "status"}] for every non-excluded invoice currently at
    one of `status_names` - feeds the one-time continuation-line Description
    re-extraction migration (app.py's
    _run_line_description_continuation_fix_migration), which also passes
    PENDING IN SF so an invoice waiting on Service First for an unrelated
    reason still gets its Description corrected if it happens to carry the
    same bug - the migration only ever touches Description (PDF-sourced) and
    Reservation Entry / status (Service First-sourced); BatchName, [No.] and
    [Entry No.] are never part of what it writes.
    Sample: data_mismatch_headers(('DATA MISMATCH', 'PENDING IN SF'))"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        placeholders = ", ".join("?" for _ in status_names)
        cur.execute(
            "SELECT pt.Purchase_Header_ID, pt.FileName, pt.SourceJson, "
            "  it.InvoiceTypeName, pt.BuyerOrderNo, s.StatusName "
            "FROM dbo.tbl_Purchase_Tracker pt WITH (NOLOCK) "
            "JOIN dbo.tbl_Status s WITH (NOLOCK) ON s.StatusId = pt.StatusID "
            "LEFT JOIN dbo.tbl_InvoiceType it WITH (NOLOCK) ON it.InvoiceTypeID = pt.InvoiceTypeID "
            f"WHERE s.StatusName IN ({placeholders}) AND ISNULL(pt.IsExcluded, 0) = 0",
            *status_names,
        )
        return [
            {"header_id": hid, "file_name": fname, "source_json": jpath,
             "invoice_type": (itype or "").strip().upper(), "buyer_order_no": po,
             "status": sname}
            for hid, fname, jpath, itype, po, sname in cur.fetchall()
        ]
    finally:
        conn.close()


def revalidate_data_mismatch_header(header_id, user_id=None):
    """Re-run Service First for one PART invoice still at DATA MISMATCH,
    using its extracted JSON exactly as last saved (no re-OCR - the fix,
    if any, already happened on Service First's own side, e.g. a
    corrected part description on Part Description Mapping), and persist
    whatever verdict that now produces. A no-op (returns None) if the
    header isn't found, its JSON is missing, or it's not a PART invoice
    (SERVICE never calls Service First, so there's nothing here to re-run).
    Sample: revalidate_data_mismatch_header(7353, 7)"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.SourceJson, pt.FileName, it.InvoiceTypeName "
            "FROM dbo.tbl_Purchase_Tracker pt "
            "LEFT JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeID = pt.InvoiceTypeID "
            "WHERE pt.Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    json_path, file_name, invoice_type = row
    if (invoice_type or "").strip().upper() != "PART":
        return None
    if not json_path or not os.path.isfile(json_path):
        return None

    from backend.services import service_api
    from backend.db import template_store
    with open(json_path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    verdict = service_api.enrich_invoice(data)
    with open(json_path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=4, ensure_ascii=False)

    # data was just reloaded straight from its saved JSON, which never
    # carries "_static" (see processor.py - it's attached after that file
    # is written, deliberately kept out of it). Without re-attaching it
    # here, revalidate_header_after_description_fix's rebuild below would
    # silently blank every Template-sourced column it touches - Reservation
    # Entry (always), and now Purchase Header/Line too (_sync_resolved_
    # fields syncs Template-sourced columns there as well, not just
    # Service-First-sourced ones) - this is the exact bug the other caller
    # of that same function (reextract_and_fix_description, a few lines up)
    # already avoids.
    output_folder = (config_store.folders(create=False) or {}).get("output", "")
    static, _ = template_store.static_for_path(output_folder, json_path)
    data["_static"] = static

    revalidate_header_after_description_fix(header_id, data, verdict, user_id, invoice_type)
    log_event("STATUS_CHANGED", header_id=header_id, user_id=user_id, to_status=verdict["status"],
              detail="Re-checked against Service First after a Part Description Mapping update")
    return {"file_name": file_name, "new_status": verdict["status"],
            "is_active": verdict.get("is_active", False), "reason": verdict.get("reason", "")}


def _buyer_order_is_manual(header_id):
    """True if this header's CURRENT Buyer's Order No. was keyed in by a
    human on Buyer Order Entry (BuyerOrderSource = 'MANUAL' - see
    _stamp_tracker), never a PDF/OCR value - reextract_and_fix_description
    must never silently revert that with a fresh re-OCR's own reading.
    Sample: _buyer_order_is_manual(7353)"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT BuyerOrderSource FROM dbo.tbl_Purchase_Tracker WHERE Purchase_Header_ID = ?",
            header_id)
        row = cur.fetchone()
        return bool(row and (row[0] or "").strip().upper() == "MANUAL")
    finally:
        conn.close()


def reextract_and_fix_description(candidate, ocr=None, output_folder=None):
    """Re-OCR one DATA MISMATCH/PENDING IN SF candidate (a dict shaped like
    one of data_mismatch_headers()'s own rows) with today's extraction, and
    correct whichever of these actually changed, then re-validate the
    invoice (Service First for PART, the mandatory-field gate for SERVICE),
    rebuilding only its Reservation Entry rows and status/IsActive
    (revalidate_header_after_description_fix) - never BatchName, [No.], or
    [Entry No.]:
      - Purchase Line Description(s) (fix_purchase_line_descriptions) -
        only when the item count is unchanged (a different count means
        today's fix also changed WHICH rows exist, not just their text -
        too different to positionally match, skipped rather than guessed
        at) and at least one Description actually differs from what's
        stored.
      - The Buyer's Order No. / doubtful flag - just as easily wrong in an
        old extraction as a Description (e.g. a misspelt "SPRUR/..." read
        as a confident PO instead of doubtful, so the invoice went to
        PENDING IN SF instead of BUYER ORDER NO DOESN'T EXIST) - refreshed
        the same way, UNLESS a human has since confirmed/corrected it on
        Buyer Order Entry (_buyer_order_is_manual), which must never be
        silently reverted by a later re-OCR.

    Shared by the one-time startup migration (app.py's
    _run_line_description_continuation_fix_migration_impl) and the
    on-demand "Recheck All" sweep (revalidate_all_data_mismatch) - the
    one-time migration only ever examines each invoice ONCE, ever (its own
    config.json flag), so an invoice processed by a stale, not-yet-
    restarted worker AFTER that flag was already set (or before some LATER
    extraction fix existed) never gets a second look from it; "Recheck
    All" gives a user a way to ask for that second look themselves, any
    time, without waiting on a fresh one-time flag that will never fire
    again on an environment that already completed it.

    Returns None if nothing changed (still current, or a PDF/JSON is
    missing, or the item count changed with nothing else to fix either),
    else {"header_id", "file_name", "lines_changed", "new_status"}.
    Sample: reextract_and_fix_description(data_mismatch_headers()[0])"""
    from backend.db import config_store
    from backend.services import excel_export
    from backend.services import service_api
    from backend.db import template_store
    from backend.reading.ocr_engine import OCREngine
    from backend.reading.invoice_schema import build_invoice_json

    header_id, fname, json_path = candidate["header_id"], candidate["file_name"], candidate["source_json"]
    invoice_type = candidate["invoice_type"]
    if not json_path or not os.path.isfile(json_path):
        return None
    path = config_store.find_pdf(fname)
    if not path:
        return None

    input_folder = (config_store.folders(create=False) or {}).get("input", "")
    entry, _key = template_store.static_for_path(input_folder, path)
    allow_scanned = bool(entry.get("AllowScannedPdfs"))
    ocr = ocr or OCREngine()
    ocr_result = ocr.read_pdf(path, allow_scanned=allow_scanned)
    invoice_groups = ocr_result.get("Invoices") or [ocr_result]
    fresh = build_invoice_json(invoice_groups[0], path)
    new_items = fresh.get("items") or []

    with open(json_path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    old_items = data.get("items") or []

    # A different item count means today's fix also changed WHICH rows
    # exist, not just their text - too different to positionally match
    # Descriptions, skipped rather than guessed at (the PO check below is
    # independent and still runs either way).
    items_changed = len(old_items) == len(new_items) and not all(
        (o.get("Description") or "").strip() == (n.get("Description") or "").strip()
        for o, n in zip(old_items, new_items)
    )

    old_po = (data.get("buyer_order_no") or "").strip()
    new_po = (fresh.get("buyer_order_no") or "").strip()
    new_doubtful = bool(fresh.get("buyer_order_doubtful"))
    po_changed = (
        not _buyer_order_is_manual(header_id)
        and (new_po != old_po or new_doubtful != bool(data.get("buyer_order_doubtful")))
    )

    if not items_changed and not po_changed:
        return None  # nothing this re-extraction is meant to touch changed

    if items_changed:
        data["items"] = new_items
    if po_changed:
        data["buyer_order_no"] = new_po
        data["buyer_order_doubtful"] = new_doubtful

    if output_folder is None:
        output_folder = (config_store.folders(create=False) or {}).get("output", "")
    static, _ = template_store.static_for_path(output_folder, json_path)
    data["_static"] = static
    with open(json_path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=4, ensure_ascii=False)

    if invoice_type in ("SERVICE", "EXPENSES"):
        field_mapping = excel_export.load_mapping()
        grouped = excel_export.build_rows_grouped([data])
        group = grouped["groups"][0] if grouped["groups"] else {"header": {}, "lines": [], "reservations": []}
        header_for_check = dict(group.get("header", {}))
        header_for_check["InvoiceNo"] = data.get("invoice_no", "")
        missing = excel_export.missing_required_fields(
            header_for_check, group.get("lines", []), group.get("reservations", []),
            field_mapping, invoice_type=invoice_type,
        )
        missing_names = sorted({m["field"] for m in missing})
        verdict = (
            {"status": "DATA MISMATCH", "is_active": False, "is_synced": False,
             "reason": "Missing required field(s): " + ", ".join(missing_names)}
            if missing_names else
            {"status": "READY TO LOAD", "is_active": True, "is_synced": False}
        )
    else:
        verdict = service_api.enrich_invoice(data)

    lines_changed = fix_purchase_line_descriptions(header_id, new_items) if items_changed else 0
    revalidate_header_after_description_fix(header_id, data, verdict, invoice_type=invoice_type)
    detail_parts = []
    if items_changed:
        detail_parts.append("Purchase Line Description corrected (continuation-line extraction fix)")
    if po_changed:
        detail_parts.append(f"Buyer's Order No. corrected ('{old_po or '(blank)'}' -> '{new_po or '(blank)'}')")
    log_event(
        "STATUS_CHANGED", header_id=header_id, to_status=verdict["status"],
        detail=" and ".join(detail_parts) + ", re-validated")
    return {"header_id": header_id, "file_name": fname, "lines_changed": lines_changed, "new_status": verdict["status"]}


def revalidate_all_data_mismatch(user_id=None):
    """Re-check EVERY invoice currently at DATA MISMATCH or PENDING IN SF,
    both ways at once - a repeatable, on-demand version of what the Part
    Description Mapping screen's Update button now does automatically for
    a single invoice right when its description is confirmed (see
    part_description_update_save):
      1. Re-OCR it (reextract_and_fix_description) - catches an invoice
         whose Description was never actually fixed, e.g. because a stale
         worker processed it after the one-time migration's flag was
         already set, or before some later extraction fix existed.
      2. If that made no change, re-run Service First anyway
         (revalidate_data_mismatch_header) - catches a description
         confirmed directly on Service First's own side (not through this
         screen's Update button - e.g. by someone else, or before that
         auto-recheck existed), which step 1 has nothing to fix but Service
         First itself may now resolve.
    Safe to run any time; each invoice re-validates independently, one
    failure is logged and skipped, never aborts the rest.
    Returns {"checked": n, "moved": [{"header_id", "file_name",
    "from_status", "new_status"}, ...]} - "moved" only lists ones whose
    status actually changed.
    Sample: revalidate_all_data_mismatch(7)"""
    import traceback
    from backend.reading.ocr_engine import OCREngine
    from backend.db import config_store

    candidates = data_mismatch_headers(("DATA MISMATCH", "PENDING IN SF"))
    moved = []
    ocr = OCREngine() if candidates else None
    output_folder = (config_store.folders(create=False) or {}).get("output", "")
    for c in candidates:
        before = c["status"]
        try:
            reextracted = reextract_and_fix_description(c, ocr=ocr, output_folder=output_folder)
        except Exception:  # noqa: BLE001 - one bad invoice must not stop the rest
            traceback.print_exc()
            reextracted = None
        try:
            if reextracted:
                if reextracted["new_status"] != before:
                    moved.append({"header_id": c["header_id"], "file_name": reextracted["file_name"],
                                  "from_status": before, "new_status": reextracted["new_status"]})
            else:
                res = revalidate_data_mismatch_header(c["header_id"], user_id)
                if res and res["new_status"] != before:
                    moved.append({"header_id": c["header_id"], "file_name": res["file_name"],
                                  "from_status": before, "new_status": res["new_status"]})
        except Exception:  # noqa: BLE001 - one bad invoice must not stop the rest
            traceback.print_exc()
            continue
    return {"checked": len(candidates), "moved": moved}


def revalidate_header_after_description_fix(header_id, data, verdict, user_id=None, invoice_type=None):
    """Persist a freshly-recomputed verdict for one header after its
    Purchase Line Description(s) were corrected by re-extraction (see the
    one-time migration in app.py), or after a sibling on the same PO let
    Service First resolve THIS line too (a vendor prints the same physical
    part as separate serialized units - SF only tracks it as one part, so
    confirming one unit's description can now resolve another's Nav Item No
    too - see service_api._apply_hsn_map's sibling fallback): re-syncs every
    Service-First-/Template-sourced Purchase Header and Purchase Line
    column (_sync_resolved_fields - "Description" itself is deliberately
    never touched, see _LINE_SYNC_EXCLUDED_COLUMNS), rebuilds Reservation
    Entry rows from `data` (empty for a SERVICE invoice, which never has
    any), and updates the tracker's StatusID / IsActive via
    usp_ReplaceReservation, exactly like a Buyer Order No correction does.
    Sample: revalidate_header_after_description_fix(7378, data, {"status": "READY TO LOAD", "is_active": True}, 7, "PART")"""
    from backend.services import excel_export
    _sync_resolved_fields(header_id, data, invoice_type=invoice_type)

    grouped = excel_export.build_rows_grouped([data])
    group = grouped["groups"][0] if grouped["groups"] else {"reservations": []}
    re_cols = grouped["columns"]["Reservation Entry"]
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_ReplaceReservation ?, ?, ?, ?, ?, ?",
            header_id, json.dumps(re_cols), json.dumps(group["reservations"]),
            verdict["status"], 1 if verdict.get("is_active") else 0, user_id,
        )
        conn.commit()
    finally:
        conn.close()


def fix_purchase_line_descriptions(header_id, new_items):
    """One-time Part Description cleanup migration helper (see app.py's
    _run_part_description_migration): overwrite ONLY the [Description]
    column of this header's EXISTING Purchase_Line rows, matched
    positionally to `new_items` (freshly re-extracted with the fixed OCR
    logic) - Line No. is minted sequentially in the same order extraction
    produced its items at save time (see save_grouped), so the Nth
    existing line by Line No. is always the Nth item ocr_engine just
    re-extracted. If today's fix also changed the ITEM COUNT (e.g. a
    phantom footer line the old code misread as a second item no longer
    appears), zip() simply stops at the shorter list - the extra old
    line's Description is left exactly as-is rather than guessed at or
    deleted. Every other column (Quantity/Amount/HSN/...) is untouched
    even if it also differs: this is a Description-only correction, not a
    re-save. Returns how many rows were actually changed (a value that's
    already correct, or a blank freshly-extracted one, doesn't count and
    isn't written). Best-effort per row.
    Sample: fix_purchase_line_descriptions(4821, [{"Description": "HP ProBook..."}])"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT Id, [Description] FROM dbo.tbl_Purchase_Line "
            "WHERE Purchase_Header_ID = ? ORDER BY [Line No.]",
            header_id,
        )
        existing = cur.fetchall()
        changed = 0
        for (line_id, old_desc), item in zip(existing, new_items or []):
            new_desc = (item.get("Description") or "").strip()
            if not new_desc or new_desc == (old_desc or ""):
                continue
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Line SET [Description] = ? WHERE Id = ?",
                new_desc, line_id,
            )
            changed += 1
        conn.commit()
        return changed
    finally:
        conn.close()


def _existing_cols(cur, table, wanted):
    """Subset of `wanted` that actually exist as columns on `table` (case-
    insensitive), preserving `wanted`'s order."""
    cur.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?)", f"dbo.{table}")
    have = {r[0].lower() for r in cur.fetchall()}
    return [c for c in wanted if c.lower() in have]


def get_invoice_details(header_id):
    """Every Purchase Header / Purchase Line / Reservation Entry column
    that's actually configured (excel_export.sheet_columns - mandatory
    AND optional alike, not just the mandatory-only subset
    get_invoice_field_check shows) and its current stored value, for
    Invoice Search's own "Details" view. PART only - SERVICE/EXPENSES
    never call Service First at all, so most of these columns (especially
    Reservation Entry, which only exists at all because of an SF
    reservation) would just be empty/absent for them; raises ValueError if
    this header is SERVICE or EXPENSES. Deliberately carries no who/when - that's
    what History (get_audit) already shows.
    Sample: get_invoice_details(29)"""
    from backend.services import excel_export

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.execute(
            "SELECT it.InvoiceTypeName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
            "WHERE pt.Purchase_Header_ID = ?", header_id,
        )
        type_row = cur.fetchone()
        invoice_type = ((type_row[0] if type_row else "") or "").strip().upper()
        if invoice_type in ("SERVICE", "EXPENSES"):
            raise ValueError("Details are only available for PART invoices.")

        columns = excel_export.sheet_columns()

        header_cols = _existing_cols(cur, "tbl_Purchase_Header", columns.get("Purchase Header", []))
        header = {}
        if header_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in header_cols)} "
                "FROM dbo.tbl_Purchase_Header WITH (NOLOCK) WHERE Id = ?",
                header_id)
            row = cur.fetchone()
            if row:
                header = {c: ("" if v is None else str(v)) for c, v in zip(header_cols, row)}

        line_cols = _existing_cols(cur, "tbl_Purchase_Line", columns.get("Purchase Line", []))
        lines = []
        if line_cols:
            order_by = "TRY_CAST([Line No.] AS FLOAT)" if "Line No." in line_cols else _q(line_cols[0])
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in line_cols)} "
                "FROM dbo.tbl_Purchase_Line WITH (NOLOCK) WHERE Purchase_Header_ID = ? "
                f"ORDER BY {order_by}",
                header_id)
            for row in cur.fetchall():
                lines.append({c: ("" if v is None else str(v)) for c, v in zip(line_cols, row)})

        res_cols = _existing_cols(cur, "tbl_Reservation_Entry", columns.get("Reservation Entry", []))
        reservations = []
        if res_cols:
            order_by = "TRY_CAST([Source Ref. No.] AS FLOAT)" if "Source Ref. No." in res_cols else _q(res_cols[0])
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in res_cols)} "
                "FROM dbo.tbl_Reservation_Entry WITH (NOLOCK) WHERE Purchase_Header_ID = ? "
                f"ORDER BY {order_by}",
                header_id)
            for row in cur.fetchall():
                reservations.append({c: ("" if v is None else str(v)) for c, v in zip(res_cols, row)})

        return {
            "header_columns": header_cols, "header": header,
            "line_columns": line_cols, "lines": lines,
            "reservation_columns": res_cols, "reservations": reservations,
        }
    finally:
        conn.close()


def get_invoice_field_check(header_id):
    """Field-by-field mandatory-data breakdown for one invoice: every
    required Purchase Header / Purchase Line / Reservation Entry column,
    its current stored value, and whether it's missing — for the Dashboard's
    'DATA MISMATCH' drill-down (exactly which field(s) are missing and
    what's currently in them).
    Sample: get_invoice_field_check(29)"""
    from backend.services import excel_export

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()

        field_mapping = excel_export.load_mapping()

        # SERVICE/EXPENSES invoices never call Service First at all (see
        # processor.py's own invoice_type in ("SERVICE", "EXPENSES") branch -
        # it skips the SF calls entirely and goes straight to READY TO
        # LOAD), so none of "No." (Nav Item No.), "SF Part Description" or
        # the SF-confirmed side of "HSN/SAC Code" ever has anything to
        # populate them for either - showing them as "Missing" here would
        # flag a check that was never actually run as if it failed. Only
        # PART invoices go through that lookup, so only PART gets these
        # SF-sourced fields at all.
        cur.execute(
            "SELECT it.InvoiceTypeName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
            "WHERE pt.Purchase_Header_ID = ?", header_id,
        )
        type_row = cur.fetchone()
        invoice_type_actual = ((type_row[0] if type_row else "") or "").strip().upper()
        is_service = invoice_type_actual in ("SERVICE", "EXPENSES")

        def field_rows(sheet, names, values):
            rows = []
            for n in names:
                v = values.get(n)
                v = "" if v is None else str(v)
                source = excel_export.field_source(
                    sheet, n, field_mapping, invoice_type_actual if is_service else None)
                # field_source() calls any unmapped column "Template" since
                # that's where a value for it *would* come from - but if no
                # static value was actually ever set (this invoice's actual
                # stored value is blank), nothing really populated it, so
                # show that honestly as "None" rather than implying a
                # template value exists when it doesn't.
                if source == "Template" and not v.strip():
                    source = "None"
                # A "None" field has nothing configured to populate it at
                # all - not shown here at all (nothing to review or act
                # on), and never counts toward DATA MISMATCH either (see
                # excel_export.missing_required_fields).
                if source == "None":
                    continue
                missing = not v.strip()
                # Purchase Line's own "Description" column is the invoice's
                # (PDF's) item description - displayed as "Invoice Part
                # Description" in the Fields popup to sit clearly alongside
                # "SF Part Description" (Service First's own item-master
                # description for the same line, see with_nav_part_description
                # below). Internal lookups below still key off the real
                # "Description" column name (`n`), only the popup label changes.
                display_field = "Invoice Part Description" if (sheet == "Purchase Line" and n == "Description") else n
                row_out = {
                    "field": display_field, "value": v, "missing": missing,
                    "source": source,
                    # SERVICE invoices never call Service First at all (see
                    # is_service above) - ANY field whose only source is SF
                    # can never be anything but permanently blank there, so
                    # a MISSING one shows "Optional" instead of "Missing"
                    # for every one of them, not just Buyer Order No. Only
                    # when actually missing - a field that DOES have a
                    # value (e.g. seeded from the PDF as a fallback even
                    # though its primary source is SF) still shows "OK",
                    # not downgraded to "Optional" just because of where it
                    # would normally have come from.
                    "optional": is_service and missing and source == "Service First",
                }
                # Purchase Line "No." (Nav Item No.) only ever comes from
                # Service First's GetHSNDetails, keyed on an exact
                # (PO, item description) match (see service_api._apply_hsn_map)
                # - so a missing "No." from that source always means SF
                # didn't recognize this line's description, not some other
                # data problem. Surfacing the reason directly saves a trip
                # into the API logs to find out why.
                if (sheet == "Purchase Line" and n == "No." and missing
                        and source == "Service First" and not is_service):
                    row_out["reason"] = "Invoice Part Description and SF Part Description are different"
                rows.append(row_out)
            return rows

        # REQUIRED_HEADER_FIELDS already ends with "InvoiceNo" - appending
        # it again here used to show it twice in the Fields popup.
        header_wanted = excel_export.REQUIRED_HEADER_FIELDS
        optional_address2 = excel_export.OPTIONAL_HEADER_FIELDS
        header_cols = _existing_cols(
            cur, "tbl_Purchase_Header",
            header_wanted + list(optional_address2.values()))
        header_values = {}
        if header_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in header_cols)} "
                "FROM dbo.tbl_Purchase_Header WITH (NOLOCK) WHERE Id = ?",
                header_id,
            )
            row = cur.fetchone()
            if row:
                header_values = dict(zip(header_cols, row))

        # Buyer Order No lives on the tracker, not tbl_Purchase_Header
        # itself (it drives matching/reprocessing, not an exported column) -
        # shown here purely for visibility, not part of REQUIRED_HEADER_FIELDS
        # (its own absence is handled by the separate "BUYER ORDER NO
        # DOESN'T EXIST" status/workflow, not this mandatory-field check).
        cur.execute(
            "SELECT BuyerOrderNo FROM dbo.tbl_Purchase_Tracker WHERE Purchase_Header_ID = ?",
            header_id,
        )
        tracker_row = cur.fetchone()
        buyer_order_no = (tracker_row[0] if tracker_row else "") or ""

        def _num_sort_key(v):
            # Sorts numerically when possible (Line No./Entry No. are
            # plain integers-as-strings), blanks/non-numeric values last,
            # in their original relative order.
            s = str(v or "").strip()
            try:
                return (0, float(s))
            except ValueError:
                return (1, s)

        # "No." and "HSN/SAC Code" are only mandatory conditionally (on the
        # line's own Type — see excel_export.required_fields_for_line_type),
        # so always fetch both and pick the right one per line below.
        # "Narration" is display-only - see with_narration below.
        line_wanted = excel_export.REQUIRED_LINE_FIELDS + ["No.", "HSN/SAC Code", "Narration"]
        line_cols = _existing_cols(cur, "tbl_Purchase_Line", line_wanted)
        line_rows = []
        if line_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in line_cols)} "
                "FROM dbo.tbl_Purchase_Line WITH (NOLOCK) WHERE Purchase_Header_ID = ?",
                header_id,
            )
            line_rows = [dict(zip(line_cols, r)) for r in cur.fetchall()]
            # Sort by Line No. (the PO's own item sequence) so the Fields
            # popup lists lines in invoice order rather than whatever order
            # SQL happened to return them in.
            line_rows.sort(key=lambda ln: _num_sort_key(ln.get("Line No.")))

        # Nav_Part_Description (Service First's GetHSNDetails item-master
        # description) isn't a saved tbl_Purchase_Line column - it only ever
        # lived in the extracted JSON at process time (see
        # service_api._apply_hsn_map / _description_mismatch, the actual
        # DATA MISMATCH check for this). Reload it from the tracker's
        # SourceJson (same lookup as apply_manual_buyer_order) and key it by
        # cleaned Description so it can be shown alongside the PDF's own
        # Description for comparison - not a mandatory field, just extra
        # context for why SF's description didn't match.
        nav_part_desc_by_desc = {}
        # The PDF's own raw HSN reading (before Service First's GetHSNDetails
        # match either confirms it or blanks it - see service_api._hsn_lookup_
        # items) is never saved as a Purchase Line column, only kept in this
        # same source JSON under "hsn" - needed below so a genuinely blank
        # PDF HSN (nothing to confirm in the first place) isn't flagged as
        # "missing" the same way a PDF HSN that SF failed to confirm is.
        pdf_hsn_by_desc = {}
        source_data = {}
        cur.execute(
            "SELECT SourceJson FROM dbo.tbl_Purchase_Tracker WITH (NOLOCK) "
            "WHERE Purchase_Header_ID = ?", header_id,
        )
        json_row = cur.fetchone()
        json_path = json_row[0] if json_row else None
        if json_path and os.path.isfile(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as fp:
                    source_data = json.load(fp)
                for item in source_data.get("items", []) or []:
                    key = str(item.get("Description") or "").strip().lower()
                    if key:
                        nav_part_desc_by_desc[key] = str(item.get("Nav_Part_Description") or "")
                        pdf_hsn_by_desc[key] = str(item.get("hsn") or "")
            except (OSError, json.JSONDecodeError):
                pass

        def with_nav_part_description(ln, rows):
            # SERVICE invoices never call Service First at all (see is_service
            # above) - there's no SF Part Description to show or compare
            # against, ever.
            if is_service:
                return rows
            # Freight Outward / Courier lines are "Charge (Item)" rows, not
            # "Item" - they're never looked up in GetHSNDetails at all (see
            # service_api._hsn_lookup_items/_apply_hsn_map skipping "_charge"
            # items), so Nav_Part_Description has no meaning for them.
            if ln.get("Type") != "Item":
                return rows
            desc_key = str(ln.get("Description") or "").strip().lower()
            if desc_key not in nav_part_desc_by_desc:
                return rows
            v = nav_part_desc_by_desc[desc_key]
            new_field = {
                "field": "SF Part Description", "value": v, "missing": not v.strip(),
                "source": "Service First",
            }
            idx = next((i for i, f in enumerate(rows) if f["field"] == "Invoice Part Description"), None)
            if idx is None:
                return rows + [new_field]
            result = rows[:idx + 1] + [new_field] + rows[idx + 1:]
            # "No." otherwise lands at the very end (required_fields_for_line_type
            # appends it last) - move it to sit right after SF Part
            # Description instead, so the two SF-sourced item-match fields
            # are shown together.
            no_idx = next((i for i, f in enumerate(result) if f["field"] == "No."), None)
            if no_idx is not None:
                no_field = result.pop(no_idx)
                result.insert(idx + 2, no_field)
            return result

        def with_hsn_fields(ln, rows):
            # ProductNo (the item's HSN Number, not a Navision item no. -
            # despite the name) and HSN_Type are already saved on the line
            # as "HSN/SAC Code" / "GST Group Type" (see the field mapping:
            # HSN/SAC Code <- ProductNo, GST Group Type <- HSN_Type). For an
            # "Item" line that value came from Service First's GetHSNDetails
            # match; for a "Charge (Item)" (Freight Outward/Courier) line SF
            # is never queried at all (see service_api._hsn_lookup_items
            # skipping "_charge" items), so whatever's stored there is the
            # PDF's own extracted value instead - shown here under the SF
            # field names either way so both line types can be compared
            # against what Service First actually calls them.
            # SERVICE invoices never call Service First (see is_service
            # above) - "HSN/SAC Code" there is only ever whatever the PDF
            # itself printed, with nothing to confirm/blank it, so it's
            # shown as a plain PDF value and never flagged missing, same as
            # the Charge-line case below.
            source = "Service First" if (ln.get("Type") == "Item" and not is_service) else "PDF"
            product_no = str(ln.get("HSN/SAC Code") or "")
            missing = not product_no.strip()
            if ln.get("Type") == "Item" and not is_service:
                # A blank result only counts as "missing" when the PDF
                # itself actually had an HSN that SF failed to confirm - if
                # the PDF never printed one either, there was nothing for SF
                # to confirm in the first place, so it's not a real data
                # problem.
                if missing:
                    desc_key = str(ln.get("Description") or "").strip().lower()
                    missing = bool(pdf_hsn_by_desc.get(desc_key, "").strip())
            else:
                # HSN/SAC Code is optional on a Charge (Item) line (freight/
                # courier/postage): many vendors never print one, and
                # excel_export.required_fields_for_line_type never requires
                # it for this Type either - a blank value here is never a
                # real data problem, just show whatever the PDF had (if
                # anything) without flagging it.
                missing = False
            extra = [
                {"field": "HSN/SAC Code", "value": product_no,
                 "missing": missing, "source": source},
            ]
            idx = next((i for i, f in enumerate(rows) if f["field"] == "No."), None)
            if idx is None:
                idx = next((i for i, f in enumerate(rows)
                            if f["field"] in ("SF Part Description", "Invoice Part Description")),
                           len(rows) - 1)
            return rows[:idx + 1] + extra + rows[idx + 1:]

        printed_texts = [
            " ".join(str(item.get("Description") or "").split()).lower()
            for item in source_data.get("items", []) or []]

        def with_narration(ln, rows):
            """Narration right under the description, only when it has a
            value. Never mandatory. It holds the bill's own wording when the
            template fixes the Description, else a template value.
            Sample: 'Service Charges Received INS/2026/12/05-901560 ...'"""
            text = str(ln.get("Narration") or "")
            if not text.strip():
                return rows
            key = " ".join(text.split()).lower()
            row = {"field": "Narration", "value": text, "missing": False,
                   "source": "PDF" if any(p.startswith(key) for p in printed_texts) else "Template"}
            idx = next((i for i, f in enumerate(rows)
                        if f["field"] == "Invoice Part Description"), len(rows) - 1)
            return rows[:idx + 1] + [row] + rows[idx + 1:]

        # "Source Ref. No." (= the Purchase Line's own Line No. - see
        # excel_export._link_override) and "Entry No." are fetched purely
        # to sort by below, alongside REQUIRED_RESERVATION_FIELDS' own
        # displayed columns - neither is added to the popup's field list.
        res_wanted = excel_export.REQUIRED_RESERVATION_FIELDS + ["Source Ref. No.", "Entry No."]
        res_cols = _existing_cols(cur, "tbl_Reservation_Entry", res_wanted)
        res_rows = []
        if res_cols:
            cur.execute(
                f"SELECT {', '.join(_q(c) for c in res_cols)} "
                "FROM dbo.tbl_Reservation_Entry WITH (NOLOCK) WHERE Purchase_Header_ID = ?",
                header_id,
            )
            res_rows = [dict(zip(res_cols, r)) for r in cur.fetchall()]
            # Same forced recompute as fetch_batch() - a row saved before
            # the Source Subtype fix still has the old "Order" text stored.
            for rr in res_rows:
                if "Source Subtype" in rr:
                    rr["Source Subtype"] = "1"
            # Sort by (Line No., Entry No.) to match line_rows' own Line
            # No. sort above - groups each reservation under its Purchase
            # Line, multiple rows for the same line (Quantity > 1) ordered
            # by Entry No. next.
            res_rows.sort(key=lambda rs: (_num_sort_key(rs.get("Source Ref. No.")),
                                           _num_sort_key(rs.get("Entry No."))))

        header_rows_out = field_rows("Purchase Header", header_wanted, header_values)

        # Address 2 rows, shown right under their mandatory Address row.
        # Optional by nature (a short address fits entirely in Address 1),
        # so blank reads "Optional", never "Missing"; a filled one is "OK".
        # Display-only - the mandatory-field gate (excel_export.
        # missing_required_fields) never looks at these.
        with_address2 = []
        for row in header_rows_out:
            with_address2.append(row)
            addr2 = optional_address2.get(row["field"])
            if addr2 and addr2 in header_values:
                v2 = header_values.get(addr2)
                v2 = "" if v2 is None else str(v2)
                blank2 = not v2.strip()
                with_address2.append({
                    "field": addr2, "value": v2, "missing": blank2,
                    "source": excel_export.field_source("Purchase Header", addr2, field_mapping),
                    "optional": blank2,
                })
        header_rows_out = with_address2
        # Not printed on the PDF - filled from config (see processor.py).
        if source_data.get("Ship_to_Address_Source"):
            for r in header_rows_out:
                if r["field"] in ("Ship-to Address", "Ship-to Address 2"):
                    r["source"] = source_data["Ship_to_Address_Source"]
        buyer_order_missing = not buyer_order_no.strip()
        buyer_order_row = {
            "field": "Buyer Order No", "value": buyer_order_no,
            "missing": buyer_order_missing, "source": "PDF",
            # SERVICE invoices never carry a Buyer's Order No. at all (see
            # is_service above) - a blank one there isn't a data problem to
            # flag, just this invoice type genuinely never having one.
            # "missing" stays as computed (some callers may still key off
            # it), but the popup shows "Optional" instead of "Missing" for
            # this specific, expected case.
            "optional": is_service and buyer_order_missing,
        }
        # Vendor Code (Nav_VendorCode / "Buy-from Vendor No.") — required for
        # every invoice type, never "Optional": PART gets it from Service
        # First; SERVICE never calls SF at all, so it's instead hand-written
        # onto the scanned PDF (see anchor_extract.py's "Vendor Code" label).
        # Either way a blank one is a genuine, actionable "Missing" (see
        # excel_export.missing_required_fields's own unconditional check,
        # which now routes either type's blank Vendor Code to DATA MISMATCH).
        vendor_code = ""
        if _hdr_col(cur, "Buy-from Vendor No."):
            cur.execute(
                "SELECT [Buy-from Vendor No.] FROM dbo.tbl_Purchase_Header WITH (NOLOCK) WHERE Id = ?",
                header_id,
            )
            vc_row = cur.fetchone()
            vendor_code = (vc_row[0] if vc_row else "") or ""
        vendor_code_missing = not vendor_code.strip()
        vendor_code_row = {
            "field": "Vendor Code", "value": vendor_code,
            "missing": vendor_code_missing,
            # PART gets it from Service First; SERVICE never calls SF at
            # all, so its code is instead read straight off the scanned
            # PDF (see anchor_extract.py's "Vendor Code" label / invoice_
            # schema.py's vendor_code) - the popup should say so honestly.
            "source": "PDF" if is_service else "Service First",
            "optional": False,
        }

        # Shown right before InvoiceNo (REQUIRED_HEADER_FIELDS' own last
        # entry) so the invoice-identifying fields sit together.
        invoiceno_idx = next(
            (i for i, r in enumerate(header_rows_out) if r["field"] == "InvoiceNo"), None)
        extra_rows = [buyer_order_row, vendor_code_row]
        header_rows_out = (
            header_rows_out[:invoiceno_idx] + extra_rows + header_rows_out[invoiceno_idx:]
            if invoiceno_idx is not None else header_rows_out + extra_rows
        )

        def with_gl_code_label(rows):
            # An EXPENSES line's "No." is its hand-written G/L Code - say so.
            if invoice_type_actual == "EXPENSES":
                for r in rows:
                    if r["field"] == "No.":
                        r["field"] = "G/L Code (No.)"
            return rows

        result = {
            "header": header_rows_out,
            "lines": [
                {"label": ln.get("Description", "") or f"Line {i + 1}",
                 # "HSN/SAC Code" is excluded here even though it's part of
                 # required_fields_for_line_type (needed there for the
                 # mandatory-field gate) - with_hsn_fields below already
                 # adds this exact same column itself (with the missing-
                 # ness rule refined for a part's PDF-vs-SF comparison), so
                 # including it here too would show the value twice. "No."
                 # (Nav Item No.) is NOT excluded for a SERVICE invoice
                 # (unlike before) - it only ever comes from Service First,
                 # which SERVICE never calls, but field_rows' own "optional"
                 # flag above now shows that honestly as "Optional" rather
                 # than hiding the row outright.
                 "fields": with_narration(ln, with_gl_code_label(with_hsn_fields(ln, with_nav_part_description(ln, field_rows(
                     "Purchase Line",
                     [f for f in excel_export.required_fields_for_line_type(
                         ln.get("Type"), invoice_type_actual if is_service else None)
                      if f != "HSN/SAC Code"],
                     ln)))))}
                for i, ln in enumerate(line_rows)
            ],
            "reservations": [
                {"label": rs.get("Item No.", "") or f"Reservation {i + 1}",
                 # Purchase Line No. (= Source Ref. No., the same value the
                 # rows are already sorted by above) - display-only, not a
                 # real mandatory-field check, so it's added straight onto
                 # the rendered list rather than through
                 # REQUIRED_RESERVATION_FIELDS: it just lets a user see at a
                 # glance which Purchase Line this reservation belongs to.
                 "fields": [
                     {"field": "Purchase Line No.", "value": rs.get("Source Ref. No.", ""),
                      "missing": False, "source": "System"},
                 ] + field_rows("Reservation Entry", excel_export.REQUIRED_RESERVATION_FIELDS, rs)}
                for i, rs in enumerate(res_rows)
            ],
        }
        # What exactly is wrong, in words - every field can be filled and the
        # invoice still not be right (more units billed than received).
        result["problems"] = []
        cur.execute("SELECT s.StatusName FROM dbo.tbl_Purchase_Tracker pt "
                    "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
                    "WHERE pt.Purchase_Header_ID = ?", header_id)
        status_row = cur.fetchone()
        if status_row and status_row[0] == "DATA MISMATCH" and not is_service:
            found = _part_line_problems(cur, [header_id]).get(header_id, [])
            result["problems"] = [p["text"] for p in found]
            if source_data.get("sf_problem"):
                result["problems"].append(source_data["sf_problem"])
            over = {p["item"]: p["text"] for p in found if p.get("item")}
            for ln, shown in zip(line_rows, result["lines"]):
                text = over.get(str(ln.get("No.") or "").strip().lower())
                for f in shown["fields"]:
                    if text and f["field"] == "Quantity":
                        f["reason"], f["check"] = text, True
            missing_names = sorted({
                f["field"] for f in result["header"] if f["missing"] and not f.get("optional")})
            if missing_names:
                result["problems"].append("No value for: " + ", ".join(missing_names) + ".")
        # Warnings only: never change a value or the status (a PIN is saved
        # exactly as printed, even when the vendor printed it wrong).
        from backend.reading import pin_code
        pin_cols = _existing_cols(cur, "tbl_Purchase_Header", [
            "Buy-from Post Code", "Pay-to Post Code", "Ship-to Post Code", "Vendor GST Reg. No."])
        pin_values = {}
        if pin_cols:
            cur.execute(f"SELECT {', '.join(_q(c) for c in pin_cols)} "
                        "FROM dbo.tbl_Purchase_Header WITH (NOLOCK) WHERE Id = ?", header_id)
            row = cur.fetchone()
            if row:
                pin_values = dict(zip(pin_cols, row))
        result["warnings"] = list(source_data.get("pin_repairs") or []) + list(source_data.get("value_repairs") or []) + pin_code.warnings(pin_values)
        # The invoice No. of an original PDF is its own printed text: a
        # number outside the vendor's usual shapes is only flagged (the
        # vendor may have changed its numbering).
        from backend.reading import proof
        if proof.invoice_no_off_pattern(
                {"seller_gstin": pin_values.get("Vendor GST Reg. No."),
                 "invoice_no": header_values.get("InvoiceNo") or header_values.get("Vendor Invoice No.")}):
            result["warnings"].append(
                "Vendor Invoice No. does not look like this vendor's usual invoice numbers "
                "- it might be wrong, please check.")
        return result
    finally:
        conn.close()


# A Purchase Line column never touched by _sync_resolved_fields even when
# field_source() would call it Service-First/Template-sourced for some
# vendor's own mapping - "Description" is the one column a user can
# directly confirm/correct themselves (Part Description Mapping), and this
# sync is ALSO what runs right after such a correction (see
# revalidate_header_after_description_fix) - overwriting it back from a
# generic resolved value the same instant would silently discard the very
# fix the user just made.
_LINE_SYNC_EXCLUDED_COLUMNS = {"Description"}


def _sync_resolved_fields(header_id, data, invoice_type=None, mapping=None):
    """Write every Purchase Header / Purchase Line column whose value is
    Service-First- or Template-sourced (field_source(...) in ("Service
    First", "Template")) from `data`'s freshly resolved mapping output
    (build_rows_grouped) back into the database - run this after anything
    that can change what SF/the Template now supplies for an
    ALREADY-SAVED invoice (a Buyer's Order No. keyed in on Buyer Order
    Entry, a Part Description confirmed on Part Description Mapping), so
    the stored row reflects today's resolution instead of staying frozen
    at whatever was first saved. A column that resolves blank this time is
    left untouched rather than overwritten - most often that just means
    THIS particular call got no row back from SF (e.g. a transient API
    timeout), not that a previously confirmed value has genuinely gone
    away. Purchase Line rows are matched to data["items"] positionally in
    [Line No.] order - the same stable join fix_purchase_line_descriptions
    already relies on. Reservation Entry isn't handled here: every caller
    already fully rebuilds it via usp_ReplaceReservation instead of
    patching it column by column.
    Sample: _sync_resolved_fields(42, data, invoice_type="PART")"""
    from backend.services import excel_export
    mapping = mapping if mapping is not None else excel_export.load_mapping()
    grouped = excel_export.build_rows_grouped([data])
    group = grouped["groups"][0] if grouped["groups"] else {"header": {}, "lines": []}

    def _syncable(sheet, col, value):
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
        return excel_export.field_source(sheet, col, mapping, invoice_type) in ("Service First", "Template")

    conn = get_connection()
    try:
        cur = conn.cursor()

        sets, params = [], []
        for col, value in (group.get("header") or {}).items():
            if _syncable("Purchase Header", col, value) and _hdr_col(cur, col):
                sets.append(f"{_q(col)} = ?")
                params.append(value)
        if sets:
            params.append(header_id)
            cur.execute(f"UPDATE dbo.tbl_Purchase_Header SET {', '.join(sets)} WHERE Id = ?", *params)

        new_lines = group.get("lines") or []
        if new_lines:
            cur.execute(
                "SELECT Id FROM dbo.tbl_Purchase_Line WHERE Purchase_Header_ID = ? "
                "ORDER BY [Line No.]", header_id)
            existing_ids = [r[0] for r in cur.fetchall()]
            line_cols = sorted({
                c for line in new_lines for c in line
                if c not in ("_pdf_hsn",) and c not in _LINE_SYNC_EXCLUDED_COLUMNS
                and _line_col(cur, c)
            })
            for line_id, line in zip(existing_ids, new_lines):
                sets, params = [], []
                for c in line_cols:
                    value = line.get(c)
                    if _syncable("Purchase Line", c, value):
                        sets.append(f"{_q(c)} = ?")
                        params.append(value)
                if sets:
                    params.append(line_id)
                    cur.execute(f"UPDATE dbo.tbl_Purchase_Line SET {', '.join(sets)} WHERE Id = ?", *params)

        conn.commit()
    finally:
        conn.close()


def set_buyer_order_no(header_id, order_no, verdict, user_id=None):
    """Persist a manually-keyed Buyer's Order No. and the recomputed verdict for
    one invoice (Buyer Order Entry menu).
    Sample: set_buyer_order_no(42, 'SPRPUR/2026/04/27-83650',
            {'status': 'READY TO LOAD', 'is_active': True, 'is_synced': True}, 7)
    Updates the header's Buyer's Order No. column (when present) and the
    tracker's BuyerOrderNo / StatusID / IsActive / IsSynced / SyncedDatetime.
    Returns {file_name, new_status}."""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.execute(
            "SELECT FileName FROM dbo.tbl_Purchase_Tracker WHERE Purchase_Header_ID = ?",
            header_id)
        row = cur.fetchone()
        if not row:
            return None
        file_name = row[0]

        _before = _audit_ctx(cur, header_id)   # (file, batch, invoice no, status, old PO)

        # Header PO column only exists when the field mapping produced it.
        if _hdr_col(cur, "Buyer's Order No."):
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Header SET [Buyer's Order No.] = ? WHERE Id = ?",
                order_no, header_id)

        status_name = (verdict or {}).get("status")
        is_active = 1 if (verdict or {}).get("is_active") else 0
        is_synced = 1 if (verdict or {}).get("is_synced") else 0

        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker "
            "SET BuyerOrderNo = ?, "
            "    StatusID = ISNULL((SELECT StatusId FROM dbo.tbl_status "
            "                       WHERE StatusName = ?), StatusID), "
            "    IsActive = ?, IsSynced = ?, "
            "    SyncedDatetime = CASE WHEN ? = 1 THEN GETDATE() ELSE SyncedDatetime END, "
            "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
            "WHERE Purchase_Header_ID = ?",
            order_no, status_name, is_active, is_synced, is_synced,
            user_id, header_id)
        conn.commit()
        log_event("BUYER_ORDER_UPDATED", header_id=header_id, user_id=user_id,
                  from_status=_before[3], to_status=status_name,
                  detail=f"Buyer Order No: {(_before[4] or '(blank)')} -> {order_no} (keyed in on Buyer Order Entry)")
        if _before[3] != status_name:
            log_event("STATUS_CHANGED", header_id=header_id, user_id=user_id,
                      from_status=_before[3], to_status=status_name,
                      detail="After the Buyer Order No was entered")
        return {"file_name": file_name, "new_status": status_name}
    finally:
        conn.close()


def set_nav_vendor_code(header_id, vendor_code, verdict, user_id=None):
    """Persist a manually-keyed NAV vendor code and the recomputed verdict
    for one SERVICE invoice (Vendor Code Entry menu).
    Sample: set_nav_vendor_code(42, 'V00123',
            {'status': 'READY TO LOAD', 'is_active': True, 'is_synced': False}, 7)
    Updates the header's "Buy-from Vendor No." AND "Pay-to Vendor No."
    columns (when present - both always carry the same value, same as
    Service First writes for PART, see service_api.py's field map) and the
    tracker's StatusID / IsActive / IsSynced / SyncedDatetime.
    Returns {file_name, new_status}."""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.execute(
            "SELECT FileName FROM dbo.tbl_Purchase_Tracker WHERE Purchase_Header_ID = ?",
            header_id)
        row = cur.fetchone()
        if not row:
            return None
        file_name = row[0]

        _before = _audit_ctx(cur, header_id)
        _old_vendor = ""
        if _hdr_col(cur, "Pay-to Vendor No."):
            cur.execute("SELECT [Pay-to Vendor No.] FROM dbo.tbl_Purchase_Header WHERE Id = ?", header_id)
            _vr = cur.fetchone()
            _old_vendor = (_vr[0] if _vr else "") or ""

        # Header columns only exist when the field mapping produced them.
        if _hdr_col(cur, "Buy-from Vendor No."):
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Header SET [Buy-from Vendor No.] = ? WHERE Id = ?",
                vendor_code, header_id)
        if _hdr_col(cur, "Pay-to Vendor No."):
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Header SET [Pay-to Vendor No.] = ? WHERE Id = ?",
                vendor_code, header_id)

        status_name = (verdict or {}).get("status")
        is_active = 1 if (verdict or {}).get("is_active") else 0
        is_synced = 1 if (verdict or {}).get("is_synced") else 0

        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker "
            "SET StatusID = ISNULL((SELECT StatusId FROM dbo.tbl_status "
            "                       WHERE StatusName = ?), StatusID), "
            "    IsActive = ?, IsSynced = ?, "
            "    SyncedDatetime = CASE WHEN ? = 1 THEN GETDATE() ELSE SyncedDatetime END, "
            "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
            "WHERE Purchase_Header_ID = ?",
            status_name, is_active, is_synced, is_synced,
            user_id, header_id)
        conn.commit()
        log_event("VENDOR_CODE_UPDATED", header_id=header_id, user_id=user_id,
                  from_status=_before[3], to_status=status_name,
                  detail=f"NAV Vendor Code: {_old_vendor or '(blank)'} -> {vendor_code} (keyed in on Vendor Code Entry)")
        if _before[3] != status_name:
            log_event("STATUS_CHANGED", header_id=header_id, user_id=user_id,
                      from_status=_before[3], to_status=status_name,
                      detail="After the NAV Vendor Code was entered")
        return {"file_name": file_name, "new_status": status_name}
    finally:
        conn.close()


def upsert_vendor_master(header_ids):
    """Record/refresh one vendor-master row per NAV vendor code for the
    given headers - called from advance_status() only on the transition
    TO 'LOADED' (see tbl_Vendor_Master's own schema comment for why that
    point specifically). Reads whatever the header row already has (every
    field here was itself extracted from the PDF or calculated during
    processing - never looked up or guessed here), keyed by Nav_VendorCode
    ("Buy-from Vendor No."); a header with no code at all contributes
    nothing (nothing to key it by). A vendor code seen again on a later
    invoice OVERWRITES its row - always the latest extraction, not the
    first - so a vendor whose name/address reads more completely on a
    later invoice self-heals instead of being stuck with an earlier,
    thinner read.
    Sample: upsert_vendor_master([12, 13])"""
    ids = [int(h) for h in (header_ids or [])]
    if not ids:
        return 0

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()

        def col(name, cast="NVARCHAR(400)"):
            return f"h.{_q(name)}" if _hdr_col(cur, name) else f"CAST(NULL AS {cast})"

        id_ph = ", ".join("?" for _ in ids)
        cur.execute(
            "SELECT h.Id, "
            f"{col('Buy-from Vendor No.', 'NVARCHAR(50)')}, "
            f"{col('Buy-from Vendor Name')}, "
            f"{col('Buy-from Address', 'NVARCHAR(100)')}, "
            f"{col('Buy-from Address 2', 'NVARCHAR(100)')}, "
            f"{col('Buy-from Post Code', 'NVARCHAR(20)')}, "
            f"{col('State', 'NVARCHAR(100)')}, "
            f"{col('GST Order Address State', 'NVARCHAR(10)')}, "
            f"{col('Vendor GST Reg. No.', 'NVARCHAR(20)')}, "
            f"{col('GST Vendor Type', 'NVARCHAR(50)')}, "
            f"{col('Pay-to Vendor No.', 'NVARCHAR(50)')}, "
            f"{col('Pay-to Name')}, "
            f"{col('Pay-to Address', 'NVARCHAR(100)')}, "
            f"{col('Pay-to Address 2', 'NVARCHAR(100)')}, "
            f"{col('Pay-to City', 'NVARCHAR(100)')}, "
            f"{col('Pay-to Post Code', 'NVARCHAR(20)')}, "
            f"{col('InvoiceNo', 'NVARCHAR(200)')} "
            "FROM dbo.tbl_Purchase_Header h "
            f"WHERE h.Id IN ({id_ph})",
            *ids)
        rows = cur.fetchall()

        it_col = "it.InvoiceTypeName" if _table_exists(cur, "tbl_InvoiceType") else "NULL"
        invoice_types = {}
        if rows:
            hid_ph = ", ".join("?" for _ in rows)
            cur.execute(
                f"SELECT pt.Purchase_Header_ID, {it_col} FROM dbo.tbl_Purchase_Tracker pt "
                "LEFT JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
                f"WHERE pt.Purchase_Header_ID IN ({hid_ph})",
                *[r[0] for r in rows])
            invoice_types = {hid: it for hid, it in cur.fetchall()}

        count = 0
        for (hid, vcode, name, addr1, addr2, pin, state, state_code, gstin,
             gst_type, pay_vcode, pay_name, pay_addr1, pay_addr2, pay_city,
             pay_pin, invoice_no) in rows:
            vcode = (vcode or "").strip()
            if not vcode:
                continue
            cur.execute(
                "IF EXISTS (SELECT 1 FROM dbo.tbl_Vendor_Master WHERE Nav_VendorCode = ?) "
                "UPDATE dbo.tbl_Vendor_Master SET "
                "    Vendor_Name = ?, Vendor_Address1 = ?, Vendor_Address2 = ?, "
                "    Vendor_Pincode = ?, Vendor_State = ?, Vendor_State_Code = ?, "
                "    Vendor_GSTIN = ?, GST_Vendor_Type = ?, Pay_to_Vendor_No = ?, "
                "    Pay_to_Name = ?, Pay_to_Address1 = ?, Pay_to_Address2 = ?, "
                "    Pay_to_City = ?, Pay_to_Post_Code = ?, Invoice_Type = ?, "
                "    Last_Invoice_No = ?, Last_Header_ID = ?, LastModifiedDatetime = GETDATE() "
                "WHERE Nav_VendorCode = ? "
                "ELSE "
                "INSERT INTO dbo.tbl_Vendor_Master "
                "   (Nav_VendorCode, Vendor_Name, Vendor_Address1, Vendor_Address2, "
                "    Vendor_Pincode, Vendor_State, Vendor_State_Code, Vendor_GSTIN, "
                "    GST_Vendor_Type, Pay_to_Vendor_No, Pay_to_Name, Pay_to_Address1, "
                "    Pay_to_Address2, Pay_to_City, Pay_to_Post_Code, Invoice_Type, "
                "    Last_Invoice_No, Last_Header_ID, LastModifiedDatetime) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, GETDATE())",
                vcode, name, addr1, addr2, pin, state, state_code, gstin,
                gst_type, pay_vcode, pay_name, pay_addr1, pay_addr2, pay_city,
                pay_pin, invoice_types.get(hid), invoice_no, hid, vcode,
                vcode, name, addr1, addr2, pin, state, state_code, gstin,
                gst_type, pay_vcode, pay_name, pay_addr1, pay_addr2, pay_city,
                pay_pin, invoice_types.get(hid), invoice_no, hid,
            )
            count += 1
        conn.commit()
        return count
    finally:
        conn.close()


def advance_status(header_ids, from_statuses, to_status, user_id=None):
    """Bulk-advance the tracker status of selected invoices (Load / Post /
    Complete). Only rows currently in one of `from_statuses` are moved.
    Sample: advance_status([12, 13], ['READY TO LOAD'], 'LOADED', 7)
    Returns {'count': <rows changed>, 'files': [<FileName>, ...],
    'header_ids': [...], 'duplicate_no': [{'header_id', 'no'}, ...]} so the
    caller can relocate each PDF into its new status folder and alert on
    any header that got blocked.

    [No.] is no longer generated/finalized here - it becomes real back at
    Excel-download time (see fetch_batch/_assign_document_numbers).
    Advancing to LOADED instead guards against a duplicate: any qualifying
    header whose current (non-blank) [No.] already exists on a DIFFERENT
    header is left exactly where it is - excluded from this advance - and
    reported back in 'duplicate_no' so the caller can alert the user,
    rather than silently letting two invoices share one Document No."""
    ids = [int(h) for h in (header_ids or [])]
    froms = [s for s in (from_statuses or []) if s]
    if not ids or not froms or not to_status:
        return {"count": 0, "files": [], "header_ids": [], "duplicate_no": []}

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        id_ph = ", ".join("?" for _ in ids)
        from_ph = ", ".join("?" for _ in froms)

        # Files + header ids of the rows that actually qualify (for the
        # folder move below and, on Load, the duplicate check) — captured
        # before the UPDATE changes their status out from under a later
        # lookup.
        cur.execute(
            "SELECT pt.FileName, pt.Purchase_Header_ID, s.StatusName FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            f"WHERE pt.Purchase_Header_ID IN ({id_ph}) AND s.StatusName IN ({from_ph})",
            *ids, *froms)
        qualifying = cur.fetchall()
        # Kept positionally paired (files[i] <-> qualifying_ids[i]) - a row
        # with no FileName is dropped from both together, not just files,
        # so callers that zip the two (e.g. the ALL_INVOICES archive copy)
        # can't get misaligned.
        files, qualifying_ids = [], []
        from_of = {}
        for fname, hid, sname in qualifying:
            if fname:
                files.append(fname)
                qualifying_ids.append(hid)
                from_of[hid] = sname

        duplicate_no = []
        if to_status == "LOADED" and qualifying_ids and _hdr_col(cur, "No."):
            qid_ph = ", ".join("?" for _ in qualifying_ids)
            cur.execute(
                f"SELECT Id, [No.] FROM dbo.tbl_Purchase_Header "
                f"WHERE Id IN ({qid_ph}) AND [No.] IS NOT NULL AND [No.] <> ''",
                *qualifying_ids)
            for hid, no in cur.fetchall():
                cur.execute(
                    "SELECT COUNT(*) FROM dbo.tbl_Purchase_Header WHERE [No.] = ? AND Id <> ?",
                    no, hid)
                if cur.fetchone()[0] > 0:
                    duplicate_no.append({"header_id": hid, "no": no})

        if duplicate_no:
            blocked = {d["header_id"] for d in duplicate_no}
            ids = [i for i in ids if i not in blocked]
            keep = [i for i, hid in enumerate(qualifying_ids) if hid not in blocked]
            files = [files[i] for i in keep]
            qualifying_ids = [qualifying_ids[i] for i in keep]

        count = 0
        if ids:
            id_ph = ", ".join("?" for _ in ids)
            cur.execute(
                "UPDATE pt "
                "SET pt.StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = ?), "
                "    pt.LastModifiedById = ?, pt.LastModifiedDatetime = GETDATE() "
                "FROM dbo.tbl_Purchase_Tracker pt "
                "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
                f"WHERE pt.Purchase_Header_ID IN ({id_ph}) AND s.StatusName IN ({from_ph})",
                to_status, user_id, *ids, *froms)
            count = cur.rowcount if cur.rowcount is not None else len(files)

        conn.commit()
    finally:
        conn.close()

    _stage = {"LOADED": "Load", "POSTED": "Post", "COMPLETED": "Complete"}.get(to_status, to_status)
    for hid in qualifying_ids:
        log_event("STATUS_CHANGED", header_id=hid, user_id=user_id,
                  from_status=from_of.get(hid), to_status=to_status, detail=f"{_stage} step")

    # Record/refresh each qualifying vendor's own details the moment its
    # invoice actually reaches LOADED (see tbl_Vendor_Master's own schema
    # comment for why this exact point, not Ready to Load or Completed) -
    # own connection/transaction, after the tracker update above has
    # already committed, so a failure here (a vendor-master write is
    # best-effort reference data) can never roll back or block the real
    # status advance itself.
    if to_status == "LOADED" and qualifying_ids:
        try:
            upsert_vendor_master(qualifying_ids)
        except Exception:  # noqa: BLE001 - best-effort, never blocks Load
            import traceback
            traceback.print_exc()

    return {"count": count, "files": files, "header_ids": qualifying_ids,
            "duplicate_no": duplicate_no}


def reject_invoice(header_id, remark, user_id=None):
    """Accounts/Admin/Super Admin action on the Post page: reject one LOADED
    invoice back to REJECTED BY ACCOUNTS with a required remark explaining
    why. Stays
    IsActive=1 so it reappears on the Load page (alongside READY TO LOAD)
    for another attempt, with the remark visible there.
    Sample: reject_invoice(8, "Wrong GST rate on line 2", 11)"""
    remark = (remark or "").strip()
    if not remark:
        raise ValueError("A remark is required to reject an invoice.")
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.Id, pt.FileName, s.StatusName "
            "FROM dbo.tbl_Purchase_Tracker pt "
            "JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "WHERE pt.Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
        if not row:
            return None
        tracker_id, file_name, status_name = row
        if status_name != "LOADED":
            raise ValueError(f"Invoice is '{status_name}', not LOADED — it can't be rejected from here.")
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker "
            "SET StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'REJECTED BY ACCOUNTS'), "
            "    IsActive = 1, RejectRemark = ?, RejectedByID = ?, RejectedDatetime = GETDATE(), "
            "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
            "WHERE Id = ?",
            remark, user_id, user_id, tracker_id)
        conn.commit()
        log_event("REJECTED", header_id=header_id, user_id=user_id, from_status="LOADED",
                  to_status="REJECTED BY ACCOUNTS", detail=f"Rejected: {remark}")
        return {"file_name": file_name}
    finally:
        conn.close()


def invoices_by_header_ids(header_ids):
    """Invoices for a specific set of header ids, in the same shape as
    invoices_by_status/invoices_by_batch (used to build the invoice-no +
    vendor-name filename for the ALL_INVOICES archive copy).
    Sample: invoices_by_header_ids([12, 13])"""
    ids = [int(h) for h in (header_ids or [])]
    if not ids:
        return []
    ph = ", ".join("?" for _ in ids)
    return _invoice_list(f"h.Id IN ({ph})", ids)


def _current_batch_status(cur, batch_name):
    """This ONE batch's status label ('CREATED'/'DOWNLOADED'/'IN PROGRESS'/
    'LOADED'/'POSTED'/'COMPLETED'/'EXCLUDED'), same derivation
    list_batches/the Dashboard uses (see _batch_status_and_lock) - used to
    gate Include/Exclude purely on the invoice's OWN batch, never any
    other batch's."""
    cur.execute(
        "SELECT s.StatusName, COUNT(*) FROM dbo.tbl_Purchase_Tracker pt "
        "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
        "WHERE pt.BatchName = ? GROUP BY s.StatusName",
        batch_name)
    counts = {sname: cnt for sname, cnt in cur.fetchall()}
    downloaded = False
    if _table_exists(cur, "tbl_BatchDownload"):
        cur.execute("SELECT 1 FROM dbo.tbl_BatchDownload WHERE BatchName = ?", batch_name)
        downloaded = cur.fetchone() is not None
    ever_reincluded = _batch_ever_reincluded(cur, batch_name)
    status, _locked = _batch_status_and_lock(counts, downloaded, ever_reincluded)
    return status


def set_excluded(header_id, exclude, user_id=None):
    """Include / exclude one invoice. Excluding sets the tracker status to
    'Excluded' (remembering the prior status), flags IsExcluded and stamps
    ExcludedByID / ExcludedDatetime; including restores the prior status.
    Returns {file_name, new_status} so the caller can relocate the PDF.

    Re-including is gated purely on this invoice's OWN batch's current
    status (see _current_batch_status) - allowed while it's CREATED or
    DOWNLOADED, refused with a ValueError otherwise (IN PROGRESS/LOADED/
    POSTED/COMPLETED/EXCLUDED). Excluding gets one extra allowance: it's
    also permitted while the batch is IN PROGRESS, as long as THIS
    invoice's own current status hasn't itself advanced past READY TO
    LOAD (i.e. isn't in _BATCH_LOCK_STATUSES) - the batch-level lock
    exists because some OTHER invoice in it may already be committed
    downstream (Navision), which says nothing about whether pulling
    THIS still-unadvanced one out is safe. No OTHER batch's status is
    ever considered either way.
    Sample: set_excluded(42, True, 7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.StatusID, pt.PriorStatusID, pt.FileName, pt.BatchName, s.StatusName "
            "FROM dbo.tbl_Purchase_Tracker pt "
            "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "WHERE pt.Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
        if not row:
            return None
        file_name = row[2]
        batch_name = row[3]
        own_status = (row[4] or "").upper()

        if batch_name:
            status = _current_batch_status(cur, batch_name)
            allowed = status in ("CREATED", "DOWNLOADED") or (
                exclude and own_status not in _BATCH_LOCK_STATUSES
            )
            if not allowed:
                if exclude:
                    detail = (
                        "This is only allowed while a batch is still Created or "
                        "Downloaded, or - for excluding only - while this "
                        "invoice's own status hasn't advanced past Ready To Load."
                    )
                else:
                    detail = "This is only allowed while a batch is still Created or Downloaded."
                action = "exclude" if exclude else "re-include"
                raise ValueError(
                    f"Can't {action} this invoice — its batch '{batch_name}' "
                    f"is already {status}. {detail}"
                )

        if exclude:
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Tracker "
                "SET PriorStatusID = CASE WHEN ISNULL(IsExcluded,0)=1 THEN PriorStatusID ELSE StatusID END, "
                "    StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'EXCLUDED'), "
                "    IsExcluded = 1, ExcludedByID = ?, ExcludedDatetime = GETDATE(), "
                "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
                "WHERE Purchase_Header_ID = ?", user_id, user_id, header_id)
            # Release this invoice's minted Document No./Entry No. entirely
            # rather than letting it hold them forever - usp_FetchBatch's
            # @idset stops offering an Excluded header for re-minting, so a
            # frozen [No.] left in place would sit there indefinitely and
            # (before _find_no_collision became batch-aware) could even
            # make a later re-download of this SAME batch look like it
            # collided with "another batch" that was, confusingly, itself.
            # Clearing it also means a future re-Include (see the `else`
            # branch below/reprocess_reworkable_header) gets a genuinely
            # fresh number next download, same as any other blank-No. invoice.
            cur.execute("UPDATE dbo.tbl_Purchase_Header SET [No.] = NULL WHERE Id = ?", header_id)
            if _existing_cols(cur, "tbl_Purchase_Line", ["Document No."]):
                cur.execute(
                    "UPDATE dbo.tbl_Purchase_Line SET [Document No.] = NULL "
                    "WHERE Purchase_Header_ID = ?", header_id)
            if _table_exists(cur, "tbl_Reservation_Entry"):
                res_cols = [c for c in ("Source ID", "Entry No.")
                            if _existing_cols(cur, "tbl_Reservation_Entry", [c])]
                if res_cols:
                    set_clause = ", ".join(f"{_q(c)} = NULL" for c in res_cols)
                    cur.execute(
                        f"UPDATE dbo.tbl_Reservation_Entry SET {set_clause} "
                        "WHERE Purchase_Header_ID = ?", header_id)
            new_status = "EXCLUDED"
        else:
            cur.execute(
                "UPDATE dbo.tbl_Purchase_Tracker "
                "SET StatusID = ISNULL(PriorStatusID, StatusID), IsExcluded = 0, "
                "    ExcludedByID = NULL, ExcludedDatetime = NULL, "
                "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
                "WHERE Purchase_Header_ID = ?", user_id, header_id)
            _mark_batch_reincluded(cur, batch_name)
            cur.execute(
                "SELECT s.StatusName FROM dbo.tbl_Purchase_Tracker pt "
                "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
                "WHERE pt.Purchase_Header_ID = ?", header_id)
            nr = cur.fetchone()
            new_status = nr[0] if nr else None
        conn.commit()
        log_event("EXCLUDED" if exclude else "RE_INCLUDED", header_id=header_id, user_id=user_id,
                  from_status=(row[4] or None), to_status=new_status,
                  detail="Excluded from its batch" if exclude else "Included back into its batch")
        return {"file_name": file_name, "new_status": new_status}
    finally:
        conn.close()


# Statuses this escape hatch is reachable from - one row-level button on
# each of these two popups (Dashboard's status breakdown), nowhere else.
# Both are early-pipeline, non-terminal, IsActive=0 statuses - see
# mark_as_new_template's own docstring for why no batch-lock check is
# needed either way.
_NEW_TEMPLATE_ELIGIBLE_STATUSES = ("BUYER ORDER NO DOESN'T EXIST", "DATA MISMATCH")


def mark_as_new_template(header_id, user_id=None):
    """One-way escape hatch for a row parked at 'BUYER ORDER NO DOESN'T
    EXIST' or 'DATA MISMATCH': sometimes the real problem isn't a missing
    PO/field at all, it's that the invoice's own layout/format is bad or
    was never trained - no amount of typing a PO or fixing one field fixes
    that. This instead parks it at NEW TEMPLATE, same as if the very first
    processing run had failed to recognize its format (see processor.py's
    "new_format" verdict) - so it surfaces for retraining instead of
    sitting stuck here forever. Returns {file_name, new_status} so the
    caller can relocate the PDF (config_store.move_pdf_to_status) AND copy
    it into the New_Format training folder, exactly as app.py's endpoint
    for this does.

    Deliberately only allowed FROM one of _NEW_TEMPLATE_ELIGIBLE_STATUSES,
    AND only while this invoice's own batch is still CREATED (not yet
    Downloaded/In Progress/Loaded/...) - this isn't a generic status
    override, just the one row-level button on those two popups, offered
    only early, before the batch has started moving. Remembers the status
    it came from in NewTemplateFromStatusID, so revert_new_template can
    undo this exact step later.
    Sample: mark_as_new_template(42, 7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.StatusID, pt.FileName, s.StatusName, pt.BatchName "
            "FROM dbo.tbl_Purchase_Tracker pt "
            "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "WHERE pt.Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
        if not row:
            return None
        own_status_id, file_name, own_status, batch_name = row[0], row[1], (row[2] or ""), row[3]
        if own_status.upper() not in _NEW_TEMPLATE_ELIGIBLE_STATUSES:
            raise ValueError(
                f"This invoice is no longer at a status this applies to (now '{own_status}') "
                "— refresh the list."
            )
        if batch_name and _current_batch_status(cur, batch_name) != "CREATED":
            raise ValueError(
                f"Can't mark this invoice as New Template — its batch '{batch_name}' "
                "has already moved past Created."
            )
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker "
            "SET StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'NEW TEMPLATE'), "
            "    NewTemplateFromStatusID = ?, "
            "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
            "WHERE Purchase_Header_ID = ?", own_status_id, user_id, header_id)
        conn.commit()
        log_event("MARKED_NEW_TEMPLATE", header_id=header_id, user_id=user_id,
                  from_status=own_status, to_status="NEW TEMPLATE",
                  detail=f"Marked as New Template from {own_status.title()}")
        return {"file_name": file_name, "new_status": "NEW TEMPLATE"}
    finally:
        conn.close()


def revert_new_template(header_id, user_id=None):
    """Super Admin undo for mark_as_new_template: moves an invoice back
    from NEW TEMPLATE to whatever status it was marked FROM (currently
    always 'BUYER ORDER NO DOESN'T EXIST' - see NewTemplateFromStatusID,
    set only by mark_as_new_template). Returns {file_name, new_status} so
    the caller can move the PDF back to that status's folder.

    Refuses (ValueError) if the invoice isn't at NEW TEMPLATE any more, if
    NewTemplateFromStatusID is NULL - the latter means this row reached
    NEW TEMPLATE the ordinary way (an unrecognized format straight off
    first processing, see processor.py's "new_format" verdict), never via
    this button, so there's no 'previous stage' to revert to at all - or
    if this invoice's own batch has moved past CREATED in the meantime
    (some other invoice in the same batch could have advanced while this
    one sat parked at New Template).
    Sample: revert_new_template(42, 7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT pt.FileName, s.StatusName, pt.NewTemplateFromStatusID, ps.StatusName, pt.BatchName "
            "FROM dbo.tbl_Purchase_Tracker pt "
            "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
            "LEFT JOIN dbo.tbl_status ps ON ps.StatusId = pt.NewTemplateFromStatusID "
            "WHERE pt.Purchase_Header_ID = ?", header_id)
        row = cur.fetchone()
        if not row:
            return None
        file_name, own_status, prior_status_id, prior_status, batch_name = row
        own_status = own_status or ""
        if own_status.upper() != "NEW TEMPLATE":
            raise ValueError(
                f"This invoice is no longer at 'New Template' (now '{own_status}') "
                "— refresh the list."
            )
        if not prior_status_id:
            raise ValueError(
                "No previous status recorded for this invoice — it reached New "
                "Template from unrecognized-format processing, not from a revert-"
                "able 'Mark as New Template' action."
            )
        if batch_name and _current_batch_status(cur, batch_name) != "CREATED":
            raise ValueError(
                f"Can't revert this invoice — its batch '{batch_name}' has "
                "already moved past Created."
            )
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker "
            "SET StatusID = NewTemplateFromStatusID, NewTemplateFromStatusID = NULL, "
            "    LastModifiedById = ?, LastModifiedDatetime = GETDATE() "
            "WHERE Purchase_Header_ID = ?", user_id, header_id)
        conn.commit()
        log_event("REVERTED_NEW_TEMPLATE", header_id=header_id, user_id=user_id,
                  from_status="NEW TEMPLATE", to_status=prior_status,
                  detail="Reverted from New Template back to its previous status")
        return {"file_name": file_name, "new_status": prior_status}
    finally:
        conn.close()


# ===========================================================================
# Menu storage: Create Field, Field Mapping, Template
# ---------------------------------------------------------------------------
# These three menus previously persisted to columns.json / mapping.json /
# templates.json. They are now stored in SQL Server tables. Rules:
#   * Every table carries CreatedById / CreatedDatetime / ModifiedById /
#     ModifiedDatetime and an IsActive flag (soft delete — rows are never
#     physically removed).
#   * All writes (insert / update / soft-delete) go through stored
#     procedures that MERGE a table-valued parameter, so only genuinely
#     changed rows are written and nothing is inserted row-by-row in a loop.
#   * Reads are plain SELECTs of the active rows.
# ===========================================================================

_MENU_TABLE_DDL = [
    # Create Field: one active row per (sheet, column), order via SortOrder.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_SheetColumn')
    CREATE TABLE tbl_SheetColumn (
        Id               INT IDENTITY(1,1) PRIMARY KEY,
        SheetName        NVARCHAR(150) NOT NULL,
        ColumnName       NVARCHAR(200) NOT NULL,
        SortOrder        INT NOT NULL DEFAULT 0,
        IsActive         BIT NOT NULL DEFAULT 1,
        CreatedById      INT NULL,
        CreatedDatetime  DATETIME NOT NULL DEFAULT GETDATE(),
        ModifiedById     INT NULL,
        ModifiedDatetime DATETIME NULL,
        CONSTRAINT UQ_SheetColumn UNIQUE (SheetName, ColumnName)
    )
    """,
    # Field Mapping: Excel column -> JSON field (spec may be "=literal").
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_FieldMapping')
    CREATE TABLE tbl_FieldMapping (
        Id               INT IDENTITY(1,1) PRIMARY KEY,
        SheetName        NVARCHAR(150) NOT NULL,
        ColumnName       NVARCHAR(200) NOT NULL,
        JsonField        NVARCHAR(200) NULL,
        IsActive         BIT NOT NULL DEFAULT 1,
        CreatedById      INT NULL,
        CreatedDatetime  DATETIME NOT NULL DEFAULT GETDATE(),
        ModifiedById     INT NULL,
        ModifiedDatetime DATETIME NULL,
        CONSTRAINT UQ_FieldMapping UNIQUE (SheetName, ColumnName)
    )
    """,
    # Template header (entity + invoice type + name + PO format), keyed by
    # "entity\\invoice_type\\name".
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_Template')
    CREATE TABLE tbl_Template (
        Id               INT IDENTITY(1,1) PRIMARY KEY,
        Entity           NVARCHAR(20) NOT NULL,
        Name             NVARCHAR(400) NOT NULL,
        TemplateKey      NVARCHAR(500) NOT NULL,
        PONumberFormat   NVARCHAR(100) NULL,
        IsActive         BIT NOT NULL DEFAULT 1,
        CreatedById      INT NULL,
        CreatedDatetime  DATETIME NOT NULL DEFAULT GETDATE(),
        ModifiedById     INT NULL,
        ModifiedDatetime DATETIME NULL,
        CONSTRAINT UQ_Template UNIQUE (TemplateKey)
    )
    """,
    # Must exist before usp_ListUsers / usp_CreateUser / usp_UpdateUser are
    # created: a missing column on an existing table stops CREATE PROCEDURE,
    # and login itself needs these procedures. (init_user_table adds it too,
    # but only runs later.)
    "IF OBJECT_ID('dbo.tbl_User') IS NOT NULL AND COL_LENGTH('dbo.tbl_User','FullName') IS NULL "
    "ALTER TABLE dbo.tbl_User ADD FullName NVARCHAR(200) NULL",
    # Invoice type (PART / SERVICE) added to a table created before it
    # existed; existing rows are backfilled by migrate_template_invoice_type.
    "IF COL_LENGTH('dbo.tbl_Template','InvoiceType') IS NULL "
    "ALTER TABLE dbo.tbl_Template ADD InvoiceType NVARCHAR(20) NULL",
    # Whether a scanned/photocopied invoice under THIS template is OCR-
    # extracted instead of rejected outright - moved here from a blanket
    # per-invoice-type Configuration toggle, since whether a vendor's own
    # scan quality is trustworthy is really a per-template (per-vendor)
    # call, not a per-invoice-type one. Off by default, same conservative
    # starting point the old per-type toggles had.
    "IF COL_LENGTH('dbo.tbl_Template','AllowScannedPdfs') IS NULL "
    "ALTER TABLE dbo.tbl_Template ADD AllowScannedPdfs BIT NOT NULL DEFAULT 0",
    # The template's vendors are not GST registered (no GSTIN) - ticked on
    # the Template screen; such a template lives under an "UnRegistered"
    # level (PT\SERVICE\UnRegistered\Outlocation). Off by default: every
    # existing template stays a GST-registered vendor template.
    "IF COL_LENGTH('dbo.tbl_Template','GstUnregistered') IS NULL "
    "ALTER TABLE dbo.tbl_Template ADD GstUnregistered BIT NOT NULL DEFAULT 0",
    # Template static values (child of tbl_Template) — normalized one row
    # per (template, sheet, column).
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_TemplateStaticValue')
    CREATE TABLE tbl_TemplateStaticValue (
        Id               INT IDENTITY(1,1) PRIMARY KEY,
        TemplateId       INT NOT NULL,
        SheetName        NVARCHAR(150) NOT NULL,
        ColumnName       NVARCHAR(200) NOT NULL,
        StaticValue      NVARCHAR(MAX) NULL,
        IsActive         BIT NOT NULL DEFAULT 1,
        CreatedById      INT NULL,
        CreatedDatetime  DATETIME NOT NULL DEFAULT GETDATE(),
        ModifiedById     INT NULL,
        ModifiedDatetime DATETIME NULL,
        CONSTRAINT FK_TemplateStatic_Template
            FOREIGN KEY (TemplateId) REFERENCES tbl_Template(Id),
        CONSTRAINT UQ_TemplateStatic UNIQUE (TemplateId, SheetName, ColumnName)
    )
    """,
    # ---- Status / purchase-header base (needed for the tracker FKs) ------
    # tbl_status and a base tbl_Purchase_Header must exist before the tracker
    # table can reference them. tbl_Purchase_Header is normally created lazily
    # during processing (_ensure_table); create a minimal base here so the FK
    # can be declared. init_status_table also seeds tbl_status; seed here too
    # so 'initiated'/'processed' exist regardless of call order.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_status')
    CREATE TABLE tbl_status (
        StatusId   INT IDENTITY(1,1) PRIMARY KEY,
        StatusName NVARCHAR(150) NOT NULL UNIQUE
    )
    """,
    # Rename in place (UPDATE, not delete+reinsert) so every existing
    # tracker row's StatusID keeps pointing at the same row - only its
    # display name changes. Must run before the seed INSERT below, or the
    # seed would insert "DATA MISMATCH" as a brand new row (since it
    # doesn't exist yet under that name) while old rows stay orphaned on
    # the never-updated "INCOMPLETE DATA" name.
    "IF EXISTS (SELECT 1 FROM dbo.tbl_status WHERE StatusName = 'INCOMPLETE DATA') "
    "AND NOT EXISTS (SELECT 1 FROM dbo.tbl_status WHERE StatusName = 'DATA MISMATCH') "
    "UPDATE dbo.tbl_status SET StatusName = 'DATA MISMATCH' WHERE StatusName = 'INCOMPLETE DATA'",
    f"""
    INSERT INTO tbl_status (StatusName)
    SELECT v FROM (VALUES {_STATUS_SEED_VALUES}) t(v)
    WHERE NOT EXISTS (SELECT 1 FROM tbl_status s WHERE s.StatusName = t.v)
    """,
    # Status names are always upper case (normalise any legacy mixed-case row).
    "UPDATE dbo.tbl_status SET StatusName = UPPER(StatusName) "
    "WHERE StatusName COLLATE Latin1_General_BIN <> UPPER(StatusName)",
    # DisplayOrder decouples the Dashboard's "Status breakdown" bar order
    # (and anywhere else that wants a logical, not historical, order) from
    # StatusId - StatusId is an IDENTITY, permanently fixed to whenever a
    # status was first seeded on THIS database, so a status added later
    # can never sort between two earlier ones by StatusId alone, no matter
    # where it sits in STATUS_VALUES. Re-synced from STATUS_VALUES' own
    # order on every startup, so re-ordering that Python list is always
    # enough going forward - no StatusId renumbering, ever.
    "IF COL_LENGTH('dbo.tbl_status', 'DisplayOrder') IS NULL "
    "ALTER TABLE dbo.tbl_status ADD DisplayOrder INT NULL",
    f"""
    UPDATE s SET s.DisplayOrder = v.ord
    FROM dbo.tbl_status s
    JOIN (VALUES {_STATUS_DISPLAY_ORDER_VALUES}) v(name, ord) ON v.name = s.StatusName
    """,
    # ---- Invoice type (PART / SERVICE) — needed for the tracker FK --------
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_InvoiceType')
    CREATE TABLE tbl_InvoiceType (
        InvoiceTypeId   INT IDENTITY(1,1) PRIMARY KEY,
        InvoiceTypeName NVARCHAR(20) NOT NULL UNIQUE
    )
    """,
    f"""
    INSERT INTO tbl_InvoiceType (InvoiceTypeName)
    SELECT v FROM (VALUES {_INVOICE_TYPE_SEED_VALUES}) t(v)
    WHERE NOT EXISTS (SELECT 1 FROM tbl_InvoiceType i WHERE i.InvoiceTypeName = t.v)
    """,
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_Purchase_Header')
    CREATE TABLE tbl_Purchase_Header (
        Id        INT IDENTITY(1,1) PRIMARY KEY,
        CreatedAt DATETIME NOT NULL DEFAULT GETDATE()
    )
    """,
    # InvoiceNo must exist before usp_GetProcessedInvoices is (re)created
    # below — it references the column directly (not dynamic SQL), and SQL
    # Server only defers name resolution for objects that don't exist yet,
    # not for missing columns on a table that already exists. Without this,
    # CREATE PROCEDURE fails to compile on a genuinely fresh database (this
    # never surfaced before because every database this ran against already
    # had real invoices processed, which self-heals the column — see
    # save_grouped/_ensure_table).
    "IF COL_LENGTH('dbo.tbl_Purchase_Header','InvoiceNo') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Header ADD InvoiceNo NVARCHAR(200) NULL",
    # ---- Retire the old table names (were empty; renamed) ----------------
    "IF OBJECT_ID('dbo.tbl_purchaseTracker') IS NOT NULL DROP TABLE dbo.tbl_purchaseTracker",
    "IF OBJECT_ID('dbo.tbl_inputFileLog') IS NOT NULL DROP TABLE dbo.tbl_inputFileLog",
    # ---- Input-file upload log (who copied files in File Explorer) -------
    # One row per uploaded file. The uploader becomes the purchase tracker's
    # InitiatedBy; once the file is processed into a header, the log row is
    # linked to that header (Purchase_Header_ID) and stamped with its
    # Vendor Invoice No.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_InputFile_Log')
    CREATE TABLE tbl_InputFile_Log (
        Id                  INT IDENTITY(1,1) PRIMARY KEY,
        FileName            NVARCHAR(400) NOT NULL,
        RelPath             NVARCHAR(1000) NULL,
        InitiatedByID       INT NULL,
        InitiatedDatetime   DATETIME NOT NULL DEFAULT GETDATE(),
        [Vendor Invoice No.] NVARCHAR(200) NULL,
        Purchase_Header_ID   INT NULL
            CONSTRAINT FK_InputFile_Log_Header REFERENCES tbl_Purchase_Header(Id),
        -- Not FK-constrained: StatusID holds tbl_status ids for normal states
        -- and the sentinel 0 = "reset" (moved to New_Format, re-uploadable).
        StatusID            INT NULL
    )
    """,
    # ---- Purchase tracker (lifecycle per purchase header) ----------------
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_Purchase_Tracker')
    CREATE TABLE tbl_Purchase_Tracker (
        Id                   INT IDENTITY(1,1) PRIMARY KEY,
        Purchase_Header_ID    INT NOT NULL
            CONSTRAINT FK_Purchase_Tracker_Header REFERENCES tbl_Purchase_Header(Id),
        InitiatedByID        INT NULL,
        InitiatedDatetime    DATETIME NULL,
        StartedByID          INT NULL,
        StartedDatetime      DATETIME NULL,
        BatchName            NVARCHAR(200) NULL,  -- the run's batch (moved off header)
        StatusID             INT NULL
            CONSTRAINT FK_Purchase_Tracker_Status REFERENCES tbl_status(StatusId),
        IsActive             BIT NOT NULL DEFAULT 1,
        SyncedByID           INT NULL,          -- who triggered the API sync (always 1)
        SyncedDatetime       DATETIME NULL,     -- when the Service First API was called
        BuyerOrderNo         NVARCHAR(200) NULL, -- PO, used to re-sync pending records
        SourceJson           NVARCHAR(1000) NULL, -- extracted JSON path, reloaded on re-sync
        IsSynced             BIT NULL,           -- part received in SF (1) or not (0)
        FileName             NVARCHAR(400) NULL,  -- source PDF file name
        TemplateFormat       NVARCHAR(100) NULL,  -- matched format / template name
        PageStart            INT NULL,  -- 1-based inclusive range of the source
        PageEnd              INT NULL,  -- PDF's own pages this invoice came from
        InvoiceTypeID        INT NULL
            CONSTRAINT FK_Purchase_Tracker_InvoiceType REFERENCES tbl_InvoiceType(InvoiceTypeId),
        CreatedById          INT NULL,
        CreatedDatetime      DATETIME NOT NULL DEFAULT GETDATE(),
        LastModifiedById     INT NULL,
        LastModifiedDatetime DATETIME NULL
    )
    """,
    # Add the tracker columns to a table created before they existed.
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','IsSynced') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD IsSynced BIT NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','FileName') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD FileName NVARCHAR(400) NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','TemplateFormat') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD TemplateFormat NVARCHAR(100) NULL",
    # The upload template ("PT\\EXPENSES\\Services_Chennai") each invoice came
    # from - the Dashboard's template filter (see status_counts(templates)).
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','TemplateKey') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD TemplateKey NVARCHAR(500) NULL",
    # Include / Exclude (a user can drop an invoice from the Excel export).
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','IsExcluded') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD IsExcluded BIT NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','ExcludedByID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD ExcludedByID INT NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','ExcludedDatetime') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD ExcludedDatetime DATETIME NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','PriorStatusID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD PriorStatusID INT NULL",
    # Mark as New Template / Revert (see mark_as_new_template/
    # revert_new_template) - deliberately a SEPARATE column from
    # PriorStatusID above, which belongs to the unrelated Exclude/Include
    # feature and can hold a stale value from an earlier exclude even
    # while sitting at some entirely different status - reusing it here
    # would risk reverting to the wrong status.
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','NewTemplateFromStatusID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD NewTemplateFromStatusID INT NULL",
    # Accounts can reject a LOADED invoice back to REJECTED BY ACCOUNTS with
    # a required remark - see reject_invoice().
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','RejectRemark') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD RejectRemark NVARCHAR(500) NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','RejectedByID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD RejectedByID INT NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','RejectedDatetime') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD RejectedDatetime DATETIME NULL",
    # Soft-delete a whole batch (Dashboard's per-batch trash icon / "Delete
    # All" button, Super Admin only) - marks every tracker row under that
    # BatchName rather than removing any record. usp_ListBatches excludes
    # these from the Dashboard entirely; nothing else reads IsDeleted, so a
    # deleted batch's rows stay exactly as they were for audit purposes.
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','IsDeleted') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD IsDeleted BIT NOT NULL DEFAULT 0",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','DeletedByID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD DeletedByID INT NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','DeletedDatetime') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD DeletedDatetime DATETIME NULL",
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','InvoiceTypeID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD InvoiceTypeID INT NULL "
    "CONSTRAINT FK_Purchase_Tracker_InvoiceType REFERENCES dbo.tbl_InvoiceType(InvoiceTypeId)",
    # ---- Move BatchName from the header to the tracker -------------------
    "IF COL_LENGTH('dbo.tbl_Purchase_Tracker','BatchName') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD BatchName NVARCHAR(200) NULL",
    # Backfill the tracker from any existing header BatchName, then drop the
    # header column (dynamic SQL so it compiles whether or not the column is
    # still present). Backfill must precede the drop.
    "IF COL_LENGTH('dbo.tbl_Purchase_Header','BatchName') IS NOT NULL "
    "AND COL_LENGTH('dbo.tbl_Purchase_Tracker','BatchName') IS NOT NULL "
    "EXEC('UPDATE pt SET pt.BatchName = h.BatchName "
    "FROM dbo.tbl_Purchase_Tracker pt "
    "JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID "
    "WHERE pt.BatchName IS NULL AND h.BatchName IS NOT NULL')",
    "IF COL_LENGTH('dbo.tbl_Purchase_Header','BatchName') IS NOT NULL "
    "ALTER TABLE dbo.tbl_Purchase_Header DROP COLUMN BatchName",
    # ---- Retired: Publish now stages locally, tracked in config.json's
    # publish_status instead of a per-server registration table.
    "IF OBJECT_ID('dbo.tbl_DeployServer') IS NOT NULL DROP TABLE dbo.tbl_DeployServer",
    # ---- Retired: Document No. is minted fresh at every Excel download
    # (see fetch_batch/_assign_document_numbers) - no staging column, and
    # PO_Number_Format is resolved live from the template every time
    # (see _po_number_formats_for_headers) rather than stored.
    "IF COL_LENGTH('dbo.tbl_Purchase_Header','Last_Updated_No') IS NOT NULL "
    "ALTER TABLE dbo.tbl_Purchase_Header DROP COLUMN Last_Updated_No",
    "IF COL_LENGTH('dbo.tbl_Purchase_Header','PO_Number_Format') IS NOT NULL "
    "ALTER TABLE dbo.tbl_Purchase_Header DROP COLUMN PO_Number_Format",
    # ---- Retired: Entry No. is minted fresh at every Excel download too
    # (see fetch_batch/_assign_entry_numbers) - no staging column.
    "IF COL_LENGTH('dbo.tbl_Reservation_Entry','Last_Updated_Entry_No') IS NOT NULL "
    "ALTER TABLE dbo.tbl_Reservation_Entry DROP COLUMN Last_Updated_Entry_No",
    # ---- Remembers whether a batch's Excel has ever been downloaded, for
    # the Dashboard's Batch Status column (Downloaded / Loaded / Posted /
    # Completed) - see database.mark_batch_downloaded/batch_download_info.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_BatchDownload')
    CREATE TABLE tbl_BatchDownload (
        BatchName          NVARCHAR(200) NOT NULL PRIMARY KEY,
        FirstDownloadedAt  DATETIME NOT NULL,
        LastDownloadedAt   DATETIME NOT NULL,
        DownloadCount      INT NOT NULL DEFAULT 1
    )
    """,
    # ---- Remembers whether a batch has ever had an Excluded invoice
    # Included back in - see database._batch_ever_reincluded/
    # _mark_batch_reincluded. Once marked, the batch is shown as at least
    # DOWNLOADED (not locked) even if every remaining invoice reverts to a
    # pre-Loaded status.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_BatchReIncluded')
    CREATE TABLE tbl_BatchReIncluded (
        BatchName  NVARCHAR(200) NOT NULL PRIMARY KEY,
        MarkedAt   DATETIME NOT NULL
    )
    """,
    # ---- Which menu keys each (non-Super-Admin) role can see - the "Screen
    # Access" menu's own storage. Presence of a (RoleName, MenuKey) row means
    # that role can see that menu; Super Admin/Developer are never rows here
    # - they always see every menu, unconfigurable, so a Super Admin editing
    # this table can never lock everyone (including themselves) out. Seeded
    # from _ROLE_MENU_DEFAULTS the first time it's empty - see get_role_menus.
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_RoleMenu')
    CREATE TABLE tbl_RoleMenu (
        Id       INT IDENTITY(1,1) PRIMARY KEY,
        RoleName NVARCHAR(50) NOT NULL,
        MenuKey  NVARCHAR(50) NOT NULL,
        CONSTRAINT UQ_RoleMenu UNIQUE (RoleName, MenuKey)
    )
    """,
    # ---- Vendor master (one row per NAV vendor code, kept up to date as
    # invoices are Loaded) - a reference lookup of every vendor's own
    # extracted/calculated details, most valuable for SERVICE (which has
    # no Service First vendor master to fall back on at all) but populated
    # for PART too for a single consistent source. See
    # database.upsert_vendor_master, called from advance_status() only on
    # the READY TO LOAD -> LOADED transition (not Ready to Load itself,
    # not Completed - a user could still reject a Loaded invoice back out,
    # but by "Loaded" the extracted data has already passed the mandatory-
    # field gate, so it's trustworthy enough to record for future
    # reference without waiting for Post/Complete too).
    """
    IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_Vendor_Master')
    CREATE TABLE tbl_Vendor_Master (
        Id                   INT IDENTITY(1,1) PRIMARY KEY,
        Nav_VendorCode       NVARCHAR(50) NOT NULL UNIQUE,
        Vendor_Name          NVARCHAR(400) NULL,
        Vendor_Address1      NVARCHAR(100) NULL,
        Vendor_Address2      NVARCHAR(100) NULL,
        Vendor_Pincode       NVARCHAR(20) NULL,
        Vendor_State         NVARCHAR(100) NULL,
        Vendor_State_Code    NVARCHAR(10) NULL,
        Vendor_GSTIN         NVARCHAR(20) NULL,
        GST_Vendor_Type      NVARCHAR(50) NULL,
        Pay_to_Vendor_No     NVARCHAR(50) NULL,
        Pay_to_Name          NVARCHAR(400) NULL,
        Pay_to_Address1      NVARCHAR(100) NULL,
        Pay_to_Address2      NVARCHAR(100) NULL,
        Pay_to_City          NVARCHAR(100) NULL,
        Pay_to_Post_Code     NVARCHAR(20) NULL,
        Invoice_Type         NVARCHAR(20) NULL,
        Last_Invoice_No      NVARCHAR(200) NULL,
        Last_Header_ID       INT NULL,
        FirstSeenDatetime    DATETIME NOT NULL DEFAULT GETDATE(),
        LastModifiedDatetime DATETIME NULL
    )
    """,
    # Scheduler menu (Super Admin/Admin): timed background processing runs.
    # Kind 'daily' runs at each of TimesOfDay ('["13:00"]'); 'interval' every
    # IntervalMinutes, inside WindowFrom-WindowTo when set. Weekdays
    # ('[0,1,2,3,4]', 0 = Monday) empty = every day. TemplateKeys empty = every
    # template. Soft-deleted via IsDeleted.
    """
    IF OBJECT_ID('dbo.tbl_Schedule') IS NULL
    CREATE TABLE dbo.tbl_Schedule (
        Id               INT IDENTITY(1,1) PRIMARY KEY,
        Name             NVARCHAR(200) NOT NULL,
        TemplateKeys     NVARCHAR(MAX) NULL,
        Kind             NVARCHAR(20)  NOT NULL,
        TimesOfDay       NVARCHAR(400) NULL,
        IntervalMinutes  INT NULL,
        WindowFrom       NVARCHAR(5) NULL,
        WindowTo         NVARCHAR(5) NULL,
        Weekdays         NVARCHAR(50) NULL,
        IsActive         BIT NOT NULL DEFAULT 1,
        IsDeleted        BIT NOT NULL DEFAULT 0,
        LastRunAt        DATETIME NULL,
        LastJobId        NVARCHAR(20) NULL,
        LastResult       NVARCHAR(500) NULL,
        CreatedById      INT NULL,
        CreatedDatetime  DATETIME NOT NULL DEFAULT GETDATE(),
        ModifiedById     INT NULL,
        ModifiedDatetime DATETIME NULL
    )
    """,
]

# Table-valued parameter types used by the save procedures for bulk MERGE.
_MENU_TYPE_DDL = [
    ("SheetColumnTVP",
     "CREATE TYPE dbo.SheetColumnTVP AS TABLE "
     "(SheetName NVARCHAR(150), ColumnName NVARCHAR(200), SortOrder INT)"),
    ("FieldMappingTVP",
     "CREATE TYPE dbo.FieldMappingTVP AS TABLE "
     "(SheetName NVARCHAR(150), ColumnName NVARCHAR(200), JsonField NVARCHAR(200))"),
    ("TemplateStaticTVP",
     "CREATE TYPE dbo.TemplateStaticTVP AS TABLE "
     "(SheetName NVARCHAR(150), ColumnName NVARCHAR(200), StaticValue NVARCHAR(MAX))"),
]

_MENU_PROC_DDL = [
    # ---- Create Field ----------------------------------------------------
    # Upsert the columns of each sheet present in @Rows; any active column of
    # those sheets that is no longer in @Rows is soft-deleted. Only rows whose
    # order/active flag actually changed are updated.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SaveSheetColumns
        @Rows   dbo.SheetColumnTVP READONLY,
        @UserId INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SaveSheetColumns @Rows=@SheetCols /* ('Purchase Header','InvoiceNo',1) */, @UserId=7
        MERGE dbo.tbl_SheetColumn AS t
        USING @Rows AS s
            ON t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
        WHEN MATCHED AND (t.SortOrder <> s.SortOrder OR t.IsActive = 0) THEN
            UPDATE SET t.SortOrder = s.SortOrder, t.IsActive = 1,
                       t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
        WHEN NOT MATCHED BY TARGET THEN
            INSERT (SheetName, ColumnName, SortOrder, CreatedById, CreatedDatetime, IsActive)
            VALUES (s.SheetName, s.ColumnName, s.SortOrder, @UserId, GETDATE(), 1)
        WHEN NOT MATCHED BY SOURCE
             AND t.SheetName IN (SELECT DISTINCT SheetName FROM @Rows)
             AND t.IsActive = 1 THEN
            UPDATE SET t.IsActive = 0,
                       t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE();
    END
    """,
    # ---- Field Mapping ---------------------------------------------------
    # A blank/NULL JsonField means "unmapped" -> soft-delete the row if it
    # exists, insert nothing otherwise. Non-blank values are upserted.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SaveFieldMapping
        @Rows   dbo.FieldMappingTVP READONLY,
        @UserId INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SaveFieldMapping @Rows=@FieldMap /* ('Purchase Header','InvoiceNo','invoice_no') */, @UserId=7
        -- SQL Server allows only one WHEN MATCHED ... UPDATE, so a single
        -- clause handles both cases via CASE: a blank incoming value
        -- deactivates the row; a non-blank value (re)activates + updates it.
        MERGE dbo.tbl_FieldMapping AS t
        USING @Rows AS s
            ON t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
        WHEN MATCHED AND (
                 (NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL AND t.IsActive = 1)
              OR (NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NOT NULL
                    AND (ISNULL(t.JsonField, '') <> s.JsonField OR t.IsActive = 0))
             ) THEN
            UPDATE SET
                t.JsonField = CASE
                    WHEN NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL THEN t.JsonField
                    ELSE s.JsonField END,
                t.IsActive = CASE
                    WHEN NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NULL THEN 0
                    ELSE 1 END,
                t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
        WHEN NOT MATCHED BY TARGET
             AND NULLIF(LTRIM(RTRIM(s.JsonField)), '') IS NOT NULL THEN
            INSERT (SheetName, ColumnName, JsonField, CreatedById, CreatedDatetime, IsActive)
            VALUES (s.SheetName, s.ColumnName, s.JsonField, @UserId, GETDATE(), 1);
    END
    """,
    # ---- Template (header + static values) -------------------------------
    # Upsert the header, then MERGE its static values: insert new, update
    # changed, soft-delete any active value no longer supplied.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SaveTemplate
        @Entity         NVARCHAR(20),
        @Name           NVARCHAR(400),
        @TemplateKey    NVARCHAR(500),
        @PONumberFormat NVARCHAR(100) = NULL,
        @Static         dbo.TemplateStaticTVP READONLY,
        @UserId         INT = NULL,
        @InvoiceType    NVARCHAR(20) = NULL,
        @OldTemplateKey NVARCHAR(500) = NULL,
        @AllowScannedPdfs BIT = 0,
        @GstUnregistered BIT = 0
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SaveTemplate @Entity='SPR', @Name='Bosch', @TemplateKey='SPR\PART\Bosch', @PONumberFormat='SPRPUR/2026/', @Static=@StaticVals, @UserId=7, @InvoiceType='PART'
        -- Renaming a template (Template Edit screen's Template name field)
        -- passes @OldTemplateKey = the key being edited, @TemplateKey = the
        -- new one - looked up by the OLD key so the SAME row (and its
        -- already-associated tbl_TemplateStaticValue rows, FK'd by
        -- TemplateId, not by key) gets its Name/TemplateKey updated in
        -- place, rather than this becoming a brand new template that
        -- leaves the old one behind. A plain (non-rename) save always
        -- passes @OldTemplateKey = NULL, so COALESCE just falls back to
        -- the unchanged @TemplateKey lookup.
        DECLARE @TemplateId INT;
        SELECT @TemplateId = Id FROM dbo.tbl_Template
         WHERE TemplateKey = COALESCE(@OldTemplateKey, @TemplateKey);

        IF @TemplateId IS NULL
        BEGIN
            INSERT INTO dbo.tbl_Template
                (Entity, Name, TemplateKey, PONumberFormat, InvoiceType, CreatedById, CreatedDatetime, IsActive, AllowScannedPdfs, GstUnregistered)
            VALUES (@Entity, @Name, @TemplateKey, @PONumberFormat, @InvoiceType, @UserId, GETDATE(), 1, @AllowScannedPdfs, @GstUnregistered);
            SET @TemplateId = SCOPE_IDENTITY();
        END
        ELSE
        BEGIN
            UPDATE dbo.tbl_Template
               SET Entity = @Entity, Name = @Name, TemplateKey = @TemplateKey, PONumberFormat = @PONumberFormat,
                   InvoiceType = @InvoiceType, AllowScannedPdfs = @AllowScannedPdfs,
                   GstUnregistered = @GstUnregistered,
                   IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
             WHERE Id = @TemplateId;
        END

        MERGE dbo.tbl_TemplateStaticValue AS t
        USING (SELECT SheetName, ColumnName, StaticValue FROM @Static) AS s
            ON t.TemplateId = @TemplateId
           AND t.SheetName = s.SheetName AND t.ColumnName = s.ColumnName
        WHEN MATCHED AND (ISNULL(t.StaticValue, '') <> ISNULL(s.StaticValue, '')
                          OR t.IsActive = 0) THEN
            UPDATE SET t.StaticValue = s.StaticValue, t.IsActive = 1,
                       t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE()
        WHEN NOT MATCHED BY TARGET THEN
            INSERT (TemplateId, SheetName, ColumnName, StaticValue, CreatedById, CreatedDatetime, IsActive)
            VALUES (@TemplateId, s.SheetName, s.ColumnName, s.StaticValue, @UserId, GETDATE(), 1)
        WHEN NOT MATCHED BY SOURCE
             AND t.TemplateId = @TemplateId AND t.IsActive = 1 THEN
            UPDATE SET t.IsActive = 0,
                       t.ModifiedById = @UserId, t.ModifiedDatetime = GETDATE();

        SELECT @TemplateId AS TemplateId;
    END
    """,
    # ---- Template soft-delete -------------------------------------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_DeleteTemplate
        @TemplateKey NVARCHAR(500),
        @UserId      INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_DeleteTemplate @TemplateKey='SPR\Bosch', @UserId=7
        DECLARE @TemplateId INT;
        SELECT @TemplateId = Id FROM dbo.tbl_Template
         WHERE TemplateKey = @TemplateKey AND IsActive = 1;

        IF @TemplateId IS NULL
        BEGIN
            SELECT 0 AS Deleted;
            RETURN;
        END

        UPDATE dbo.tbl_Template
           SET IsActive = 0, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
         WHERE Id = @TemplateId;
        UPDATE dbo.tbl_TemplateStaticValue
           SET IsActive = 0, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
         WHERE TemplateId = @TemplateId AND IsActive = 1;

        SELECT 1 AS Deleted;
    END
    """,
    # ---- Template reactivate (undo of the soft-delete above) -------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ActivateTemplate
        @TemplateKey NVARCHAR(500),
        @UserId      INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ActivateTemplate @TemplateKey='SPR\Bosch', @UserId=7
        DECLARE @TemplateId INT;
        SELECT @TemplateId = Id FROM dbo.tbl_Template
         WHERE TemplateKey = @TemplateKey AND IsActive = 0;

        IF @TemplateId IS NULL
        BEGIN
            SELECT 0 AS Activated;
            RETURN;
        END

        UPDATE dbo.tbl_Template
           SET IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
         WHERE Id = @TemplateId;
        -- Restores every static value the template had at the moment it was
        -- deactivated (usp_DeleteTemplate turns the whole set off together) -
        -- not a per-field undo, just the mirror image of that same delete.
        UPDATE dbo.tbl_TemplateStaticValue
           SET IsActive = 1, ModifiedById = @UserId, ModifiedDatetime = GETDATE()
         WHERE TemplateId = @TemplateId AND IsActive = 0;

        SELECT 1 AS Activated;
    END
    """,
    # ---- Batch soft-delete (Dashboard, Super Admin only) -----------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SoftDeleteBatch
        @BatchName NVARCHAR(200),
        @UserId    INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SoftDeleteBatch @BatchName='PIIPS_Batch_20260722_101500', @UserId=7
        UPDATE dbo.tbl_Purchase_Tracker
           SET IsDeleted = 1, DeletedByID = @UserId, DeletedDatetime = GETDATE(),
               LastModifiedById = @UserId, LastModifiedDatetime = GETDATE()
         WHERE BatchName = @BatchName AND ISNULL(IsDeleted, 0) = 0;

        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SoftDeleteAllBatches
        @UserId INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SoftDeleteAllBatches @UserId=7
        UPDATE dbo.tbl_Purchase_Tracker
           SET IsDeleted = 1, DeletedByID = @UserId, DeletedDatetime = GETDATE(),
               LastModifiedById = @UserId, LastModifiedDatetime = GETDATE()
         WHERE BatchName IS NOT NULL AND ISNULL(IsDeleted, 0) = 0;

        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    # ---- Dashboard / invoice processing: bulk insert -------------------
    # All Header/Line/Reservation rows for a batch arrive as JSON and are
    # inserted set-based (no row-by-row loop). Because the target tables
    # have user-defined columns (Create Field), the column list is supplied
    # per call and the INSERTs are built with dynamic SQL over OPENJSON.
    # The header MERGE captures each new Id into #hmap keyed by the source
    # group index (_gid); lines/reservations join #hmap to set the FK.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SaveInvoiceBatch
        @HeaderCols      NVARCHAR(MAX),
        @LineCols        NVARCHAR(MAX),
        @ResCols         NVARCHAR(MAX),
        @Headers         NVARCHAR(MAX),
        @Lines           NVARCHAR(MAX),
        @Reservations    NVARCHAR(MAX),
        @StartedByID     INT = NULL,
        @StartedDatetime DATETIME2 = NULL,
        @StatusName      NVARCHAR(150) = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SaveInvoiceBatch @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]', @Headers='[{"InvoiceNo":"INV-001","_gid":0}]', @Lines='[{"Description":"Oil Filter","_gid":0}]', @Reservations='[]', @StartedByID=7, @StartedDatetime='2026-07-22T10:15:00', @StatusName='EXTRACTED'

        -- [No.]/[Document No.]/[Source ID]/[Entry No.] are all deliberately
        -- left blank at save time - a real, unique Document No./Entry No.
        -- is only minted at Excel-download time (see database.fetch_batch/
        -- _assign_document_numbers/_assign_entry_numbers), resolving
        -- PO_Number_Format live from the template rather than storing it
        -- on the header at all.

        DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX), @with NVARCHAR(MAX);

        CREATE TABLE #hmap (_gid INT PRIMARY KEY, HeaderId INT);

        -- Purchase Header: insert all, capture (source _gid -> new Id).
        SELECT
            @cols = STRING_AGG(QUOTENAME([value]), N', '),
            @with = STRING_AGG(
                QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
                -- Only escape the double-quote that would terminate the
                -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
                -- used here before, but it also escapes '/' to '\/' (valid
                -- JSON) — and OPENJSON's path parser does NOT unescape that
                -- back to '/' when matching, so ANY column name containing
                -- a slash (e.g. "Ship-to Country/Region Code",
                -- "HSN/SAC Code") silently came back NULL on every insert.
                QUOTENAME(N'$."' + REPLACE([value], '"', '\"') + N'"', N''''),
                N', ')
        FROM OPENJSON(@HeaderCols);

        IF @cols IS NOT NULL
        BEGIN
            SET @sql = N'
            MERGE dbo.tbl_Purchase_Header AS t
            USING (SELECT [_gid], ' + @cols + N'
                   FROM OPENJSON(@Headers)
                   WITH ([_gid] INT ''$._gid'', ' + @with + N')) AS s
            ON 1 = 0
            WHEN NOT MATCHED THEN
                INSERT (' + @cols + N') VALUES (' + @cols + N')
            OUTPUT s.[_gid], inserted.Id INTO #hmap(_gid, HeaderId);';
            EXEC sp_executesql @sql, N'@Headers NVARCHAR(MAX)', @Headers = @Headers;
        END

        -- Purchase tracker: one row per new header (1:1). InitiatedBy/At come
        -- from each header's source file; the status name and IsActive are
        -- per-invoice (carried in the JSON as _StatusName / _IsActive) so the
        -- Service First outcome can flag each invoice independently.
        -- LastModifiedDatetime is stamped here too (same as CreatedDatetime)
        -- rather than left NULL until some later action touches the row -
        -- usp_ExpireStaleUnresolved measures "how long has this sat
        -- unresolved" off it, and a row nobody has ever touched needs a
        -- real starting timestamp to age from.
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL
        BEGIN
            INSERT INTO dbo.tbl_Purchase_Tracker
                (Purchase_Header_ID, InitiatedByID, InitiatedDatetime,
                 StartedByID, StartedDatetime, BatchName, StatusID, IsActive,
                 SyncedByID, SyncedDatetime, IsSynced, FileName, TemplateFormat, TemplateKey,
                 InvoiceTypeID, BuyerOrderNo, SourceJson, PageStart, PageEnd,
                 CreatedById, CreatedDatetime, LastModifiedById, LastModifiedDatetime)
            SELECT m.HeaderId, s._InitById, s._InitAt,
                   @StartedByID, @StartedDatetime, s._BatchName,
                   st.StatusId, ISNULL(s._IsActive, 1),
                   CASE WHEN ISNULL(s._Synced, 0) = 1 THEN 1 ELSE NULL END,
                   CASE WHEN ISNULL(s._Synced, 0) = 1 THEN GETDATE() ELSE NULL END,
                   ISNULL(s._Synced, 0),
                   s._FileName, s._Format, s._TemplateKey,
                   it.InvoiceTypeId, s._BuyerOrderNo, s._SourceJson, s._PageStart, s._PageEnd,
                   @StartedByID, GETDATE(), @StartedByID, GETDATE()
            FROM OPENJSON(@Headers)
                 WITH ([_gid] INT '$._gid',
                       [_InitById] INT '$._InitById',
                       [_InitAt] DATETIME2 '$._InitAt',
                       [_BatchName] NVARCHAR(200) '$._BatchName',
                       [_StatusName] NVARCHAR(150) '$._StatusName',
                       [_IsActive] BIT '$._IsActive',
                       [_Synced] BIT '$._Synced',
                       [_FileName] NVARCHAR(400) '$._FileName',
                       [_Format] NVARCHAR(100) '$._Format',
                       [_TemplateKey] NVARCHAR(500) '$._TemplateKey',
                       [_InvoiceType] NVARCHAR(20) '$._InvoiceType',
                       [_BuyerOrderNo] NVARCHAR(200) '$._BuyerOrderNo',
                       [_SourceJson] NVARCHAR(1000) '$._SourceJson',
                       [_PageStart] INT '$._PageStart',
                       [_PageEnd] INT '$._PageEnd') s
            JOIN #hmap m ON m._gid = s.[_gid]
            LEFT JOIN dbo.tbl_status st
                   ON st.StatusName = ISNULL(s._StatusName, @StatusName)
            LEFT JOIN dbo.tbl_InvoiceType it
                   ON it.InvoiceTypeName = s._InvoiceType;
        END

        -- Link each input-file log row to the header it produced, stamping
        -- the Purchase_Header_ID (relationship) and its Vendor Invoice No.
        IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NOT NULL
        BEGIN
            UPDATE l
               SET l.Purchase_Header_ID = m.HeaderId,
                   l.[Vendor Invoice No.] = s.InvoiceNo
            FROM dbo.tbl_InputFile_Log l
            JOIN OPENJSON(@Headers)
                 WITH ([_gid] INT '$._gid',
                       [_rel] NVARCHAR(1000) '$._rel',
                       [InvoiceNo] NVARCHAR(200) '$.InvoiceNo') s
                 ON l.RelPath = s.[_rel]
            JOIN #hmap m ON m._gid = s.[_gid];
        END

        -- Purchase Line: insert with resolved Purchase_Header_ID.
        SELECT
            @cols = STRING_AGG(QUOTENAME([value]), N', '),
            @with = STRING_AGG(
                QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
                -- Only escape the double-quote that would terminate the
                -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
                -- used here before, but it also escapes '/' to '\/' (valid
                -- JSON) — and OPENJSON's path parser does NOT unescape that
                -- back to '/' when matching, so ANY column name containing
                -- a slash (e.g. "Ship-to Country/Region Code",
                -- "HSN/SAC Code") silently came back NULL on every insert.
                QUOTENAME(N'$."' + REPLACE([value], '"', '\"') + N'"', N''''),
                N', ')
        FROM OPENJSON(@LineCols);

        IF @cols IS NOT NULL
        BEGIN
            SET @sql = N'
            INSERT INTO dbo.tbl_Purchase_Line (' + @cols + N', [Purchase_Header_ID])
            SELECT ' + @cols + N', m.HeaderId
            FROM OPENJSON(@Lines)
                 WITH ([_gid] INT ''$._gid'', ' + @with + N') AS s
            JOIN #hmap m ON m._gid = s.[_gid];';
            EXEC sp_executesql @sql, N'@Lines NVARCHAR(MAX)', @Lines = @Lines;
        END

        -- Reservation Entry: insert with resolved Purchase_Header_ID.
        SELECT
            @cols = STRING_AGG(QUOTENAME([value]), N', '),
            @with = STRING_AGG(
                QUOTENAME([value]) + N' NVARCHAR(MAX) ' +
                -- Only escape the double-quote that would terminate the
                -- path's quoted key segment. STRING_ESCAPE(..., 'json') was
                -- used here before, but it also escapes '/' to '\/' (valid
                -- JSON) — and OPENJSON's path parser does NOT unescape that
                -- back to '/' when matching, so ANY column name containing
                -- a slash (e.g. "Ship-to Country/Region Code",
                -- "HSN/SAC Code") silently came back NULL on every insert.
                QUOTENAME(N'$."' + REPLACE([value], '"', '\"') + N'"', N''''),
                N', ')
        FROM OPENJSON(@ResCols);

        IF @cols IS NOT NULL
        BEGIN
            SET @sql = N'
            INSERT INTO dbo.tbl_Reservation_Entry (' + @cols + N', [Purchase_Header_ID])
            SELECT ' + @cols + N', m.HeaderId
            FROM OPENJSON(@Reservations)
                 WITH ([_gid] INT ''$._gid'', ' + @with + N') AS s
            JOIN #hmap m ON m._gid = s.[_gid];';
            EXEC sp_executesql @sql, N'@Reservations NVARCHAR(MAX)', @Reservations = @Reservations;
        END

        DROP TABLE #hmap;
    END
    """,
    # ---- Expire stale unresolved rows (each Start) -------------------------
    # A Data Mismatch/Excluded/New Template/Buyer Order No Doesn't Exist
    # invoice nobody has resolved (re-uploaded/fixed, re-included,
    # retrained, given a manual PO) within STALE_STATUS_
    # EXPIRY_DAYS is parked permanently as Manually Updated - it stops
    # counting toward batch status (_BATCH_IGNORED_STATUSES) and, since
    # Manually Updated is deliberately never added to
    # _REPROCESSABLE_STATUSES, a later re-upload of the same invoice now
    # falls through to DUPLICATE instead of merging in place (Excluded's
    # own IsExcluded/PriorStatusID columns are left as-is when this fires -
    # the frontend only offers Include/re-inclusion while the tracker's
    # CURRENT status is literally "EXCLUDED", so once StatusID moves off
    # of it that option is already gone). Age is measured off
    # LastModifiedDatetime (stamped at insert - see usp_SaveInvoiceBatch -
    # and refreshed by any later touch, e.g. reprocess_reworkable_header or
    # set_excluded), COALESCEd onto CreatedDatetime only as a safety net
    # for rows saved before that stamp-at-insert fix shipped. An Unsupported
    # invoice has a row only when it was read but has no vendor code; a file
    # that could not be read at all has none and is swept separately by
    # filesystem age (config_store.expire_stale_files).
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ExpireStaleUnresolved
        @Days INT
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ExpireStaleUnresolved @Days=10
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
        BEGIN
            SELECT CAST(NULL AS NVARCHAR(400)) AS FileName WHERE 1 = 0;
            RETURN;
        END
        DECLARE @StaleIds TABLE (StatusId INT);
        INSERT INTO @StaleIds
        SELECT StatusId FROM dbo.tbl_status
         WHERE StatusName IN ('DATA MISMATCH', 'EXCLUDED', 'NEW TEMPLATE', 'UNSUPPORTED',
                               'BUYER ORDER NO DOESN''T EXIST',
                               'NAV VENDOR CODE DOESN''T EXIST');
        DECLARE @ManuallyUpdatedId INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'MANUALLY UPDATED');
        IF NOT EXISTS (SELECT 1 FROM @StaleIds) OR @ManuallyUpdatedId IS NULL
        BEGIN
            SELECT CAST(NULL AS NVARCHAR(400)) AS FileName WHERE 1 = 0;
            RETURN;
        END

        -- FileName of every row this expires, so the caller can also move
        -- each PDF into the Manually Updated folder (this UPDATE only ever
        -- touches the DB row - a PDF from an EARLIER run isn't part of the
        -- current job's file list, so nothing else would move it).
        DECLARE @Expired TABLE (FileName NVARCHAR(400));

        UPDATE dbo.tbl_Purchase_Tracker
           SET StatusID = @ManuallyUpdatedId,
               IsActive = 0,
               LastModifiedDatetime = GETDATE()
        OUTPUT inserted.FileName INTO @Expired
         WHERE StatusID IN (SELECT StatusId FROM @StaleIds)
           AND COALESCE(LastModifiedDatetime, CreatedDatetime) <= DATEADD(day, -@Days, GETDATE());

        SELECT FileName FROM @Expired;
    END
    """,
    # ---- Re-sync pending reservations (each Start) -----------------------
    # Records still "pending in SF" (no reservation received yet) that should
    # be re-attempted against the API on the next Start.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetPendingSync
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetPendingSync
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS INT) AS HeaderId,
                         CAST(NULL AS NVARCHAR(200)) AS BuyerOrderNo,
                         CAST(NULL AS NVARCHAR(1000)) AS SourceJson;
            RETURN;
        END
        SELECT pt.Purchase_Header_ID, pt.BuyerOrderNo, pt.SourceJson
        FROM dbo.tbl_Purchase_Tracker pt
        JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        WHERE s.StatusName = 'PENDING IN SF';
    END
    """,
    # Replace one header's reservation rows and update its tracker verdict
    # (used when a pending record's part is now available in Service First).
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ReplaceReservation
        @HeaderId   INT,
        @Cols       NVARCHAR(MAX),   -- JSON array of reservation column names
        @Rows       NVARCHAR(MAX),   -- JSON array of {col: value}
        @StatusName NVARCHAR(150),
        @IsActive   BIT,
        @SyncedById INT,
        @BatchName  NVARCHAR(300) = NULL   -- pass the CURRENT run's batch to
                                            -- move a promoted record into it
                                            -- (resync_pending); NULL (the
                                            -- default) leaves BatchName as-is
                                            -- for callers outside a Start run
                                            -- (e.g. apply_manual_buyer_order)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ReplaceReservation @HeaderId=42, @Cols='["Serial No.","Nav_Item_No"]', @Rows='[{"Serial No.":"SN123","Nav_Item_No":"ITM-1001"}]', @StatusName='READY TO LOAD', @IsActive=1, @SyncedById=1, @BatchName='PIIPS_Batch_20260902_120000'

        IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NOT NULL
            DELETE FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID = @HeaderId;

        -- Internal var names avoid colliding (case-insensitively) with the
        -- @Cols / @Rows parameters.
        DECLARE @collist NVARCHAR(MAX), @withdef NVARCHAR(MAX), @sql NVARCHAR(MAX);
        SELECT @collist = STRING_AGG(QUOTENAME(c.name), N', '),
               @withdef = STRING_AGG(
                   QUOTENAME(c.name) + N' NVARCHAR(MAX) ' +
                   QUOTENAME(N'$."' + STRING_ESCAPE(c.name, 'json') + N'"', N''''),
                   N', ')
        FROM OPENJSON(@Cols) j
        JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                           AND c.name = j.value;

        IF @collist IS NOT NULL AND OBJECT_ID('dbo.tbl_Reservation_Entry') IS NOT NULL
        BEGIN
            SET @sql = N'INSERT INTO dbo.tbl_Reservation_Entry (' + @collist + N', [Purchase_Header_ID])
                         SELECT ' + @collist + N', @hid
                         FROM OPENJSON(@Rows) WITH (' + @withdef + N') s';
            EXEC sp_executesql @sql, N'@Rows NVARCHAR(MAX), @hid INT',
                               @Rows = @Rows, @hid = @HeaderId;
        END

        UPDATE dbo.tbl_Purchase_Tracker
           SET StatusID = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = @StatusName),
               IsActive = @IsActive,
               SyncedByID = @SyncedById,
               SyncedDatetime = GETDATE(),
               LastModifiedById = @SyncedById,
               LastModifiedDatetime = GETDATE(),
               BatchName = ISNULL(@BatchName, BatchName)
         WHERE Purchase_Header_ID = @HeaderId;
    END
    """,
    # ---- Dashboard: count of purchase headers by status -----------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_StatusCounts
        @Templates NVARCHAR(MAX) = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_StatusCounts
        --         EXEC dbo.usp_StatusCounts @Templates='["PT\\EXPENSES\\Services_Chennai"]'
        -- @Templates: the Dashboard's chosen templates (NULL = all).
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS INT) AS StatusId,
                         CAST(NULL AS NVARCHAR(150)) AS StatusName,
                         CAST(0 AS INT) AS Cnt;
            RETURN;
        END
        -- Every status appears, even with a 0 count (for the bar chart).
        -- Ordered by DisplayOrder (a logical order re-synced from
        -- STATUS_VALUES on every startup - see its own DDL comment), not
        -- StatusId (an IDENTITY frozen at whenever each status was first
        -- seeded, so a status added later can never sort where it
        -- logically belongs by StatusId alone).
        -- NOLOCK: pure display (Dashboard tiles), never gates a write decision.
        SELECT s.StatusId, s.StatusName, COUNT(pt.Id) AS Cnt
        FROM dbo.tbl_status s WITH (NOLOCK)
        LEFT JOIN dbo.tbl_Purchase_Tracker pt WITH (NOLOCK)
               ON pt.StatusID = s.StatusId AND ISNULL(pt.IsDeleted, 0) = 0
              AND (@Templates IS NULL
                   OR pt.TemplateKey IN (SELECT [value] FROM OPENJSON(@Templates)))
        GROUP BY s.StatusId, s.StatusName, s.DisplayOrder
        ORDER BY ISNULL(s.DisplayOrder, s.StatusId);
    END
    """,
    # ---- User Management -------------------------------------------------
    # Password hashing stays in Python (stdlib PBKDF2); the procedures only
    # persist the already-hashed value. Users are soft-deleted via IsActive
    # (usp_SetUserActive), never physically removed.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_CreateUser
        @UserName          NVARCHAR(100),
        @UserTypeID        INT,
        @PasswordHash      NVARCHAR(256),
        @Email             NVARCHAR(200) = NULL,
        @CreatedById       INT = NULL,
        @MustChangePassword BIT = 1,
        @FullName          NVARCHAR(200) = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_CreateUser @UserName='jsmith', @UserTypeID=1, @PasswordHash='pbkdf2_sha256$100000$abcd$ef01', @Email='jsmith@precisionit.co.in', @CreatedById=7
        -- @MustChangePassword defaults to 1 (the normal auto-generated-
        -- and-emailed-temp-password flow) - a Viewer account, whose
        -- password a Super Admin assigns directly as a persistent
        -- credential rather than a temp one, passes 0.
        -- @FullName is purely informational (not used for login/display
        -- elsewhere yet) and optional - a user created before this field
        -- existed, or without one entered, just has it NULL.
        IF EXISTS (SELECT 1 FROM dbo.tbl_user WHERE UserName = @UserName)
        BEGIN
            SELECT -1 AS Status;   -- already exists
            RETURN;
        END
        INSERT INTO dbo.tbl_user
            (UserName, UserTypeID, Password, Email, MustChangePassword, IsActive, CreatedById, CreatedDatetime, FullName)
        VALUES (@UserName, @UserTypeID, @PasswordHash, @Email, @MustChangePassword, 1, @CreatedById, GETDATE(), @FullName);
        SELECT 0 AS Status;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ResetPassword
        @UserName     NVARCHAR(100),
        @PasswordHash NVARCHAR(256),
        @ForceChange  BIT = 0,
        @ModifiedById INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ResetPassword @UserName='jsmith', @PasswordHash='pbkdf2_sha256$100000$abcd$ef01', @ForceChange=1, @ModifiedById=7
        UPDATE dbo.tbl_user
           SET Password = @PasswordHash,
               MustChangePassword = @ForceChange,
               LastModifiedById = @ModifiedById,
               LastModifiedDatetime = GETDATE()
         WHERE UserName = @UserName;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SetUserActive
        @UserId       INT,
        @IsActive     BIT,
        @ModifiedById INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SetUserActive @UserId=12, @IsActive=0, @ModifiedById=7
        UPDATE dbo.tbl_user
           SET IsActive = @IsActive,
               LastModifiedById = @ModifiedById,
               LastModifiedDatetime = GETDATE()
         WHERE UserId = @UserId;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SetUserType
        @UserId       INT,
        @UserTypeID   INT,
        @ModifiedById INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SetUserType @UserId=12, @UserTypeID=1, @ModifiedById=7
        UPDATE dbo.tbl_user
           SET UserTypeID = @UserTypeID,
               LastModifiedById = @ModifiedById,
               LastModifiedDatetime = GETDATE()
         WHERE UserId = @UserId;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_UpdateUser
        @UserId       INT,
        @FullName     NVARCHAR(200) = NULL,
        @Email        NVARCHAR(200) = NULL,
        @UserTypeID   INT,
        @PasswordHash NVARCHAR(256) = NULL,
        @ForceChange  BIT = 1,
        @ModifiedById INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_UpdateUser @UserId=12, @FullName='J Smith', @Email='jsmith@precisionit.co.in', @UserTypeID=1, @ModifiedById=7
        -- @PasswordHash NULL keeps the current password (and its
        -- MustChangePassword flag). UserName is the login id: never changed.
        UPDATE dbo.tbl_user
           SET FullName = @FullName,
               Email = @Email,
               UserTypeID = @UserTypeID,
               Password = ISNULL(@PasswordHash, Password),
               MustChangePassword = CASE WHEN @PasswordHash IS NULL THEN MustChangePassword ELSE @ForceChange END,
               LastModifiedById = @ModifiedById,
               LastModifiedDatetime = GETDATE()
         WHERE UserId = @UserId;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    # ---- Mail server settings ---------------------------------------------
    # Single-row table (SettingID, UserName, EmailID, Password, SMTPHost,
    # SMTPPort). Password is stored DPAPI-encrypted (secret_store) - these
    # procedures only move the already-encrypted string, never touch it.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetMailSettings
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetMailSettings
        IF OBJECT_ID('dbo.tbl_MailSettings') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS INT) AS SettingID,
                         CAST(NULL AS NVARCHAR(100)) AS UserName,
                         CAST(NULL AS NVARCHAR(200)) AS EmailID,
                         CAST(NULL AS NVARCHAR(500)) AS Password,
                         CAST(NULL AS NVARCHAR(200)) AS SMTPHost,
                         CAST(NULL AS INT) AS SMTPPort;
            RETURN;
        END
        SELECT TOP 1 SettingID, UserName, EmailID, Password, SMTPHost, SMTPPort
        FROM dbo.tbl_MailSettings
        ORDER BY SettingID;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_SaveMailSettings
        @SettingID     INT,
        @UserName      NVARCHAR(100),
        @EmailID       NVARCHAR(200),
        @PasswordEnc   NVARCHAR(500),
        @SMTPHost      NVARCHAR(200),
        @SMTPPort      INT
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_SaveMailSettings @SettingID=31, @UserName='SF APP', @EmailID='sfapp@precisionit.co.in', @PasswordEnc='enc:dpapi:...', @SMTPHost='mail.precisionit.co.in', @SMTPPort=587
        UPDATE dbo.tbl_MailSettings
           SET UserName = @UserName,
               EmailID  = @EmailID,
               Password = @PasswordEnc,
               SMTPHost = @SMTPHost,
               SMTPPort = @SMTPPort
         WHERE SettingID = @SettingID;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    # ---- Purchase tracker: input-file upload log -------------------------
    # Records who uploaded each file in File Explorer, with status
    # 'initiated'. Bulk insert from a JSON array (one call per upload).
    """
    CREATE OR ALTER PROCEDURE dbo.usp_LogInputFiles
        @Files         NVARCHAR(MAX),   -- [{"RelPath":..,"FileName":..}, ...]
        @InitiatedByID INT = NULL
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_LogInputFiles @Files='[{"RelPath":"SPR/Bosch/inv1.pdf","FileName":"inv1.pdf"}]', @InitiatedByID=7
        DECLARE @sid INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'INITIATED');
        INSERT INTO dbo.tbl_InputFile_Log
            (FileName, RelPath, InitiatedByID, InitiatedDatetime, StatusID)
        SELECT j.FileName, j.RelPath, @InitiatedByID, GETDATE(), @sid
        FROM OPENJSON(@Files)
             WITH (RelPath NVARCHAR(1000) '$.RelPath',
                   FileName NVARCHAR(400) '$.FileName') j
        WHERE j.FileName IS NOT NULL;
    END
    """,
    # ---- Purchase tracker: resolve initiators for a set of files ---------
    # For each requested relative path, return the most recent uploader.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetInitiators
        @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetInitiators @Paths='["SPR/Bosch/inv1.pdf","SPR/Bosch/inv2.pdf"]'
        IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                         CAST(NULL AS INT) AS InitiatedByID,
                         CAST(NULL AS DATETIME) AS InitiatedDatetime;
            RETURN;
        END
        ;WITH wanted AS (SELECT value AS RelPath FROM OPENJSON(@Paths)),
        ranked AS (
            SELECT l.RelPath, l.InitiatedByID, l.InitiatedDatetime,
                   ROW_NUMBER() OVER (PARTITION BY l.RelPath
                                      ORDER BY l.InitiatedDatetime DESC, l.Id DESC) AS rn
            FROM dbo.tbl_InputFile_Log l
            JOIN wanted w ON w.RelPath = l.RelPath
        )
        SELECT RelPath, InitiatedByID, InitiatedDatetime FROM ranked WHERE rn = 1;
    END
    """,
    # ---- Upload dedup: which of these files were already initiated --------
    # For each requested relative path that already exists in the log, return
    # who initiated it and when (with the user name) so the upload UI can show
    # a result table and skip re-loading duplicates.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetInitiatedFiles
        @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetInitiatedFiles @Paths='["SPR/Bosch/inv1.pdf"]'
        IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                         CAST(NULL AS NVARCHAR(400)) AS FileName,
                         CAST(NULL AS INT) AS InitiatedByID,
                         CAST(NULL AS NVARCHAR(100)) AS InitiatedByName,
                         CAST(NULL AS DATETIME) AS InitiatedDatetime;
            RETURN;
        END
        ;WITH wanted AS (SELECT value AS RelPath FROM OPENJSON(@Paths)),
        ranked AS (
            SELECT l.RelPath, l.FileName, l.InitiatedByID, l.InitiatedDatetime, l.StatusID,
                   s.StatusName, pt.IsDeleted,
                   ROW_NUMBER() OVER (PARTITION BY l.RelPath
                                      ORDER BY l.InitiatedDatetime DESC, l.Id DESC) AS rn
            FROM dbo.tbl_InputFile_Log l
            JOIN wanted w ON w.RelPath = l.RelPath
            LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = l.Purchase_Header_ID
            LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        )
        -- StatusID = 0 means the file was reset (moved to New_Format) and may
        -- be uploaded again by anyone, so it is NOT treated as a duplicate.
        -- Same for a file whose linked invoice is currently in any of
        -- _REPROCESSABLE_STATUSES (Excluded/Pending In SF/New Template/
        -- Unsupported) - KEEP THIS LIST IN SYNC with database.
        -- _REPROCESSABLE_STATUSES. Re-uploading one of these is a deliberate
        -- correction (see processor.py/reprocess_reworkable_header), not a
        -- duplicate, so it must reach processing rather than being silently
        -- skipped here before it ever gets that far. DATA MISMATCH is
        -- deliberately excluded from this list - its fix path is Part
        -- Description Mapping, not a re-upload (see _REPROCESSABLE_STATUSES'
        -- own comment) - so a re-upload of one now IS treated as a duplicate.
        -- A soft-deleted invoice (IsDeleted=1 - see soft_delete_batch/
        -- soft_delete_all_batches) keeps whatever StatusID it had at the
        -- moment it was deleted (deletion never changes StatusID, only the
        -- IsDeleted flag) - so without this check, re-uploading the same
        -- file after deleting its batch would still be blocked as a
        -- duplicate of a status like COMPLETED/POSTED that was never meant
        -- to guard against this. A deleted invoice is gone from every other
        -- view already; re-uploading it must be allowed the same way File
        -- Explorer's own Deleted-tab retry already allows it.
        SELECT r.RelPath, r.FileName, r.InitiatedByID, u.UserName AS InitiatedByName,
               r.InitiatedDatetime
        FROM ranked r
        LEFT JOIN dbo.tbl_user u ON u.UserId = r.InitiatedByID
        WHERE r.rn = 1 AND ISNULL(r.StatusID, -1) <> 0
          AND ISNULL(r.IsDeleted, 0) = 0
          AND ISNULL(r.StatusName, '') NOT IN ('EXCLUDED', 'PENDING IN SF', 'NEW TEMPLATE', 'UNSUPPORTED',
                                                'G/L CODE DOESN''T EXIST');
    END
    """,
    # ---- Reset input-file log entries (moved to New_Format) --------------
    # Set StatusID = 0 for the given relative paths so any user may upload the
    # same PDF again (used after a run moves untrained-format PDFs away).
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ResetInputFiles
        @Paths NVARCHAR(MAX)             -- JSON array of relative-path strings
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ResetInputFiles @Paths='["SPR/Bosch/inv1.pdf"]'
        IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL RETURN;
        UPDATE l
           SET l.StatusID = 0
        FROM dbo.tbl_InputFile_Log l
        JOIN OPENJSON(@Paths) j ON j.value = l.RelPath;
    END
    """,
    # ---- File Explorer retry: most recent upload-log row for a filename --
    # A file being retried from a status folder (Unsupported/Pending In SF/
    # Deleted) is only known by name, not its original RelPath - this looks
    # that up so the retry can restore it to the right Input subfolder.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetLatestInputLogByFileName
        @FileName NVARCHAR(400)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetLatestInputLogByFileName @FileName='inv1.pdf'
        IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS INT) AS Id, CAST(NULL AS NVARCHAR(1000)) AS RelPath,
                         CAST(NULL AS INT) AS Purchase_Header_ID, CAST(NULL AS INT) AS StatusID;
            RETURN;
        END
        SELECT TOP 1 Id, RelPath, Purchase_Header_ID, StatusID
        FROM dbo.tbl_InputFile_Log
        WHERE FileName = @FileName
        ORDER BY InitiatedDatetime DESC, Id DESC;
    END
    """,
    # ---- File Explorer retry: mark one upload-log row freshly initiated ---
    # Flips the exact log row (by Id, never by name/path - so only the row
    # just looked up by usp_GetLatestInputLogByFileName is touched) back to
    # a real 'INITIATED' status and detaches it from whatever (now stale)
    # header it used to point at, so a retry is visibly "re-initiated" to
    # anyone looking at the upload log, not just internally reset.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_MarkInputFileInitiated
        @Id INT
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_MarkInputFileInitiated @Id=42
        DECLARE @sid INT = (SELECT StatusId FROM dbo.tbl_status WHERE StatusName = 'INITIATED');
        UPDATE dbo.tbl_InputFile_Log
           SET StatusID = @sid, Purchase_Header_ID = NULL
         WHERE Id = @Id;
        SELECT @@ROWCOUNT AS Affected;
    END
    """,
    # ---- Reads: menu (Create Field / Field Mapping / Template) -----------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetSheetColumns
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetSheetColumns
        SELECT SheetName, ColumnName
        FROM dbo.tbl_SheetColumn WITH (NOLOCK)
        WHERE IsActive = 1
        ORDER BY SheetName, SortOrder, Id;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetFieldMapping
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetFieldMapping
        SELECT SheetName, ColumnName, JsonField
        FROM dbo.tbl_FieldMapping WITH (NOLOCK)
        WHERE IsActive = 1 AND JsonField IS NOT NULL AND JsonField <> '';
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetTemplates
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetTemplates
        -- Both active AND inactive templates - the Template screen now
        -- shows/toggles both instead of a one-way delete; anything that
        -- must only ever see ACTIVE templates (invoice processing itself)
        -- filters IsActive on the Python side, never relies on this
        -- proc excluding inactive rows.
        SELECT Id, TemplateKey, PONumberFormat, IsActive, AllowScannedPdfs, GstUnregistered
        FROM dbo.tbl_Template WITH (NOLOCK);

        SELECT sv.TemplateId, sv.SheetName, sv.ColumnName, sv.StaticValue
        FROM dbo.tbl_TemplateStaticValue sv WITH (NOLOCK)
        JOIN dbo.tbl_Template t WITH (NOLOCK) ON t.Id = sv.TemplateId
        WHERE sv.IsActive = 1;
    END
    """,
    # ---- Reads: User Management ------------------------------------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ListUserTypes
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ListUserTypes
        IF OBJECT_ID('dbo.tbl_UserType') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS INT) AS UserTypeId,
                         CAST(NULL AS NVARCHAR(100)) AS UserTypeName;
            RETURN;
        END
        SELECT UserTypeId, UserTypeName FROM dbo.tbl_UserType WITH (NOLOCK) ORDER BY UserTypeId;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ListUsers
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ListUsers
        SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName, u.IsActive,
               u.Email, u.FullName, u.MustChangePassword,
               u.CreatedById, u.CreatedDatetime,
               u.LastModifiedById, u.LastModifiedDatetime
        FROM dbo.tbl_user u WITH (NOLOCK)
        LEFT JOIN dbo.tbl_UserType t WITH (NOLOCK) ON u.UserTypeID = t.UserTypeId
        ORDER BY u.UserId;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetUserByName
        @UserName NVARCHAR(100)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetUserByName @UserName='jsmith'
        SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName,
               u.Password, u.IsActive, u.Email, u.MustChangePassword
        FROM dbo.tbl_user u
        LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
        WHERE u.UserName = @UserName;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetUserByEmail
        @Email NVARCHAR(200)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetUserByEmail @Email='jsmith@precisionit.co.in'
        SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName,
               u.Password, u.IsActive, u.Email, u.MustChangePassword
        FROM dbo.tbl_user u
        LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
        WHERE u.Email = @Email;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetUserRole
        @UserId INT
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetUserRole @UserId=12
        SELECT t.UserTypeName, u.IsActive
        FROM dbo.tbl_user u
        LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId
        WHERE u.UserId = @UserId;
    END
    """,
    # ---- Reads: batches / processed invoices -----------------------------
    """
    CREATE OR ALTER PROCEDURE dbo.usp_ListBatches
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_ListBatches
        -- Two result sets:
        --   1) one row per batch (created / total headers / exportable count);
        --   2) one row per (batch, status) with the tracker-row count for that
        --      status — the dashboard renders a column per status from this.
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL
           OR COL_LENGTH('dbo.tbl_Purchase_Tracker', 'BatchName') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                         CAST(NULL AS DATETIME) AS created,
                         CAST(0 AS INT) AS headers,
                         CAST(0 AS INT) AS exportable;
            SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                         CAST(0 AS INT) AS StatusId,
                         CAST(NULL AS NVARCHAR(150)) AS StatusName,
                         CAST(0 AS INT) AS Cnt;
            RETURN;
        END

        -- 1) Per-batch summary. `exportable` = invoices that would appear in
        -- the Excel (active AND not excluded); the UI hides Download when 0.
        -- Ordered by BatchName itself (newest first), not MIN(h.CreatedAt) -
        -- a header re-processed into an existing record (see
        -- database.reprocess_reworkable_header) deliberately keeps its
        -- original CreatedAt, so that column no longer reflects when the
        -- batch containing it was actually run. BatchName is always
        -- "PIIPS_Batch_YYYYMMDD_HHMMSS" (job.batch_name in processor.py),
        -- which sorts correctly as a plain string without that problem.
        SELECT pt.BatchName, MIN(h.CreatedAt) AS created, COUNT(*) AS headers,
               SUM(CASE WHEN pt.IsActive = 1 AND ISNULL(pt.IsExcluded, 0) = 0
                        THEN 1 ELSE 0 END) AS exportable
        FROM dbo.tbl_Purchase_Tracker pt
        JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID
        WHERE pt.BatchName IS NOT NULL AND ISNULL(pt.IsDeleted, 0) = 0
        GROUP BY pt.BatchName
        ORDER BY pt.BatchName DESC;

        -- 2) Count of tracker rows per StatusID, per batch. Deliberately
        -- NOT filtered by IsActive - see invoices_by_batch()'s docstring
        -- for why (every non-terminal status sets IsActive=0, so filtering
        -- on it here would undercount exactly the statuses users most need
        -- an accurate count for).
        SELECT pt.BatchName, s.StatusId, s.StatusName, COUNT(*) AS Cnt
        FROM dbo.tbl_Purchase_Tracker pt
        LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        WHERE pt.BatchName IS NOT NULL AND ISNULL(pt.IsDeleted, 0) = 0
        GROUP BY pt.BatchName, s.StatusId, s.StatusName;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_GetProcessedInvoices
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_GetProcessedInvoices
        IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS InvoiceNo,
                         CAST(NULL AS NVARCHAR(200)) AS BatchName;
            RETURN;
        END
        -- InvoiceNo itself is guaranteed to exist (added in _MENU_TABLE_DDL
        -- before this procedure is ever created). Backfill it from the
        -- mapped 'Vendor Invoice No.' for rows saved before it existed.
        IF COL_LENGTH('dbo.tbl_Purchase_Header', 'Vendor Invoice No.') IS NOT NULL
            EXEC('UPDATE dbo.tbl_Purchase_Header SET InvoiceNo = [Vendor Invoice No.] '
               + 'WHERE InvoiceNo IS NULL AND [Vendor Invoice No.] IS NOT NULL');
        -- BatchName now lives on the tracker (informational for dedup).
        -- HeaderId/IsReprocessable let the caller re-process an invoice
        -- whose only existing record is in one of database.
        -- _REPROCESSABLE_STATUSES (Excluded/New Template/Unsupported -
        -- DATA MISMATCH deliberately excluded, see that constant's own
        -- comment), instead of flagging it as a duplicate (see database.
        -- get_processed_invoices/reprocess_reworkable_header) - KEEP THIS
        -- LIST IN SYNC with _REPROCESSABLE_STATUSES. Picks one
        -- representative header per invoice no. (MIN Id) since an invoice
        -- no. is expected to map to a single real header in practice.
        -- BuyerOrderNo and TemplateFormat both come from the tracker (fixed
        -- schema columns, always present) rather than the header's own
        -- optional, Excel-mapped columns (may not exist depending on field
        -- mapping) - together with InvoiceNo they form the match key.
        -- TemplateFormat stands in for "vendor" here (format detection is
        -- keyed on seller GSTIN, so one format = one vendor in practice):
        -- the same invoice/bill number must never repeat for the SAME
        -- vendor, but different vendors legitimately reuse small/sequential
        -- numbers (e.g. "1", "001") - without this, SERVICE/EXPENSES
        -- invoices (which always have a blank BuyerOrderNo - see
        -- processor.py) would wrongly collide across vendors on InvoiceNo
        -- alone.
        --
        -- A header currently at PENDING IN SF is excluded from this result
        -- entirely (not just flagged reprocessable=0) - unlike the others,
        -- that status is purely Service First's own timing (it hasn't
        -- received the reservation yet), not a problem worth merging fresh
        -- data onto THIS record for. Leaving it out of the map means a
        -- later re-upload of the same invoice finds no match at all and is
        -- processed as a genuinely new, independent invoice - own header,
        -- own batch, own Document No. once downloaded - while this
        -- original Pending In SF row is left exactly as it was, parked out
        -- of the way like an Excluded one.
        --
        -- A header whose tracker row is soft-deleted (IsDeleted = 1 - see
        -- database.soft_delete_batch/soft_delete_all_batches) is excluded
        -- from this result for the same reason as Pending In SF: a deleted
        -- invoice retried from File Explorer's "Deleted" tab must come back
        -- as a genuinely new, independent header, not get silently merged
        -- back onto (or flagged DUPLICATE against) the row that was just
        -- deleted.
        SELECT h.InvoiceNo, MIN(pt.BatchName) AS BatchName,
               MIN(h.Id) AS HeaderId,
               MAX(CASE WHEN s.StatusName IN (
                       'EXCLUDED', 'NEW TEMPLATE', 'UNSUPPORTED', 'G/L CODE DOESN''T EXIST',
                       'BUYER ORDER NO DOESN''T EXIST'
                   ) THEN 1 ELSE 0 END) AS IsReprocessable,
               MIN(pt.BuyerOrderNo) AS BuyerOrderNo,
               pt.TemplateFormat,
               MIN(pt.FileName) AS FileName,
               MAX(CASE WHEN s.StatusName = 'BUYER ORDER NO DOESN''T EXIST'
                   THEN 1 ELSE 0 END) AS PoUnresolved
        FROM dbo.tbl_Purchase_Header h
        LEFT JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = h.Id
        LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        WHERE h.InvoiceNo IS NOT NULL AND h.InvoiceNo <> ''
          AND ISNULL(s.StatusName, '') <> 'PENDING IN SF'
          AND ISNULL(pt.IsDeleted, 0) = 0
        GROUP BY h.InvoiceNo, pt.TemplateFormat;
    END
    """,
    # ---- Read: a saved batch's rows (dynamic columns) --------------------
    # Selects the intersection of the requested columns (JSON arrays) with
    # the columns that actually exist on each table, for the given batch.
    # Emits exactly three result sets: header, line, reservation.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_FetchBatch
        @BatchName  NVARCHAR(200),
        @HeaderCols NVARCHAR(MAX),
        @LineCols   NVARCHAR(MAX),
        @ResCols    NVARCHAR(MAX)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_FetchBatch @BatchName='PIIPS_Batch_20260722_101500', @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]'
        DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX);

        -- The batch's exportable headers: BatchName now lives on the tracker,
        -- and only active, non-excluded invoices at READY TO LOAD are
        -- exported - no duplicate, unresolved, rejected or already loaded
        -- invoice ever reaches the Excel.
        DECLARE @idset NVARCHAR(600) =
            N'(SELECT pt.Purchase_Header_ID FROM dbo.tbl_Purchase_Tracker pt '
          + N'LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID '
          + N'WHERE pt.BatchName = @b AND pt.IsActive = 1 AND ISNULL(pt.IsExcluded, 0) = 0 '
          + N'AND s.StatusName = ''READY TO LOAD'')';

        -- Header
        IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@HeaderCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Header')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                           N' FROM dbo.tbl_Purchase_Header WHERE Id IN ' + @idset +
                           N' ORDER BY Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END

        -- Line
        IF OBJECT_ID('dbo.tbl_Purchase_Line') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@LineCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Line')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                    N' FROM dbo.tbl_Purchase_Line WHERE Purchase_Header_ID IN ' + @idset +
                    N' ORDER BY Purchase_Header_ID, Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END

        -- Reservation
        IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@ResCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                    N' FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID IN ' + @idset +
                    N' ORDER BY Purchase_Header_ID, Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END
    END
    """,
    # ---- Read: a saved batch's rows, READY TO LOAD only, no numbering ----
    # Same shape/mechanism as usp_FetchBatch, but for database.
    # fetch_batch_readonly's pure read-only export (Dashboard's Super-Admin
    # download-icon button). Only READY TO LOAD invoices, like the normal
    # download - no duplicate or any other status.
    """
    CREATE OR ALTER PROCEDURE dbo.usp_FetchBatchAll
        @BatchName  NVARCHAR(200),
        @HeaderCols NVARCHAR(MAX),
        @LineCols   NVARCHAR(MAX),
        @ResCols    NVARCHAR(MAX)
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_FetchBatchAll @BatchName='PIIPS_Batch_20260722_101500', @HeaderCols='["InvoiceNo"]', @LineCols='["Description"]', @ResCols='["Serial No."]'
        DECLARE @sql NVARCHAR(MAX), @cols NVARCHAR(MAX);

        DECLARE @idset NVARCHAR(600) =
            N'(SELECT pt.Purchase_Header_ID FROM dbo.tbl_Purchase_Tracker pt '
          + N'LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID '
          + N'WHERE pt.BatchName = @b AND ISNULL(pt.IsExcluded, 0) = 0 '
          + N'AND s.StatusName = ''READY TO LOAD'')';

        IF OBJECT_ID('dbo.tbl_Purchase_Header') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@HeaderCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Header')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                           N' FROM dbo.tbl_Purchase_Header WHERE Id IN ' + @idset +
                           N' ORDER BY Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END

        IF OBJECT_ID('dbo.tbl_Purchase_Line') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@LineCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Purchase_Line')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                    N' FROM dbo.tbl_Purchase_Line WHERE Purchase_Header_ID IN ' + @idset +
                    N' ORDER BY Purchase_Header_ID, Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END

        IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NULL
            SELECT TOP 0 CAST(NULL AS INT) AS _empty;
        ELSE
        BEGIN
            SELECT @cols = STRING_AGG(QUOTENAME(c.name), N', ')
            FROM OPENJSON(@ResCols) j
            JOIN sys.columns c ON c.object_id = OBJECT_ID('dbo.tbl_Reservation_Entry')
                               AND c.name = j.value;
            IF @cols IS NULL
                SELECT TOP 0 CAST(NULL AS INT) AS _empty;
            ELSE
            BEGIN
                SET @sql = N'SELECT ' + @cols +
                    N' FROM dbo.tbl_Reservation_Entry WHERE Purchase_Header_ID IN ' + @idset +
                    N' ORDER BY Purchase_Header_ID, Id';
                EXEC sp_executesql @sql, N'@b NVARCHAR(200)', @b = @BatchName;
            END
        END
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_Report_BatchLoadedPosted
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_Report_BatchLoadedPosted
        -- Reports menu (Super Admin only, see REPORTS in database.py): one
        -- row per batch that has actually reached LOADED or further (not
        -- just Created/Downloaded - see the HAVING below), showing when it
        -- was loaded and the spread between its first and last Posted
        -- invoice. LoadedDatetime/PostedDatetime are stamped on the tracker
        -- row by _stamp_tracker only when an invoice transitions through
        -- that exact status via the Load/Post screens - an invoice
        -- processed before that stamping existed can still be missing
        -- LoadedDatetime even though it's genuinely Loaded (known gap, see
        -- the Dashboard discussion this report came out of), so this is the
        -- best available answer, not a guaranteed-exact one.
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
        BEGIN
            SELECT TOP 0 CAST(NULL AS NVARCHAR(200)) AS BatchName,
                         CAST(NULL AS DATE) AS BatchLoadedDate,
                         CAST(NULL AS DATE) AS FirstInvoicePostedDate,
                         CAST(NULL AS INT) AS DaysBetweenLoadedAndFirstPosted,
                         CAST(NULL AS DATE) AS LastInvoicePostedDate,
                         CAST(NULL AS INT) AS DaysBetweenFirstAndLastPosted,
                         CAST(NULL AS DATE) AS FirstInvoiceCompletedDate,
                         CAST(NULL AS DATE) AS LastInvoiceCompletedDate;
            RETURN;
        END

        SELECT
            pt.BatchName,
            CAST(MIN(pt.LoadedDatetime) AS DATE)                          AS BatchLoadedDate,
            CAST(MIN(pt.PostedDatetime) AS DATE)                          AS FirstInvoicePostedDate,
            DATEDIFF(DAY, MIN(pt.LoadedDatetime), MIN(pt.PostedDatetime))  AS DaysBetweenLoadedAndFirstPosted,
            CAST(MAX(pt.PostedDatetime) AS DATE)                          AS LastInvoicePostedDate,
            DATEDIFF(DAY, MIN(pt.PostedDatetime), MAX(pt.PostedDatetime)) AS DaysBetweenFirstAndLastPosted,
            CAST(MIN(pt.CompletedDatetime) AS DATE)                       AS FirstInvoiceCompletedDate,
            CAST(MAX(pt.CompletedDatetime) AS DATE)                       AS LastInvoiceCompletedDate
        FROM dbo.tbl_Purchase_Tracker pt
        JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        GROUP BY pt.BatchName
        HAVING SUM(CASE WHEN s.StatusName IN ('LOADED', 'POSTED', 'COMPLETED', 'REJECTED BY ACCOUNTS')
                        THEN 1 ELSE 0 END) > 0
        ORDER BY MIN(pt.LoadedDatetime) DESC;
    END
    """,
    """
    CREATE OR ALTER PROCEDURE dbo.usp_Report_InvoiceStageSLA
    AS
    BEGIN
        SET NOCOUNT ON;
        -- Sample: EXEC dbo.usp_Report_InvoiceStageSLA
        -- Reports menu (Super Admin only, see REPORTS in database.py):
        -- INVOICE-wise (not batch-wise - one row per Purchase_Header_ID),
        -- ONE COLUMN PER STAGE GROUP, not one column per field - each
        -- column's own value is a multi-line "Label: value" block combining
        -- everything for that group (Invoice Details / Created Details /
        -- Buyer Order Updated Details / Part Description Updated Details /
        -- Loaded Details / Posted Details / Completed Details), CHAR(13)+
        -- CHAR(10) between lines so Excel/the PDF export both render it as
        -- a wrapped multi-line cell instead of one huge flat row of
        -- columns. A blank sub-value shows as "Label: " (ISNULL to ''),
        -- never the literal word NULL. An invoice that hasn't reached a
        -- later stage yet just shows blank datetimes/day-counts in that
        -- group - not an error, just not there yet. Permanently-parked
        -- Manually Updated invoices are excluded outright (see the WHERE
        -- below) - they fell out of the normal Created->Completed pipeline
        -- for good, so showing them here would only pollute the day-gap
        -- figures with rows that can never actually finish it.
        -- Same known caveat as the batch report: *Datetime/*ByID are only
        -- stamped when an invoice transitioned through that exact status
        -- via the Load/Post/Complete screens (see _stamp_tracker) - one
        -- processed before that stamping existed can show a gap even
        -- though it genuinely reached that stage (confirmed via
        -- tbl_Audit_Event in such cases).
        IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NULL OR OBJECT_ID('dbo.tbl_status') IS NULL
        BEGIN
            SELECT TOP 0
                CAST(NULL AS NVARCHAR(MAX)) AS InvoiceDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS CreatedDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS BuyerOrderUpdatedDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS PartDescriptionUpdatedDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS LoadedDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS PostedDetails,
                CAST(NULL AS NVARCHAR(MAX)) AS CompletedDetails;
            RETURN;
        END

        -- Deferred name resolution means this plain static query is safe to
        -- CREATE even before tbl_Purchase_Header/tbl_Purchase_Line/tbl_User
        -- exist on a fresh deploy - SQL Server only resolves it at EXECUTE
        -- time, by which point the IF above has already returned early if
        -- tbl_Purchase_Tracker/tbl_status (checked there) are still
        -- missing - and those two never exist without the others already
        -- existing too. Unlike "No." (a per-template mapped column, see
        -- _hdr_col's use everywhere else in this file), InvoiceNo is a
        -- fixed column the app always writes directly - once the table
        -- exists, it exists. CONVERT(..., 120) gives a plain
        -- 'YYYY-MM-DD HH:MI:SS' string, no locale ambiguity.
        SELECT
            'Invoice No: ' + ISNULL(h.InvoiceNo, '') + CHAR(13) + CHAR(10) +
            'Batch Name: ' + ISNULL(pt.BatchName, '') + CHAR(13) + CHAR(10) +
            'File Name: ' + ISNULL(pt.FileName, '') + CHAR(13) + CHAR(10) +
            'Current Status: ' + ISNULL(s.StatusName, '')
                AS InvoiceDetails,

            'Created By: ' + ISNULL(uc.UserName, '') + CHAR(13) + CHAR(10) +
            'Created Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.CreatedDatetime, 120), '')
                AS CreatedDetails,

            'Buyer Order Updated By: ' + ISNULL(ub.UserName, '') + CHAR(13) + CHAR(10) +
            'Buyer Order Updated Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.BuyerOrderDatetime, 120), '') + CHAR(13) + CHAR(10) +
            'Source: ' + ISNULL(pt.BuyerOrderSource, '')
                AS BuyerOrderUpdatedDetails,

            'Part Description Updated By: ' + ISNULL(upd.UserName, '') + CHAR(13) + CHAR(10) +
            'Part Description Updated Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pdu.UpdatedDatetime, 120), '')
                AS PartDescriptionUpdatedDetails,

            'Loaded By: ' + ISNULL(ul.UserName, '') + CHAR(13) + CHAR(10) +
            'Loaded Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.LoadedDatetime, 120), '') + CHAR(13) + CHAR(10) +
            'Days Created to Loaded: ' + ISNULL(CAST(DATEDIFF(DAY, pt.CreatedDatetime, pt.LoadedDatetime) AS VARCHAR(10)), '')
                AS LoadedDetails,

            'Posted By: ' + ISNULL(up.UserName, '') + CHAR(13) + CHAR(10) +
            'Posted Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.PostedDatetime, 120), '') + CHAR(13) + CHAR(10) +
            'Days Loaded to Posted: ' + ISNULL(CAST(DATEDIFF(DAY, pt.LoadedDatetime, pt.PostedDatetime) AS VARCHAR(10)), '')
                AS PostedDetails,

            'Completed By: ' + ISNULL(ue.UserName, '') + CHAR(13) + CHAR(10) +
            'Completed Datetime: ' + ISNULL(CONVERT(VARCHAR(19), pt.CompletedDatetime, 120), '') + CHAR(13) + CHAR(10) +
            'Days Posted to Completed: ' + ISNULL(CAST(DATEDIFF(DAY, pt.PostedDatetime, pt.CompletedDatetime) AS VARCHAR(10)), '') + CHAR(13) + CHAR(10) +
            'Days Created to Completed: ' + ISNULL(CAST(DATEDIFF(DAY, pt.CreatedDatetime, pt.CompletedDatetime) AS VARCHAR(10)), '')
                AS CompletedDetails
        FROM dbo.tbl_Purchase_Tracker pt
        JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID
        LEFT JOIN dbo.tbl_Purchase_Header h ON h.Id = pt.Purchase_Header_ID
        LEFT JOIN dbo.tbl_User uc ON uc.UserId = pt.CreatedById
        LEFT JOIN dbo.tbl_User ub ON ub.UserId = pt.BuyerOrderByID
        LEFT JOIN dbo.tbl_User ul ON ul.UserId = pt.LoadedByID
        LEFT JOIN dbo.tbl_User up ON up.UserId = pt.PostedByID
        LEFT JOIN dbo.tbl_User ue ON ue.UserId = pt.CompletedByID
        -- A Part Description correction is keyed per Purchase LINE (a
        -- single invoice can have several, each possibly updated at a
        -- different time/by a different person - see
        -- database.record_part_description_update) - the most recent one
        -- for this invoice is what's shown here, not an arbitrary line.
        OUTER APPLY (
            SELECT TOP 1 pl.PartDescriptionUpdatedByID AS UpdatedByID,
                         pl.PartDescriptionUpdatedDatetime AS UpdatedDatetime
            FROM dbo.tbl_Purchase_Line pl
            WHERE pl.Purchase_Header_ID = pt.Purchase_Header_ID
              AND pl.PartDescriptionUpdatedDatetime IS NOT NULL
            ORDER BY pl.PartDescriptionUpdatedDatetime DESC
        ) pdu
        LEFT JOIN dbo.tbl_User upd ON upd.UserId = pdu.UpdatedByID
        WHERE s.StatusName <> 'MANUALLY UPDATED'
        ORDER BY pt.CreatedDatetime DESC;
    END
    """,
]


_menu_schema_ready = False


def _table_type_exists(cur, name):
    cur.execute(
        "SELECT 1 FROM sys.types WHERE name = ? AND is_table_type = 1", name
    )
    return cur.fetchone() is not None


# Idempotent renames applied to existing databases: table case-normalisation
# (tbl_user -> tbl_User, tbl_status -> tbl_Status) and unifying the
# purchase-header foreign-key column to Purchase_Header_ID across every table
# that has it. A case-sensitive check (or the underscore difference) makes
# each rename fire exactly once; fresh installs already use the final names.
_CS = "COLLATE Latin1_General_CS_AS"

_RENAME_MIGRATIONS = [
    f"IF EXISTS (SELECT 1 FROM sys.tables WHERE name='tbl_user' {_CS}) "
    "EXEC sp_rename 'dbo.tbl_user', 'tbl_User'",
    f"IF EXISTS (SELECT 1 FROM sys.tables WHERE name='tbl_status' {_CS}) "
    "EXEC sp_rename 'dbo.tbl_status', 'tbl_Status'",
    # No-underscore variant -> standard name (Tracker, InputFile_Log)
    "IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL AND EXISTS (SELECT 1 FROM sys.columns "
    "WHERE object_id=OBJECT_ID('dbo.tbl_Purchase_Tracker') AND name='Purchase_headerid') "
    "EXEC sp_rename 'dbo.tbl_Purchase_Tracker.Purchase_headerid', 'Purchase_Header_ID', 'COLUMN'",
    "IF OBJECT_ID('dbo.tbl_InputFile_Log') IS NOT NULL AND EXISTS (SELECT 1 FROM sys.columns "
    "WHERE object_id=OBJECT_ID('dbo.tbl_InputFile_Log') AND name='Purchase_headerid') "
    "EXEC sp_rename 'dbo.tbl_InputFile_Log.Purchase_headerid', 'Purchase_Header_ID', 'COLUMN'",
    # Case-only variant -> standard name (Line, Reservation)
    f"IF OBJECT_ID('dbo.tbl_Purchase_Line') IS NOT NULL AND EXISTS (SELECT 1 FROM sys.columns "
    f"WHERE object_id=OBJECT_ID('dbo.tbl_Purchase_Line') AND name='Purchase_header_id' {_CS}) "
    "EXEC sp_rename 'dbo.tbl_Purchase_Line.Purchase_header_id', 'Purchase_Header_ID', 'COLUMN'",
    f"IF OBJECT_ID('dbo.tbl_Reservation_Entry') IS NOT NULL AND EXISTS (SELECT 1 FROM sys.columns "
    f"WHERE object_id=OBJECT_ID('dbo.tbl_Reservation_Entry') AND name='Purchase_header_id' {_CS}) "
    "EXEC sp_rename 'dbo.tbl_Reservation_Entry.Purchase_header_id', 'Purchase_Header_ID', 'COLUMN'",
    # Drop the tbl_status FK on the input-file log so StatusID can be set to
    # the sentinel 0 (reset / re-uploadable) for files moved to New_Format.
    "IF OBJECT_ID('dbo.FK_InputFile_Log_Status', 'F') IS NOT NULL "
    "ALTER TABLE dbo.tbl_InputFile_Log DROP CONSTRAINT FK_InputFile_Log_Status",
    # Add IsActive to the purchase tracker (0 flags a validation/SF failure).
    "IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL "
    "AND COL_LENGTH('dbo.tbl_Purchase_Tracker', 'IsActive') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD IsActive BIT NOT NULL "
    "CONSTRAINT DF_Purchase_Tracker_IsActive DEFAULT 1 WITH VALUES",
    # Add the sync / re-sync columns to the purchase tracker.
    "IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL "
    "AND COL_LENGTH('dbo.tbl_Purchase_Tracker', 'SyncedByID') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD "
    "SyncedByID INT NULL, SyncedDatetime DATETIME NULL, "
    "BuyerOrderNo NVARCHAR(200) NULL, SourceJson NVARCHAR(1000) NULL",
    # Rename the 'Developer' user type to 'Super Admin' (keeps the same id,
    # so existing users of that type keep their access).
    "IF OBJECT_ID('dbo.tbl_UserType') IS NOT NULL "
    "UPDATE dbo.tbl_UserType SET UserTypeName = 'Super Admin' "
    "WHERE UserTypeName = 'Developer'",
    # Add the page-range columns to the purchase tracker (which of the
    # source PDF's own pages each invoice actually came from - see
    # ocr_engine.py's _merge_group).
    "IF OBJECT_ID('dbo.tbl_Purchase_Tracker') IS NOT NULL "
    "AND COL_LENGTH('dbo.tbl_Purchase_Tracker', 'PageStart') IS NULL "
    "ALTER TABLE dbo.tbl_Purchase_Tracker ADD PageStart INT NULL, PageEnd INT NULL",
]


def _apply_rename_migrations(cur):
    for stmt in _RENAME_MIGRATIONS:
        cur.execute(stmt)


def _schema_sync_disabled():
    """True when automatic schema creation/update is turned OFF - both at
    service start and on first use. Controlled by the "Automatic schema
    updates" switch on the Database Configuration screen, stored in
    config.json as "auto_schema_sync". It DEFAULTS TO OFF: the app changes the
    database structure only when that switch is turned on, or by an explicit
    action (saving the Database Configuration runs it with force=True, so a
    fresh database is always built and nobody is locked out). Setting
    PIIPS_SKIP_SCHEMA_SYNC=1 also forces it off.
    Sample: _schema_sync_disabled() -> True"""
    if os.environ.get("PIIPS_SKIP_SCHEMA_SYNC") == "1":
        return True
    try:
        return not bool(config_store.load_config().get("auto_schema_sync", False))
    except Exception:  # noqa: BLE001 - if config can't be read, stay off (never touch schema blind)
        return True


def ensure_menu_schema(force=False):
    """Create the tables, table types and stored procedures used by the
    menus (Create Field / Field Mapping / Template), User Management and the
    invoice bulk-save path, if missing. Idempotent and cached — after the
    first success it is a no-op.
    Sample: ensure_menu_schema(force=True)"""
    global _menu_schema_ready
    if _menu_schema_ready and not force:
        return
    if not force and _schema_sync_disabled():
        # Automatic schema updates are turned off (Database Configuration
        # screen / config.json "auto_schema_sync", or PIIPS_SKIP_SCHEMA_SYNC=1).
        # Skip the automatic path and treat the schema as already in place so
        # callers proceed to read/write. An explicit force=True call (saving
        # the Database Configuration) still runs below, so a fresh database is
        # always built and nobody is locked out.
        _menu_schema_ready = True
        return

    import traceback

    conn = get_connection()
    try:
        cur = conn.cursor()

        # Each phase below is isolated: a single step that a drifted live
        # database trips on (e.g. a one-off migration it no longer needs)
        # must NOT abort the whole function. Historically a failure in an
        # early phase skipped the stored-procedure phase at the end, so
        # usp_GetTemplates was never refreshed to match the columns this
        # code unpacks - and the Template screen silently showed nothing.
        # Now every step is committed on its own and any failure is logged
        # and stepped over, so the procedures always get (re)created.
        def _run(label, ddl):
            try:
                cur.execute(ddl)
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                print(f"[ensure_menu_schema] step failed ({label}), continuing:")
                traceback.print_exc()

        for ddl in _MENU_TABLE_DDL:
            _run("table DDL", ddl)

        # A brand new deployment's tbl_RoleMenu is empty and gets the full
        # _ROLE_MENU_DEFAULTS the first time get_role_menus() is called - but
        # an EXISTING deployment's table already has rows, so adding a new
        # menu key to that dict (invoicesearch) would otherwise never reach
        # it without a Super Admin manually visiting Screen Access and
        # re-saving. Backfill it for every configurable role whenever it's
        # missing, so it's available everywhere immediately - safe/idempotent
        # to run on every startup (a no-op once each role already has it).
        try:
            cur.execute("SELECT 1 FROM sys.tables WHERE name = 'tbl_RoleMenu'")
            if cur.fetchone():
                for role in ("admin", "user", "accounts", "viewer"):
                    cur.execute(
                        "IF NOT EXISTS (SELECT 1 FROM dbo.tbl_RoleMenu WHERE RoleName = ? AND MenuKey = ?) "
                        "INSERT INTO dbo.tbl_RoleMenu (RoleName, MenuKey) VALUES (?, ?)",
                        role, "invoicesearch", role, "invoicesearch")
                # Same backfill for the "Super Admin" sidebar group now also
                # granted to viewer (vendorcode/completedinvoices/reports) - an
                # existing deployment's tbl_RoleMenu predates this and would
                # otherwise never pick it up without a Super Admin re-saving
                # Screen Access.
                for key in ("vendorcode", "completedinvoices", "reports"):
                    cur.execute(
                        "IF NOT EXISTS (SELECT 1 FROM dbo.tbl_RoleMenu WHERE RoleName = ? AND MenuKey = ?) "
                        "INSERT INTO dbo.tbl_RoleMenu (RoleName, MenuKey) VALUES (?, ?)",
                        "viewer", key, "viewer", key)
                conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            print("[ensure_menu_schema] role-menu backfill failed, continuing:")
            traceback.print_exc()

        # Normalise legacy table/column names BEFORE (re)creating the
        # procedures, whose static references use the final names.
        try:
            _apply_rename_migrations(cur)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            print("[ensure_menu_schema] rename migrations failed, continuing:")
            traceback.print_exc()

        # Table types can't be wrapped in IF; check the catalog first.
        for type_name, type_ddl in _MENU_TYPE_DDL:
            try:
                if not _table_type_exists(cur, type_name):
                    cur.execute(type_ddl)
                    conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                print(f"[ensure_menu_schema] table-type {type_name} failed, continuing:")
                traceback.print_exc()

        # Stored procedures - MUST run even if an earlier phase failed, so
        # the read procedures always match the columns this code unpacks.
        for proc_ddl in _MENU_PROC_DDL:
            _run("proc DDL", proc_ddl)
    finally:
        conn.close()

    _menu_schema_ready = True


# ---- Create Field (columns) -----------------------------------------------

def get_sheet_columns():
    """{sheet: [column, ...]} of active columns in display order.
    Sample: get_sheet_columns()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetSheetColumns")
        out = {}
        for sheet, col in cur.fetchall():
            out.setdefault(sheet, []).append(col)
        return out
    finally:
        conn.close()


def save_sheet_columns(columns, user_id=None):
    """Bulk upsert {sheet: [columns]}; columns dropped from a sheet are
    soft-deleted. Returns the effective active columns.
    Sample: save_sheet_columns({'Purchase Header': ['InvoiceNo', 'Document Date']}, 7)"""
    ensure_menu_schema()
    rows = [
        (sheet, col, i)
        for sheet, cols in (columns or {}).items()
        for i, col in enumerate(cols or [])
        if col
    ]
    if not rows:
        return get_sheet_columns()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_SaveSheetColumns ?, ?", rows, user_id)
        conn.commit()
    finally:
        conn.close()
    return get_sheet_columns()


# ---- Field Mapping --------------------------------------------------------

def get_field_mapping():
    """{sheet: {column: json_field}} of active, non-blank mappings.
    Sample: get_field_mapping()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetFieldMapping")
        out = {}
        for sheet, col, field in cur.fetchall():
            out.setdefault(sheet, {})[col] = field
        return out
    finally:
        conn.close()


def _schema_snapshot(cur):
    """{"tables", "columns", "procedures", "types"} present in the database."""
    cur.execute("SELECT name FROM sys.tables")
    tables = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT t.name + '.' + c.name FROM sys.columns c JOIN sys.tables t ON t.object_id = c.object_id")
    columns = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT name FROM sys.procedures")
    procedures = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT name FROM sys.types WHERE is_user_defined = 1")
    types = {r[0] for r in cur.fetchall()}
    return {"tables": tables, "columns": columns, "procedures": procedures, "types": types}


def ensure_full_schema(force=False):
    """Every service start: check the whole database structure and create
    whatever is missing - tables, columns (the invoice tables get every
    column set up under Create Field), table types, stored procedures and
    the status / user-type rows. ADD-ONLY: it never deletes rows or changes
    saved invoice data. (The only other statements are the guarded one-time
    renames of pre-release names, which do nothing on a current database.)
    Returns what had to be added: {"tables": [...], "columns": [...],
    "procedures": [...], "types": [...]}.

    force=True runs it regardless of the "Automatic schema updates" switch -
    used when the Database Configuration is saved, so a brand-new or rebuilt
    database is always built even while automatic updates are turned off.
    Sample: ensure_full_schema() -> {"tables": [], "columns": ["tbl_Schedule.Name"], ...}"""
    if not force and _schema_sync_disabled():
        # Automatic schema updates are turned off (Database Configuration
        # screen). Do nothing at startup; nothing was added. Saving the
        # Database Configuration calls this with force=True, which still
        # builds/repairs the database on demand.
        print("[startup] automatic schema updates are OFF "
              "(Database Configuration switch); skipping schema sync.", flush=True)
        return {"tables": [], "columns": [], "procedures": [], "types": []}

    conn = get_connection()
    try:
        before = _schema_snapshot(conn.cursor())
    finally:
        conn.close()

    ensure_menu_schema(force=True)
    for step in (init_status_table, init_usertype_table, init_user_table,
                 init_mail_settings_table, init_announcement_table, ensure_audit_table):
        try:
            step()
        except Exception:  # noqa: BLE001 - one failing step never stops the rest
            import traceback
            traceback.print_exc()

    # The invoice tables with every configured column, so a fresh/repaired
    # database has them before the first batch is saved.
    try:
        from backend.services import excel_export
        cols = excel_export.sheet_columns()
        conn = get_connection()
        try:
            cur = conn.cursor()
            _ensure_table(cur, "tbl_Purchase_Header", list(cols.get("Purchase Header", [])),
                          extra={"InvoiceNo": "NVARCHAR(200) NULL"})
            _ensure_table(cur, "tbl_Purchase_Line", list(cols.get("Purchase Line", [])),
                          extra={"Purchase_Header_ID": "INT NULL"})
            _ensure_table(cur, "tbl_Reservation_Entry", list(cols.get("Reservation Entry", [])),
                          extra={"Purchase_Header_ID": "INT NULL"})
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()

    conn = get_connection()
    try:
        after = _schema_snapshot(conn.cursor())
    finally:
        conn.close()
    return {k: sorted(after[k] - before[k]) for k in after}


def migrate_line_type_to_template():
    """Purchase Line "Type" used to be mapped to the invoice's own "Type"
    field (always "Item" for a normal line). It is now a Template value like
    Location Code: unmap it and give every active template "Item" so existing
    templates keep producing the same lines until someone edits them.
    Idempotent - does nothing once the column is no longer mapped.
    Sample: migrate_line_type_to_template()"""
    ensure_menu_schema()
    if (get_field_mapping().get("Purchase Line") or {}).get("Type") is None:
        return False
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE dbo.tbl_FieldMapping SET IsActive = 0, ModifiedDatetime = GETDATE() "
            "WHERE SheetName = 'Purchase Line' AND ColumnName = 'Type' AND IsActive = 1")
        cur.execute(
            "UPDATE sv SET StaticValue = 'Item', IsActive = 1, ModifiedDatetime = GETDATE() "
            "FROM dbo.tbl_TemplateStaticValue sv JOIN dbo.tbl_Template t ON t.Id = sv.TemplateId "
            "WHERE t.IsActive = 1 AND sv.SheetName = 'Purchase Line' AND sv.ColumnName = 'Type' "
            "AND (sv.IsActive = 0 OR ISNULL(LTRIM(RTRIM(sv.StaticValue)), '') = '')")
        cur.execute(
            "INSERT INTO dbo.tbl_TemplateStaticValue (TemplateId, SheetName, ColumnName, StaticValue) "
            "SELECT t.Id, 'Purchase Line', 'Type', 'Item' FROM dbo.tbl_Template t WHERE t.IsActive = 1 "
            "AND NOT EXISTS (SELECT 1 FROM dbo.tbl_TemplateStaticValue sv WHERE sv.TemplateId = t.Id "
            "AND sv.SheetName = 'Purchase Line' AND sv.ColumnName = 'Type')")
        conn.commit()
    finally:
        conn.close()
    return True


def migrate_buy_from_city_mapping():
    """Buy-from City had no mapping, so it stayed blank although the vendor's
    city is read for Pay-to City. Map it to the same value - only where the
    column was never mapped: one a user unmapped keeps its (inactive) row and
    is left alone. Runs once; does nothing afterwards.
    Sample: migrate_buy_from_city_mapping()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO dbo.tbl_FieldMapping (SheetName, ColumnName, JsonField, IsActive, CreatedDatetime) "
            "SELECT 'Purchase Header', 'Buy-from City', 'Pay_to_City', 1, GETDATE() "
            "WHERE NOT EXISTS (SELECT 1 FROM dbo.tbl_FieldMapping "
            "WHERE SheetName = 'Purchase Header' AND ColumnName = 'Buy-from City')")
        added = cur.rowcount > 0
        conn.commit()
        return added
    finally:
        conn.close()


def save_field_mapping(mapping, user_id=None):
    """Bulk upsert {sheet: {column: json_field}}; blank values unmap
    (soft-delete) the column. Returns the effective active mapping.
    Sample: save_field_mapping({'Purchase Header': {'InvoiceNo': 'invoice_no'}}, 7)"""
    ensure_menu_schema()
    rows = [
        (sheet, col, (field or "").strip() or None)
        for sheet, cells in (mapping or {}).items()
        for col, field in (cells or {}).items()
        if col
    ]
    if not rows:
        return get_field_mapping()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_SaveFieldMapping ?, ?", rows, user_id)
        conn.commit()
    finally:
        conn.close()
    return get_field_mapping()


# ---- Template (header + normalized static values) -------------------------

def get_templates_data():
    """{key: {"PO_Number_Format": ..., "IsActive": bool, sheet: {col: value}}}
    for EVERY template, active and inactive alike - the Template screen
    shows/toggles both. Any caller that must only ever act on an active
    template (invoice processing itself) is responsible for checking
    "IsActive" on the entry it looks up - this function no longer filters
    that for them (see template_store.static_for_path).
    Sample: get_templates_data()"""
    try:
        ensure_menu_schema()
    except Exception:
        import traceback
        print("[get_templates_data] ensure_menu_schema failed, reading existing templates anyway:")
        traceback.print_exc()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetTemplates")

        temps, id_to_key = {}, {}
        for tid, key, po, is_active, allow_scanned, gst_unreg in cur.fetchall():
            temps[key] = {"PO_Number_Format": po or "", "IsActive": bool(is_active),
                          "AllowScannedPdfs": bool(allow_scanned),
                          "GstUnregistered": bool(gst_unreg)}
            id_to_key[tid] = key

        if cur.nextset():
            for tid, sheet, col, val in cur.fetchall():
                key = id_to_key.get(tid)
                if key is not None:
                    temps[key].setdefault(sheet, {})[col] = val if val is not None else ""
        return temps
    finally:
        conn.close()


def activate_template(template_key, user_id=None):
    """Reactivate a soft-deleted template (header + the static values it
    had at the moment it was deactivated). Returns True if one was found.
    Sample: activate_template('SPR\\Bosch', 7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ActivateTemplate ?, ?", template_key, user_id)
        row = cur.fetchone()
        conn.commit()
        ok = bool(row and row[0])
        if ok:
            log_event("TEMPLATE_ACTIVATED", entity="TEMPLATE", invoice_no=template_key,
                      user_id=user_id, detail=f"Template activated: {template_key}")
        return ok
    finally:
        conn.close()


def get_template_history(template_key, limit=200):
    """Who/when activated or deactivated this template, newest first -
    the Template screen's own History (mirrors get_audit's invoice-level
    version, but for Entity='TEMPLATE' events, matched on the template
    key stored in the audit row's InvoiceNo column - repurposed here to
    hold the template key rather than an actual invoice number).
    Sample: get_template_history('PT\\PART\\Chennai')"""
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT a.Id, a.EventDatetime, a.Action, a.Detail, COALESCE(NULLIF(u.FullName, ''), u.UserName) AS UserName "
            "FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId "
            "WHERE a.Entity = 'TEMPLATE' AND a.InvoiceNo = ? "
            "ORDER BY a.EventDatetime DESC", template_key)
        cols = ["Id", "EventDatetime", "Action", "Detail", "UserName"]
        out = [dict(zip(cols, r)) for r in cur.fetchall()][:limit]
        for row in out:
            row["EventDatetime"] = row["EventDatetime"].strftime("%d-%m-%Y %H:%M:%S") if row["EventDatetime"] else ""
        return out
    finally:
        conn.close()


def get_config_history(kind=None, limit=200):
    """Who/when changed Folder/API/Database Configuration, newest first -
    each config screen's own History (Entity='CONFIG'; `kind` optionally
    narrows to one action - 'FOLDER_CONFIG_CHANGED', 'API_CONFIG_CHANGED',
    or 'DB_CONFIG_CHANGED' - matched on the audit row's own Action column).
    Sample: get_config_history('DB_CONFIG_CHANGED')"""
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if kind:
            cur.execute(
                "SELECT a.Id, a.EventDatetime, a.Action, a.Detail, COALESCE(NULLIF(u.FullName, ''), u.UserName) AS UserName "
                "FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId "
                "WHERE a.Entity = 'CONFIG' AND a.Action = ? "
                "ORDER BY a.EventDatetime DESC", kind)
        else:
            cur.execute(
                "SELECT a.Id, a.EventDatetime, a.Action, a.Detail, COALESCE(NULLIF(u.FullName, ''), u.UserName) AS UserName "
                "FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId "
                "WHERE a.Entity = 'CONFIG' "
                "ORDER BY a.EventDatetime DESC")
        cols = ["Id", "EventDatetime", "Action", "Detail", "UserName"]
        out = [dict(zip(cols, r)) for r in cur.fetchall()][:limit]
        for row in out:
            row["EventDatetime"] = row["EventDatetime"].strftime("%d-%m-%Y %H:%M:%S") if row["EventDatetime"] else ""
        return out
    finally:
        conn.close()


def _template_batch_name_pattern(entity, invoice_type, name):
    """SQL LIKE pattern matching any tbl_Purchase_Tracker.BatchName
    produced from this template - BatchName is built as
    f"{run_batch_name}_{suffix}" where suffix is this same sanitization
    of the template key (see processor.py's _batch_name_for). This is
    the reliable signal: a tracker row always exists once "Start" has
    processed a file, regardless of how that file arrived in Input (the
    File Explorer's own upload, a network copy, a script) - unlike
    tbl_InputFile_Log, which is only ever written by the upload endpoint
    itself (see usp_LogInputFiles's own comment) and stays completely
    empty for a file placed any other way.
    Sample: _template_batch_name_pattern('PT', 'PART', 'Chennai')"""
    key = f"{entity}\\{invoice_type}\\{name}"
    suffix = re.sub(r"[^A-Za-z0-9]+", "_", key).strip("_")
    if not suffix:
        return None
    escaped = suffix.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
    return "%_" + escaped


def _template_pending_input_files(entity, invoice_type, name):
    """Filenames still sitting, unprocessed, in this template's own Input
    folder on disk right now - not from tbl_InputFile_Log (see
    _template_batch_name_pattern's own note on why that table can't be
    trusted to have a row for every file), but a direct listing of the
    actual folder, which is unaffected by how a file got there.
    Sample: _template_pending_input_files('PT', 'PART', 'Chennai')"""
    folders = config_store.folders(create=False)
    base = folders.get("input", "") if folders else ""
    if not base:
        return []
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    folder = os.path.join(base, entity, invoice_type, *parts)
    if not os.path.isdir(folder):
        return []
    try:
        return sorted(f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f)))
    except OSError:
        return []


def template_folder_has_batches(entity, invoice_type, name):
    """True if this template has at least one real batch behind it
    (matched via tbl_Purchase_Tracker.BatchName - see
    _template_batch_name_pattern) or any file still sitting unprocessed
    in its Input folder. Used to block renaming a template that already
    has batches (see template_store.save_template) - a rename leaves any
    of those batches' already-written Output JSON under the OLD folder
    name, so a later resync/Buyer's Order fix for one of them re-derives
    its static values from a template key that no longer exists and
    silently gets nothing (see _freight_line_override / static_for_path).
    Sample: template_folder_has_batches('PT', 'PART', 'Chennai')"""
    if _template_pending_input_files(entity, invoice_type, name):
        return True
    pattern = _template_batch_name_pattern(entity, invoice_type, name)
    if not pattern:
        return False
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT TOP 1 1 FROM dbo.tbl_Purchase_Tracker WHERE BatchName LIKE ?",
            pattern)
        return cur.fetchone() is not None
    finally:
        conn.close()


def template_incomplete_batches(entity, invoice_type, name):
    """Every batch this template has ever produced whose status isn't
    COMPLETED yet, as [{"batch": name, "status": status}] - same
    per-batch status list_batches/the Dashboard shows (see
    _current_batch_status) - plus any file still sitting unprocessed in
    its Input folder (see _template_pending_input_files). Used to block
    deactivating a template until every PDF it's ever received has
    actually reached Completed first.
    Sample: template_incomplete_batches('PT', 'PART', 'Chennai')"""
    ensure_menu_schema()
    incomplete = []
    for file_name in _template_pending_input_files(entity, invoice_type, name):
        incomplete.append({"batch": f"{file_name} (in Input, not yet processed)",
                            "status": "NOT PROCESSED"})

    pattern = _template_batch_name_pattern(entity, invoice_type, name)
    if not pattern:
        return incomplete
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT BatchName FROM dbo.tbl_Purchase_Tracker WHERE BatchName LIKE ?",
            pattern)
        for (batch_name,) in cur.fetchall():
            status = _current_batch_status(cur, batch_name)
            if status != "COMPLETED":
                incomplete.append({"batch": batch_name, "status": status})
        return incomplete
    finally:
        conn.close()


def save_template(entity, name, template_key, po_format, static, user_id=None, invoice_type=None,
                   old_template_key=None, allow_scanned_pdfs=False, gst_unregistered=False):
    """Upsert one template header and MERGE its static values in bulk.
    `old_template_key`, when given and different from `template_key`, is a
    RENAME: the row is found by the OLD key and its Name/TemplateKey are
    updated in place (see usp_SaveTemplate's own comment) instead of this
    becoming a new template. `allow_scanned_pdfs`: whether a scanned/
    photocopied invoice under this template is OCR-extracted instead of
    rejected outright.
    Sample: save_template('SPR', 'Bosch', 'SPR\\PART\\Bosch', 'SPRPUR/2026/', {'Purchase Header': {'Location_Code': 'CHN'}}, 7, 'PART')"""
    ensure_menu_schema()
    rows = [
        (sheet, col, (val if val not in (None, "") else None))
        for sheet, vals in (static or {}).items()
        for col, val in (vals or {}).items()
        if col
    ]
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_SaveTemplate ?, ?, ?, ?, ?, ?, ?, ?, ?, ?",
            entity, name, template_key, (po_format or None), rows, user_id, invoice_type,
            old_template_key if old_template_key and old_template_key != template_key else None,
            1 if allow_scanned_pdfs else 0,
            1 if gst_unregistered else 0,
        )
        conn.commit()
    finally:
        conn.close()


def delete_template(template_key, user_id=None):
    """Soft-delete a template (header + static values). Returns True if a
    template was deactivated.
    Sample: delete_template('SPR\\Bosch', 7)"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_DeleteTemplate ?, ?", template_key, user_id)
        row = cur.fetchone()
        conn.commit()
        ok = bool(row and row[0])
        if ok:
            log_event("TEMPLATE_DEACTIVATED", entity="TEMPLATE", invoice_no=template_key,
                      user_id=user_id, detail=f"Template deactivated: {template_key}")
        return ok
    finally:
        conn.close()


def invoice_filenames_for_delete(batch_name=None):
    """FileName for every active (IsDeleted=0) tracker row about to be
    soft-deleted - captured BEFORE usp_SoftDeleteBatch/usp_SoftDeleteAllBatches
    runs, since that proc's own IsDeleted=1 update means a query made AFTER
    it would find nothing (every other read path already filters IsDeleted).
    batch_name=None scopes to every batch (Delete All); otherwise the exact
    same WHERE predicate usp_SoftDeleteBatch itself uses, so the file list
    and the proc's own affected-row count agree.
    Sample: invoice_filenames_for_delete('PIIPS_Batch_20260722_101500')"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        if batch_name:
            cur.execute(
                "SELECT FileName FROM dbo.tbl_Purchase_Tracker "
                "WHERE ISNULL(IsDeleted, 0) = 0 AND FileName IS NOT NULL AND BatchName = ?",
                batch_name)
        else:
            cur.execute(
                "SELECT FileName FROM dbo.tbl_Purchase_Tracker "
                "WHERE ISNULL(IsDeleted, 0) = 0 AND FileName IS NOT NULL")
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def _move_deleted_files(filenames, batch_name=None):
    """Best-effort: move each now-soft-deleted invoice's PDF into the
    DELETED status folder (same move-on-flag-change pattern already used by
    set_excluded), same convention as everywhere else in this file - one
    file's failure is logged and skipped, never raised, so it can't turn a
    successful delete into a half-applied one."""
    import traceback
    from backend.db import config_store
    for fn in filenames or []:
        try:
            dest = config_store.move_pdf_to_status(fn, "DELETED")
            if not dest:
                log_event("DELETE_FILE_MOVE_FAILED", entity="BATCH", batch=batch_name,
                          file_name=fn, detail="PDF not found on disk during delete")
        except Exception:  # noqa: BLE001 - one bad file must not undo the delete
            traceback.print_exc()


def soft_delete_batch(batch_name, user_id=None):
    """Soft-delete one batch (Dashboard's per-batch trash icon, Super Admin
    only): marks every tbl_Purchase_Tracker row under this BatchName
    IsDeleted=1 rather than removing any record - usp_ListBatches then
    excludes it from the Dashboard entirely - and best-effort moves each
    affected PDF into the DELETED status folder (see _move_deleted_files).
    Returns the number of tracker rows affected (0 if the batch doesn't
    exist or was already deleted).
    Sample: soft_delete_batch('PIIPS_Batch_20260722_101500', 7)"""
    ensure_menu_schema()
    filenames = invoice_filenames_for_delete(batch_name)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_SoftDeleteBatch ?, ?", batch_name, user_id)
        row = cur.fetchone()
        conn.commit()
        affected = (row[0] if row else 0) or 0
        if affected:
            log_event("BATCH_DELETED", entity="BATCH", batch=batch_name,
                      user_id=user_id, detail=f"Batch deleted: {batch_name}")
            _move_deleted_files(filenames, batch_name)
        return affected
    finally:
        conn.close()


def soft_delete_all_batches(user_id=None):
    """Soft-delete every batch currently on the Dashboard (the "Delete All"
    button, Super Admin only) - same mechanism as soft_delete_batch, just
    unscoped, including the best-effort move of every affected PDF into the
    DELETED status folder. Returns the number of tracker rows affected.
    Sample: soft_delete_all_batches(7)"""
    ensure_menu_schema()
    filenames = invoice_filenames_for_delete()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_SoftDeleteAllBatches ?", user_id)
        row = cur.fetchone()
        conn.commit()
        affected = (row[0] if row else 0) or 0
        if affected:
            log_event("ALL_BATCHES_DELETED", entity="BATCH",
                      user_id=user_id, detail=f"All batches deleted ({affected} invoice(s))")
            _move_deleted_files(filenames)
        return affected
    finally:
        conn.close()


def migrate_menu_json(base_dir):
    """One-time seed of the menu tables from the legacy JSON files, then
    delete the files. Safe to call repeatedly: MERGE is idempotent and a
    missing file is skipped.
    Sample: migrate_menu_json('D:/WorkSpace/Projects/Python/PIIPS/data')"""
    import json

    ensure_menu_schema()

    cpath = os.path.join(base_dir, "columns.json")
    if os.path.exists(cpath):
        with open(cpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            save_sheet_columns(data, None)
        os.remove(cpath)

    mpath = os.path.join(base_dir, "mapping.json")
    if os.path.exists(mpath):
        with open(mpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            save_field_mapping(data, None)
        os.remove(mpath)

    tpath = os.path.join(base_dir, "templates.json")
    if os.path.exists(tpath):
        with open(tpath, "r", encoding="utf-8") as f:
            data = json.load(f)
        static_values = (
            data.get("Static_Values", {}) if isinstance(data, dict) else {}
        )
        for key, entry in (static_values or {}).items():
            entity, _, name = key.partition("\\")
            # Legacy keys never carried an invoice type; default to PART
            # (the only invoice type processed historically) and extend
            # the key to the new entity\invoice_type\name shape.
            key = f"{entity}\\PART\\{name}"
            po = (entry or {}).get("PO_Number_Format", "")
            static = {
                sheet: (entry or {}).get(sheet, {})
                for sheet in ("Purchase Header", "Purchase Line", "Reservation Entry")
            }
            save_template(entity, name, key, po, static, None, "PART")
        os.remove(tpath)


def migrate_template_invoice_type():
    """One-time backfill for templates saved before the InvoiceType column
    existed: default them to PART (the only invoice type processed so far),
    extend TemplateKey to entity\\PART\\name, and physically move their real
    Input/Output folders on disk to include the PART segment. Idempotent
    (only rows with InvoiceType IS NULL are touched) and best-effort: a
    problem moving one template's folder must not block the others or the
    caller.
    Sample: migrate_template_invoice_type()"""
    import shutil
    from backend.db import config_store

    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT Id, Entity, Name FROM dbo.tbl_Template "
            "WHERE InvoiceType IS NULL"
        )
        rows = cur.fetchall()
        if not rows:
            return

        folders = config_store.folders(create=False)
        bases = [folders[k] for k in ("input", "output") if folders.get(k)]

        for tid, entity, name in rows:
            parts = [p for p in (name or "").replace("\\", "/").split("/") if p]
            for base in bases:
                try:
                    old_folder = os.path.join(base, entity, *parts)
                    new_folder = os.path.join(base, entity, "PART", *parts)
                    if os.path.isdir(old_folder) and not os.path.exists(new_folder):
                        os.makedirs(os.path.dirname(new_folder), exist_ok=True)
                        shutil.move(old_folder, new_folder)
                except OSError:
                    import traceback
                    traceback.print_exc()

            new_key = f"{entity}\\PART\\{name}"
            try:
                cur.execute(
                    "UPDATE dbo.tbl_Template SET InvoiceType = 'PART', "
                    "TemplateKey = ? WHERE Id = ?",
                    new_key, tid,
                )
                conn.commit()
            except Exception:  # noqa: BLE001 - keep migrating the rest
                import traceback
                traceback.print_exc()
    finally:
        conn.close()


def init_status_table():
    """Create tbl_status if missing and seed the status values (idempotent).
    Sample: init_status_table()"""
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.execute(
            """
            IF NOT EXISTS (
                SELECT 1 FROM sys.tables WHERE name = 'tbl_status'
            )
            CREATE TABLE tbl_status (
                StatusId   INT IDENTITY(1,1) PRIMARY KEY,
                StatusName NVARCHAR(150) NOT NULL UNIQUE
            )
            """
        )
        conn.commit()

        for name in STATUS_VALUES:
            cur.execute(
                """
                IF NOT EXISTS (SELECT 1 FROM tbl_status WHERE StatusName = ?)
                    INSERT INTO tbl_status (StatusName) VALUES (?)
                """,
                name, name,
            )
        conn.commit()

        # DisplayOrder decouples the Dashboard's "Status breakdown" bar
        # order (and anywhere else that wants a logical, not historical,
        # order) from StatusId - StatusId is an IDENTITY, permanently
        # fixed to whenever a status was first seeded on THIS database, so
        # a status added later can never sort between two earlier ones by
        # StatusId alone, no matter where it sits in STATUS_VALUES.
        # Re-synced from STATUS_VALUES' own order on every startup, so
        # re-ordering that Python list is always enough going forward.
        cur.execute(
            "IF COL_LENGTH('dbo.tbl_status', 'DisplayOrder') IS NULL "
            "ALTER TABLE dbo.tbl_status ADD DisplayOrder INT NULL"
        )
        conn.commit()
        for i, name in enumerate(STATUS_VALUES):
            cur.execute(
                "UPDATE tbl_status SET DisplayOrder = ? WHERE StatusName = ?",
                i, name,
            )
        conn.commit()

        cur.execute("SELECT StatusId, StatusName FROM tbl_status ORDER BY DisplayOrder")
        return [(r[0], r[1]) for r in cur.fetchall()]
    finally:
        conn.close()


def init_usertype_table():
    """Create tbl_UserType if missing and seed the user types (idempotent).
    Sample: init_usertype_table()"""
    conn = get_connection()
    try:
        cur = conn.cursor()

        cur.execute(
            """
            IF NOT EXISTS (
                SELECT 1 FROM sys.tables WHERE name = 'tbl_UserType'
            )
            CREATE TABLE tbl_UserType (
                UserTypeId   INT IDENTITY(1,1) PRIMARY KEY,
                UserTypeName NVARCHAR(100) NOT NULL UNIQUE
            )
            """
        )
        conn.commit()

        for name in USER_TYPE_VALUES:
            cur.execute(
                """
                IF NOT EXISTS (SELECT 1 FROM tbl_UserType WHERE UserTypeName = ?)
                    INSERT INTO tbl_UserType (UserTypeName) VALUES (?)
                """,
                name, name,
            )
        conn.commit()

        cur.execute("SELECT UserTypeId, UserTypeName FROM tbl_UserType ORDER BY UserTypeId")
        return [(r[0], r[1]) for r in cur.fetchall()]
    finally:
        conn.close()


def init_user_table():
    """Create tbl_User if missing and add the audit / status columns.
    Sample: init_user_table()"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            IF NOT EXISTS (
                SELECT 1 FROM sys.tables WHERE name = 'tbl_user'
            )
            CREATE TABLE tbl_User (
                UserId     INT IDENTITY(1,1) PRIMARY KEY,
                UserName   NVARCHAR(100) NOT NULL UNIQUE,
                UserTypeID INT NOT NULL
                    CONSTRAINT FK_tbl_user_UserType
                    REFERENCES tbl_UserType(UserTypeId),
                Password   NVARCHAR(256) NOT NULL
            )
            """
        )
        conn.commit()

        cur.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('tbl_user')")
        existing = {r[0] for r in cur.fetchall()}

        adds = {
            "IsActive": "BIT NOT NULL DEFAULT 1",
            "CreatedById": "INT NULL",
            "CreatedDatetime": "DATETIME NULL DEFAULT GETDATE()",
            "LastModifiedById": "INT NULL",
            "LastModifiedDatetime": "DATETIME NULL",
            "Email": "NVARCHAR(200) NULL",
            "FullName": "NVARCHAR(200) NULL",
            "MustChangePassword": "BIT NOT NULL DEFAULT 0",
            "LastLoginDatetime": "DATETIME NULL",
            "LastLogoutDatetime": "DATETIME NULL",
            "IsLoggedIn": "BIT NOT NULL DEFAULT 0",
            "LastSeenDatetime": "DATETIME NULL",
        }
        for col, ddl in adds.items():
            if col not in existing:
                cur.execute(f"ALTER TABLE tbl_user ADD {_q(col)} {ddl}")
        conn.commit()

        cur.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('tbl_user')")
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def init_mail_settings_table():
    """Create tbl_MailSettings if missing and seed the one SMTP settings
    row (idempotent - never overwrites an existing row, only inserts when
    the table is empty). Sample: init_mail_settings_table()"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            IF NOT EXISTS (
                SELECT 1 FROM sys.tables WHERE name = 'tbl_MailSettings'
            )
            CREATE TABLE tbl_MailSettings (
                SettingID INT IDENTITY(31,1) PRIMARY KEY,
                UserName  NVARCHAR(100) NULL,
                EmailID   NVARCHAR(200) NULL,
                Password  NVARCHAR(500) NULL,
                SMTPHost  NVARCHAR(200) NULL,
                SMTPPort  INT NULL
            )
            """
        )
        conn.commit()

        cur.execute("SELECT COUNT(*) FROM tbl_MailSettings")
        if cur.fetchone()[0] == 0:
            cur.execute(
                "INSERT INTO tbl_MailSettings (UserName, EmailID, Password, SMTPHost, SMTPPort) "
                "VALUES (?, ?, ?, ?, ?)",
                "SF APP", "sfapp@precisionit.co.in", secret_store.protect(""),
                "mail.precisionit.co.in", 587,
            )
            conn.commit()
    finally:
        conn.close()


# The one account guaranteed to always exist, with a FIXED password that can
# never be changed (reset_password refuses it, and every start restores it) and
# no email/forced-change requirement, so it can never be locked out by
# mail-server misconfiguration. Any number of other
# Super Admins may also exist (created normally, with email + a generated
# password like everyone else) - this is just the always-available default.
DEFAULT_SUPER_ADMIN_USERNAME = "Sadmin"
DEFAULT_SUPER_ADMIN_PASSWORD = "Sadmin@2026"


def ensure_default_super_admin():
    """Seed the default 'Sadmin' account if it doesn't exist yet. Idempotent.
    Sample: ensure_default_super_admin()"""
    init_user_table()
    init_usertype_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT Password, IsActive, MustChangePassword FROM tbl_user WHERE UserName = ?",
                    DEFAULT_SUPER_ADMIN_USERNAME)
        existing = cur.fetchone()
        if existing:
            # Sadmin's password is FIXED (DEFAULT_SUPER_ADMIN_PASSWORD): whatever
            # happened to it - a forgot-password mail, an old reset - it is put
            # back on every start, active and with no forced change.
            if (not verify_password(DEFAULT_SUPER_ADMIN_PASSWORD, existing[0] or "")
                    or not existing[1] or existing[2]):
                cur.execute(
                    "UPDATE tbl_user SET Password = ?, IsActive = 1, MustChangePassword = 0 "
                    "WHERE UserName = ?",
                    hash_password(DEFAULT_SUPER_ADMIN_PASSWORD), DEFAULT_SUPER_ADMIN_USERNAME)
                conn.commit()
            return
        cur.execute("SELECT UserTypeId FROM tbl_UserType WHERE UserTypeName = 'Super Admin'")
        row = cur.fetchone()
        if not row:
            return
        cur.execute(
            "INSERT INTO tbl_user (UserName, UserTypeID, Password, Email, MustChangePassword, IsActive, CreatedDatetime) "
            "VALUES (?, ?, ?, NULL, 0, 1, GETDATE())",
            DEFAULT_SUPER_ADMIN_USERNAME, row[0], hash_password(DEFAULT_SUPER_ADMIN_PASSWORD),
        )
        conn.commit()
    finally:
        conn.close()


# The default Viewer account, seeded the same always-available way as
# Sadmin above - so it exists on every environment (Local/UAT/Live each
# have their own separate database; nothing about a user account travels
# with a Publish, which only ever copies code) without a Super Admin
# having to manually recreate it on each one.
DEFAULT_VIEWER_USERNAME = "PBV0030"
DEFAULT_VIEWER_PASSWORD = "PIIPS@2026"


def ensure_default_viewer():
    """Seed the default 'PBV0030' Viewer account if it doesn't exist yet.
    Idempotent. Sample: ensure_default_viewer()"""
    init_user_table()
    init_usertype_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM tbl_user WHERE UserName = ?", DEFAULT_VIEWER_USERNAME)
        if cur.fetchone():
            return
        cur.execute("SELECT UserTypeId FROM tbl_UserType WHERE UserTypeName = 'Viewer'")
        row = cur.fetchone()
        if not row:
            return
        cur.execute(
            "INSERT INTO tbl_user (UserName, UserTypeID, Password, Email, MustChangePassword, IsActive, CreatedDatetime) "
            "VALUES (?, ?, ?, NULL, 0, 1, GETDATE())",
            DEFAULT_VIEWER_USERNAME, row[0], hash_password(DEFAULT_VIEWER_PASSWORD),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Announcements (Super Admin only) - site-wide notices shown to every
# logged-in user until EndDateTime passes or a Super Admin stops one early.
# ---------------------------------------------------------------------------

def init_announcement_table():
    """Create tbl_Announcement if missing. Sample: init_announcement_table()"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            IF NOT EXISTS (
                SELECT 1 FROM sys.tables WHERE name = 'tbl_Announcement'
            )
            CREATE TABLE tbl_Announcement (
                Id              INT IDENTITY(1,1) PRIMARY KEY,
                Title           NVARCHAR(200) NOT NULL,
                BodyText        NVARCHAR(MAX) NULL,
                ImagePath       NVARCHAR(500) NULL,
                VideoUrl        NVARCHAR(500) NULL,
                EndDateTime     DATETIME NOT NULL,
                IsActive        BIT NOT NULL DEFAULT 1,
                CreatedById     INT NULL,
                CreatedDatetime DATETIME NOT NULL DEFAULT GETDATE(),
                StoppedById     INT NULL,
                StoppedDatetime DATETIME NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def create_announcement(title, body_text, image_path, video_url, end_datetime, created_by=None):
    """Create an announcement. Sample:
    create_announcement('Maintenance', 'Down 10-11 PM', None, None, '2026-08-20 22:00:00', 11)"""
    init_announcement_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO tbl_Announcement "
            "(Title, BodyText, ImagePath, VideoUrl, EndDateTime, IsActive, CreatedById, CreatedDatetime) "
            "OUTPUT INSERTED.Id "
            "VALUES (?, ?, ?, ?, ?, 1, ?, GETDATE())",
            title, body_text, image_path, video_url, end_datetime, created_by,
        )
        new_id = cur.fetchone()[0]
        conn.commit()
        return new_id
    finally:
        conn.close()


def list_announcements():
    """Every announcement, newest first (Super Admin management view).
    Sample: list_announcements()"""
    init_announcement_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT Id, Title, BodyText, ImagePath, VideoUrl, EndDateTime, IsActive, "
            "CreatedById, CreatedDatetime, StoppedById, StoppedDatetime "
            "FROM tbl_Announcement ORDER BY Id DESC"
        )
        cols = [d[0] for d in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            d["IsActive"] = bool(d["IsActive"])
            for k in ("EndDateTime", "CreatedDatetime", "StoppedDatetime"):
                if d.get(k) is not None:
                    d[k] = str(d[k])
            out.append(d)
        return out
    finally:
        conn.close()


def get_active_announcements():
    """Announcements every logged-in user should currently see: IsActive
    and not yet past EndDateTime. Sample: get_active_announcements()"""
    init_announcement_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT Id, Title, BodyText, ImagePath, VideoUrl, EndDateTime "
            "FROM tbl_Announcement WHERE IsActive = 1 AND EndDateTime > GETDATE() "
            "ORDER BY Id DESC"
        )
        cols = [d[0] for d in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            d["EndDateTime"] = str(d["EndDateTime"])
            out.append(d)
        return out
    finally:
        conn.close()


def stop_announcement(announcement_id, user_id=None):
    """Deactivate an announcement immediately (Super Admin). Sample:
    stop_announcement(3, 11)"""
    init_announcement_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE tbl_Announcement SET IsActive = 0, StoppedById = ?, StoppedDatetime = GETDATE() "
            "WHERE Id = ?",
            user_id, announcement_id,
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Password hashing (stdlib PBKDF2-SHA256)
# ---------------------------------------------------------------------------

def hash_password(password):
    """Hash a plaintext password with PBKDF2-SHA256 for storage. Sample: hash_password('S3cret!')"""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return "pbkdf2_sha256$100000$" + binascii.hexlify(salt).decode() + "$" + binascii.hexlify(dk).decode()


def verify_password(password, stored):
    """Check a plaintext password against a stored PBKDF2 hash. Sample: verify_password('S3cret!', stored_hash)"""
    try:
        _algo, iters, salt_hex, hash_hex = stored.split("$")
        salt = binascii.unhexlify(salt_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters))
        return binascii.hexlify(dk).decode() == hash_hex
    except (ValueError, AttributeError):
        return False


_SPECIAL_CHARS = "!@#$%^&*()-_=+[]{};:,.<>?/"
_PASSWORD_MIN_LEN = 5


def validate_password_policy(password):
    """Raise ValueError with a specific message unless `password` has at
    least one uppercase, one lowercase, one digit, one special character,
    and is at least 5 characters long. Sample: validate_password_policy('Ab1!x')"""
    password = password or ""
    if len(password) < _PASSWORD_MIN_LEN:
        raise ValueError(f"Password must be at least {_PASSWORD_MIN_LEN} characters long.")
    if not any(c.isupper() for c in password):
        raise ValueError("Password must contain at least one uppercase letter.")
    if not any(c.islower() for c in password):
        raise ValueError("Password must contain at least one lowercase letter.")
    if not any(c.isdigit() for c in password):
        raise ValueError("Password must contain at least one number.")
    if not any(c in _SPECIAL_CHARS for c in password):
        raise ValueError("Password must contain at least one special character.")


def generate_temp_password(length=10):
    """A random password that satisfies validate_password_policy by
    construction. Sample: generate_temp_password()"""
    length = max(length, _PASSWORD_MIN_LEN)
    required = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice(_SPECIAL_CHARS),
    ]
    pool = string.ascii_letters + string.digits + _SPECIAL_CHARS
    required += [secrets.choice(pool) for _ in range(length - len(required))]
    secrets.SystemRandom().shuffle(required)
    return "".join(required)


# ---------------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------------

def list_user_types():
    """List the available user types as [{"id", "name"}]. Sample: list_user_types()"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ListUserTypes")
        return [{"id": r[0], "name": r[1]} for r in cur.fetchall()]
    finally:
        conn.close()


def list_users():
    """List all users with their type, status and audit fields. Sample: list_users()"""
    init_user_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_ListUsers")
        cols = [d[0] for d in cur.description]
        users = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            d["IsActive"] = bool(d.get("IsActive"))
            d["MustChangePassword"] = bool(d.get("MustChangePassword"))
            for k in ("CreatedDatetime", "LastModifiedDatetime"):
                if d.get(k) is not None:
                    d[k] = str(d[k])
            users.append(d)
        # Whether a pending initial password really is the username: an admin
        # may have set a different one, and the screen must not show the
        # username then. Only the yes/no leaves this function, never the hash.
        cur.execute("SELECT UserId, Password FROM dbo.tbl_user WHERE MustChangePassword = 1")
        hashes = {r[0]: r[1] or "" for r in cur.fetchall()}
        for d in users:
            d["InitialPasswordIsUserName"] = bool(
                d["MustChangePassword"] and verify_password(d["UserName"], hashes.get(d["UserId"], "")))
        return users
    finally:
        conn.close()


def create_user(username, user_type_id, email, created_by=None, password=None, force_change=None, full_name=None):
    """Create a user (raises if the name exists). Normally a system-
    generated temporary password is used and returned so the caller can
    email it. `password`: an admin-assigned password instead of an
    auto-generated one - used for a Viewer account, which is set up
    directly by a Super Admin rather than through the email-a-temp-
    password flow (see api_create_user). Whichever password was actually
    used is returned; it is not persisted anywhere in plaintext.
    `full_name`: optional, purely informational.
    Sample: create_user('jsmith', 1, 'jsmith@precisionit.co.in', 7)"""
    init_user_table()
    ensure_menu_schema()
    temp_password = password or generate_temp_password()
    # An admin-assigned password (Viewer accounts) is meant to be the
    # persistent credential the admin just chose, not a placeholder - don't
    # force a change on first login the way the emailed-temp-password flow
    # does.
    # `force_change` overrides that: the "initial password = username" flow
    # passes an admin-known password AND still forces a change at first login.
    must_change = (password is None) if force_change is None else bool(force_change)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_CreateUser ?, ?, ?, ?, ?, ?, ?",
            username, user_type_id, hash_password(temp_password), email, created_by,
            1 if must_change else 0, (full_name or "").strip() or None,
        )
        row = cur.fetchone()
        conn.commit()
        if row and row[0] == -1:
            raise ValueError(f"User '{username}' already exists.")
    finally:
        conn.close()
    return temp_password


def get_user(username):
    """Fetch one user (incl. password hash) by name, or None. Sample: get_user('jsmith')"""
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetUserByName ?", username)
        r = cur.fetchone()
        if not r:
            return None
        return {
            "UserId": r[0], "UserName": r[1], "UserTypeID": r[2],
            "UserTypeName": r[3], "Password": r[4], "IsActive": bool(r[5]),
            "Email": r[6], "MustChangePassword": bool(r[7]),
        }
    finally:
        conn.close()


def get_users_by_email(email):
    """EVERY user registered with this email (several accounts may share one
    address), case-insensitive; [] when none. Sample: get_users_by_email('a@b.co')"""
    if not (email or "").strip():
        return []
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName, u.Password, u.IsActive, "
            "u.Email, u.MustChangePassword FROM dbo.tbl_user u "
            "LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId "
            "WHERE LOWER(LTRIM(RTRIM(u.Email))) = LOWER(LTRIM(RTRIM(?))) ORDER BY u.UserName",
            email)
        return [{
            "UserId": r[0], "UserName": r[1], "UserTypeID": r[2],
            "UserTypeName": r[3], "Password": r[4], "IsActive": bool(r[5]),
            "Email": r[6], "MustChangePassword": bool(r[7]),
        } for r in cur.fetchall()]
    finally:
        conn.close()


def get_user_by_email(email):
    """Fetch one user by email, or None. Sample: get_user_by_email('jsmith@precisionit.co.in')"""
    if not email:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetUserByEmail ?", email)
        r = cur.fetchone()
        if not r:
            return None
        return {
            "UserId": r[0], "UserName": r[1], "UserTypeID": r[2],
            "UserTypeName": r[3], "Password": r[4], "IsActive": bool(r[5]),
            "Email": r[6], "MustChangePassword": bool(r[7]),
        }
    finally:
        conn.close()


def get_user_by_id(user_id):
    """Fetch one user by id, or None. Sample: get_user_by_id(12)"""
    if not user_id:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT u.UserId, u.UserName, u.UserTypeID, t.UserTypeName, "
            "u.Password, u.IsActive, u.Email, u.MustChangePassword "
            "FROM dbo.tbl_user u "
            "LEFT JOIN dbo.tbl_UserType t ON u.UserTypeID = t.UserTypeId "
            "WHERE u.UserId = ?",
            user_id,
        )
        r = cur.fetchone()
        if not r:
            return None
        return {
            "UserId": r[0], "UserName": r[1], "UserTypeID": r[2],
            "UserTypeName": r[3], "Password": r[4], "IsActive": bool(r[5]),
            "Email": r[6], "MustChangePassword": bool(r[7]),
        }
    finally:
        conn.close()


def get_user_role(user_id):
    """Return {"role": UserTypeName, "active": bool} for a user id, or None.
    Sample: get_user_role(12)"""
    if not user_id:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetUserRole ?", user_id)
        r = cur.fetchone()
        if not r:
            return None
        return {"role": r[0], "active": bool(r[1])}
    finally:
        conn.close()


def get_username_and_role(user_id):
    """{"username", "role"} for a user id, or None. Used to stamp who
    downloaded a manual PDF. Sample: get_username_and_role(12)"""
    if not user_id:
        return None
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT u.UserName, ut.UserTypeName FROM dbo.tbl_User u "
            "LEFT JOIN dbo.tbl_UserType ut ON ut.UserTypeId = u.UserTypeID "
            "WHERE u.UserId = ?",
            user_id,
        )
        r = cur.fetchone()
        if not r:
            return None
        return {"username": r[0], "role": r[1] or ""}
    finally:
        conn.close()


def authenticate(username, password):
    """Return the user dict on success, or None on failure/inactive.
    Sample: authenticate('jsmith', 'S3cret!')"""
    u = get_user(username)
    if not u or not u["IsActive"]:
        return None
    if not verify_password(password, u["Password"] or ""):
        return None
    return {
        "user_id": u["UserId"],
        "username": u["UserName"],
        "user_type": u["UserTypeName"],
        "user_type_id": u["UserTypeID"],
        "must_change_password": u["MustChangePassword"],
    }


def reset_password(username, new_password, force_change=False, modified_by=None, check_policy=True):
    """Set a new hashed password for a user, validated against the password
    policy. `force_change=True` also flags the account so the user must set
    their own password on next login (used by user creation and the
    forgot-password flow; a normal self-service change passes False to
    clear the flag). `check_policy=False` skips the complexity rules - only
    for the initial "password = username" credential, which the user must
    replace (under the full policy) at their first login.
    Sample: reset_password('jsmith', 'N3wPass!1', True, 7)"""
    if (username or "").strip().lower() == DEFAULT_SUPER_ADMIN_USERNAME.lower():
        raise ValueError(
            f"The password of '{DEFAULT_SUPER_ADMIN_USERNAME}' is fixed and can't be changed.")
    if check_policy:
        validate_password_policy(new_password)
    init_user_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_ResetPassword ?, ?, ?, ?",
            username, hash_password(new_password), 1 if force_change else 0, modified_by,
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else 0
    finally:
        conn.close()


def set_user_active(user_id, is_active, modified_by=None):
    """Activate or deactivate (soft-delete) a user. Sample: set_user_active(12, False, 7)"""
    init_user_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_SetUserActive ?, ?, ?",
            user_id, 1 if is_active else 0, modified_by,
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else 0
    finally:
        conn.close()


def set_user_type(user_id, user_type_id, modified_by=None):
    """Change an existing user's role (see app.py's /api/users/change-type
    for who's allowed to call this on whom). Sample: set_user_type(12, 1, 7)"""
    init_user_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_SetUserType ?, ?, ?",
            user_id, user_type_id, modified_by,
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else 0
    finally:
        conn.close()


def update_user(user_id, full_name, email, user_type_id, new_password=None, force_change=True, modified_by=None):
    """Update an existing user's name, email, type and (only when given)
    password, in one statement. Permission and password rules are checked by
    the caller (app.py's /api/users/update).
    Sample: update_user(12, 'J Smith', 'jsmith@precisionit.co.in', 1, None, True, 7)"""
    init_user_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_UpdateUser ?, ?, ?, ?, ?, ?, ?",
            user_id, full_name or None, email or None, user_type_id,
            hash_password(new_password) if new_password else None,
            1 if force_change else 0, modified_by,
        )
        row = cur.fetchone()
        conn.commit()
        return row[0] if row else 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Mail server settings
# ---------------------------------------------------------------------------

def get_mail_settings():
    """The single SMTP settings row, with Password decrypted, or None if
    not yet initialized. Sample: get_mail_settings()"""
    init_mail_settings_table()
    ensure_menu_schema()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("EXEC dbo.usp_GetMailSettings")
        r = cur.fetchone()
        if not r:
            return None
        return {
            "SettingID": r[0], "UserName": r[1], "EmailID": r[2],
            "Password": secret_store.unprotect(r[3] or ""),
            "SMTPHost": r[4], "SMTPPort": r[5],
        }
    finally:
        conn.close()


def save_mail_settings(username, email, password, smtp_host, smtp_port):
    """Update the single SMTP settings row. `password=None` keeps the
    current (encrypted) password unchanged. Sample:
    save_mail_settings('SF APP', 'sfapp@precisionit.co.in', 'S3cret!', 'mail.precisionit.co.in', 587)"""
    init_mail_settings_table()
    ensure_menu_schema()
    current = get_mail_settings()
    if password is None:
        password_enc = secret_store.protect(current["Password"] if current else "")
    else:
        password_enc = secret_store.protect(password)
    setting_id = current["SettingID"] if current else 31
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "EXEC dbo.usp_SaveMailSettings ?, ?, ?, ?, ?, ?",
            setting_id, username, email, password_enc, smtp_host, smtp_port,
        )
        conn.commit()
    finally:
        conn.close()


# ===========================================================================
# Activity / audit trail: who did what, and when.
# ---------------------------------------------------------------------------
# tbl_Audit_Event holds one row per action on an invoice ("file") or a batch:
# uploaded, processed, buyer order no / NAV vendor code set (automatically from
# the PDF / Service First, or keyed in by hand), every status change (Load,
# Post, Complete, Reject, Exclude, re-check...), batch downloads, and user
# logins/logouts. An automatic value (read from the PDF or fetched from Service
# First) is recorded against whoever STARTED the process, at the process time.
# Logging is best-effort: an audit failure never breaks the action itself.
# ===========================================================================

_audit_ready = False

# tbl_Purchase_Tracker: who / when / from where for the values people ask about.
TRACKER_AUDIT_COLUMNS = [
    ("BuyerOrderByID", "INT NULL"),
    ("BuyerOrderDatetime", "DATETIME NULL"), ("BuyerOrderSource", "NVARCHAR(30) NULL"),
    ("VendorCodeByID", "INT NULL"),
    ("VendorCodeDatetime", "DATETIME NULL"), ("VendorCodeSource", "NVARCHAR(30) NULL"),
    ("LoadedByID", "INT NULL"), ("LoadedDatetime", "DATETIME NULL"),
    ("PostedByID", "INT NULL"), ("PostedDatetime", "DATETIME NULL"),
    ("CompletedByID", "INT NULL"), ("CompletedDatetime", "DATETIME NULL"),
    ("DownloadedByID", "INT NULL"), ("DownloadedDatetime", "DATETIME NULL"),
    ("LastStatusByID", "INT NULL"), ("LastStatusDatetime", "DATETIME NULL"),
]

# The first cut also kept a user-NAME copy next to every ID; the ID + datetime
# pair is enough (the name is one join to tbl_User), so those columns are dropped.
_OBSOLETE_NAME_COLUMNS = [
    ("tbl_Purchase_Tracker", "BuyerOrderByName"), ("tbl_Purchase_Tracker", "VendorCodeByName"),
    ("tbl_Purchase_Tracker", "DownloadedByName"), ("tbl_Purchase_Tracker", "LastStatusByName"),
    ("tbl_BatchDownload", "LastDownloadedByName"),
    ("tbl_Purchase_Header", "BuyerOrderNoUpdatedBy"), ("tbl_Purchase_Header", "NavVendorCodeUpdatedBy"),
    ("tbl_Purchase_Line", "PartDescriptionUpdatedBy"),
    ("tbl_Audit_Event", "UserName"),
]


# Who / when for the two header values people ask about, and for a part
# description edited on Part Description Mapping.
HEADER_AUDIT_COLUMNS = [
    ("BuyerOrderNoUpdatedByID", "INT NULL"), ("BuyerOrderNoUpdatedDatetime", "DATETIME NULL"),
    ("NavVendorCodeUpdatedByID", "INT NULL"), ("NavVendorCodeUpdatedDatetime", "DATETIME NULL"),
]
LINE_AUDIT_COLUMNS = [
    ("PartDescriptionUpdatedByID", "INT NULL"), ("PartDescriptionUpdatedDatetime", "DATETIME NULL"),
]


def _ensure_header_line_audit_columns(cur):
    """Add the who/when columns to tbl_Purchase_Header / tbl_Purchase_Line (once
    they exist - both are created lazily by the first processing run)."""
    for table, cols in (("tbl_Purchase_Header", HEADER_AUDIT_COLUMNS),
                        ("tbl_Purchase_Line", LINE_AUDIT_COLUMNS)):
        cur.execute("SELECT 1 FROM sys.tables WHERE name = ?", table)
        if not cur.fetchone():
            continue
        for col, ddl in cols:
            cur.execute(f"IF COL_LENGTH('dbo.{table}', ?) IS NULL "
                        f"EXEC('ALTER TABLE dbo.{table} ADD [' + ? + '] ' + ?)", col, col, ddl)


def _stamp_header(cur, action, header_id, user_id, name, at):
    """Buyer Order No / NAV Vendor Code who+when on tbl_Purchase_Header itself."""
    if not header_id or action not in ("BUYER_ORDER_SET", "BUYER_ORDER_UPDATED",
                                       "VENDOR_CODE_SET", "VENDOR_CODE_UPDATED"):
        return
    _ensure_header_line_audit_columns(cur)
    prefix = "BuyerOrderNo" if action.startswith("BUYER_ORDER") else "NavVendorCode"
    cur.execute(
        f"UPDATE dbo.tbl_Purchase_Header SET {prefix}UpdatedByID = ?, "
        f"{prefix}UpdatedDatetime = ISNULL(?, GETDATE()) WHERE Id = ?",
        user_id, at, header_id)


def _stamp_tracker(cur, action, header_id, batch, user_id, name, at, to_status, detail):
    """Mirror an audit event onto the tracker row (and tbl_BatchDownload for a
    batch download) so the CURRENT who/when is one SELECT away."""
    src_of = lambda d: "Service First" if "Service First" in (d or "") else "PDF"
    if action in ("BUYER_ORDER_SET", "BUYER_ORDER_UPDATED") and header_id:
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker SET BuyerOrderByID = ?, "
            "BuyerOrderDatetime = ISNULL(?, GETDATE()), BuyerOrderSource = ? WHERE Purchase_Header_ID = ?",
            user_id, at, "MANUAL" if action == "BUYER_ORDER_UPDATED"
            else "FILE NAME" if "from the file name" in (detail or "") else "PDF", header_id)
    elif action in ("VENDOR_CODE_SET", "VENDOR_CODE_UPDATED") and header_id:
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker SET VendorCodeByID = ?, "
            "VendorCodeDatetime = ISNULL(?, GETDATE()), VendorCodeSource = ? WHERE Purchase_Header_ID = ?",
            user_id, at, "MANUAL" if action == "VENDOR_CODE_UPDATED" else src_of(detail), header_id)
    elif action == "BATCH_DOWNLOADED" and batch:
        cur.execute(
            "UPDATE dbo.tbl_Purchase_Tracker SET DownloadedByID = ?, "
            "DownloadedDatetime = ISNULL(?, GETDATE()) WHERE BatchName = ?", user_id, at, batch)
        cur.execute("IF OBJECT_ID('dbo.tbl_BatchDownload') IS NOT NULL "
                    "UPDATE dbo.tbl_BatchDownload SET LastDownloadedByID = ? WHERE BatchName = ?",
                    user_id, batch)
    elif header_id and action in ("STATUS_CHANGED", "REJECTED", "EXCLUDED", "RE_INCLUDED", "PROCESSED"):
        sets, args = ["LastStatusByID = ?", "LastStatusDatetime = ISNULL(?, GETDATE())"], [user_id, at]
        stage = {"LOADED": "Loaded", "POSTED": "Posted", "COMPLETED": "Completed"}.get(to_status or "")
        if stage and action == "STATUS_CHANGED":
            sets += [f"{stage}ByID = ?", f"{stage}Datetime = ISNULL(?, GETDATE())"]
            args += [user_id, at]
        cur.execute("UPDATE dbo.tbl_Purchase_Tracker SET " + ", ".join(sets) +
                    " WHERE Purchase_Header_ID = ?", *args, header_id)


def ensure_audit_table():
    """Create tbl_Audit_Event (+ indexes) once. Sample: ensure_audit_table()"""
    global _audit_ready
    if _audit_ready:
        return
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'tbl_Audit_Event')
            BEGIN
                CREATE TABLE dbo.tbl_Audit_Event (
                    Id                 BIGINT IDENTITY(1,1) PRIMARY KEY,
                    EventDatetime      DATETIME NOT NULL DEFAULT GETDATE(),
                    UserId             INT NULL,
                    Entity             NVARCHAR(10) NOT NULL,       -- INVOICE | BATCH | USER
                    BatchName          NVARCHAR(200) NULL,
                    Purchase_Header_ID INT NULL,
                    FileName           NVARCHAR(400) NULL,
                    InvoiceNo          NVARCHAR(100) NULL,
                    Action             NVARCHAR(40) NOT NULL,
                    FromStatus         NVARCHAR(80) NULL,
                    ToStatus           NVARCHAR(80) NULL,
                    Detail             NVARCHAR(600) NULL
                );
                CREATE INDEX IX_Audit_Header ON dbo.tbl_Audit_Event (Purchase_Header_ID, EventDatetime);
                CREATE INDEX IX_Audit_Batch  ON dbo.tbl_Audit_Event (BatchName, EventDatetime);
                CREATE INDEX IX_Audit_Time   ON dbo.tbl_Audit_Event (EventDatetime);
            END
            """
        )
        # The CURRENT who/when for each thing, kept on the tracker row itself.
        for col, ddl in TRACKER_AUDIT_COLUMNS:
            cur.execute("IF COL_LENGTH('dbo.tbl_Purchase_Tracker', ?) IS NULL "
                        "EXEC('ALTER TABLE dbo.tbl_Purchase_Tracker ADD [' + ? + '] ' + ?)", col, col, ddl)
        for col, ddl in (("LastDownloadedByID", "INT NULL"),
                         ("LastDocNo", "NVARCHAR(100) NULL"),
                         ("LastEntryNo", "NVARCHAR(100) NULL")):
            cur.execute("IF OBJECT_ID('dbo.tbl_BatchDownload') IS NOT NULL AND "
                        "COL_LENGTH('dbo.tbl_BatchDownload', ?) IS NULL "
                        "EXEC('ALTER TABLE dbo.tbl_BatchDownload ADD [' + ? + '] ' + ?)", col, col, ddl)
        _ensure_header_line_audit_columns(cur)
        for table, col in _OBSOLETE_NAME_COLUMNS:
            cur.execute("IF COL_LENGTH('dbo.' + ?, ?) IS NOT NULL EXEC('ALTER TABLE dbo.' + ? + ' DROP COLUMN [' + ? + ']')",
                        table, col, table, col)
        conn.commit()
        _audit_ready = True
    finally:
        conn.close()


def _audit_ctx(cur, header_id):
    """(file name, batch, vendor invoice no, status name, buyer order no) of one
    invoice, for stamping onto an audit row."""
    cur.execute(
        "SELECT pt.FileName, pt.BatchName, s.StatusName, pt.BuyerOrderNo "
        "FROM dbo.tbl_Purchase_Tracker pt LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
        "WHERE pt.Purchase_Header_ID = ?", header_id)
    r = cur.fetchone()
    inv = None
    if _hdr_col(cur, "Vendor Invoice No."):
        cur.execute("SELECT [Vendor Invoice No.] FROM dbo.tbl_Purchase_Header WHERE Id = ?", header_id)
        ir = cur.fetchone()
        inv = ir[0] if ir else None
    if not r:
        return None, None, inv, None, None
    return r[0], r[1], inv, r[2], r[3]


def log_event(action, header_id=None, batch=None, file_name=None, invoice_no=None,
              from_status=None, to_status=None, user_id=None, detail=None,
              entity="INVOICE", at=None, _cur=None):
    """Record one audit row; never raises. A missing user is "System".
    Sample: log_event('BUYER_ORDER_UPDATED', header_id=42, user_id=7,
                      detail='Buyer Order No: (blank) -> SPRPUR/...')"""
    try:
        ensure_audit_table()
        conn = None
        cur = _cur
        if cur is None:
            conn = get_connection()
            cur = conn.cursor()
        try:
            if header_id and (file_name is None or batch is None or invoice_no is None):
                f, b, i, _s, _p = _audit_ctx(cur, header_id)
                file_name = file_name if file_name is not None else f
                batch = batch if batch is not None else b
                invoice_no = invoice_no if invoice_no is not None else i
            name = None     # the ID is what is stored; the name is one join to tbl_User
            cur.execute(
                "INSERT INTO dbo.tbl_Audit_Event (EventDatetime, UserId, Entity, BatchName, "
                "Purchase_Header_ID, FileName, InvoiceNo, Action, FromStatus, ToStatus, Detail) "
                "VALUES (ISNULL(?, GETDATE()), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                at, user_id, entity, batch, header_id, file_name,
                (str(invoice_no)[:100] if invoice_no else None), action,
                from_status, to_status, (detail or "")[:600] or None)
            _stamp_tracker(cur, action, header_id, batch, user_id, name, at, to_status, detail)
            try:
                _stamp_header(cur, action, header_id, user_id, name, at)
            except Exception:  # noqa: BLE001 - the header stamp is a mirror; keep the audit row
                import traceback
                traceback.print_exc()
            if conn is not None:
                conn.commit()
        finally:
            if conn is not None:
                conn.close()
    except Exception:  # noqa: BLE001 - auditing must never break the action
        import traceback
        traceback.print_exc()


def log_processed_batch(batch_name, started_by, started_at):
    """After a processing run saved `batch_name`: one UPLOADED event per invoice
    (by whoever put the file in Input), one PROCESSED event (by whoever clicked
    Start, at that time) and - for a Buyer Order No / NAV vendor code that
    arrived automatically from the PDF or Service First - a BUYER_ORDER_SET /
    VENDOR_CODE_SET event against the person who STARTED the process.
    Idempotent per (invoice, run). Sample: log_processed_batch(name, 7, dt)"""
    try:
        ensure_audit_table()
        conn = get_connection()
        try:
            cur = conn.cursor()
            has_vendor = _hdr_col(cur, "Pay-to Vendor No.")
            has_inv = _hdr_col(cur, "Vendor Invoice No.")
            cur.execute(
                "SELECT pt.Purchase_Header_ID, pt.FileName, s.StatusName, pt.BuyerOrderNo, "
                "pt.InitiatedByID, pt.InitiatedDatetime, it.InvoiceTypeName "
                "FROM dbo.tbl_Purchase_Tracker pt "
                "LEFT JOIN dbo.tbl_status s ON s.StatusId = pt.StatusID "
                "LEFT JOIN dbo.tbl_InvoiceType it ON it.InvoiceTypeId = pt.InvoiceTypeID "
                "WHERE pt.BatchName = ?", batch_name)
            rows = cur.fetchall()
            n = 0
            for hid, fname, status, po, init_by, init_at, itype in rows:
                cur.execute(
                    "SELECT 1 FROM dbo.tbl_Audit_Event WHERE Purchase_Header_ID = ? "
                    "AND Action = 'PROCESSED' AND EventDatetime = ?", hid, started_at)
                if cur.fetchone():
                    continue
                inv = vendor = None
                if has_inv or has_vendor:
                    cols = ", ".join(c for c, ok in (("[Vendor Invoice No.]", has_inv),
                                                     ("[Pay-to Vendor No.]", has_vendor)) if ok)
                    cur.execute(f"SELECT {cols} FROM dbo.tbl_Purchase_Header WHERE Id = ?", hid)
                    hr = cur.fetchone()
                    if hr:
                        vals = list(hr)
                        inv = vals.pop(0) if has_inv else None
                        vendor = vals.pop(0) if has_vendor else None
                common = dict(header_id=hid, batch=batch_name, file_name=fname, invoice_no=inv, _cur=cur)
                if init_by:
                    log_event("UPLOADED", user_id=init_by, at=init_at,
                              detail="File added to the Input folder", **common)
                log_event("PROCESSED", user_id=started_by, at=started_at, to_status=status,
                          detail=f"Processed as {itype or 'invoice'}; status {status}", **common)
                if (po or "").strip():
                    from backend.reading import buyer_order
                    whence = ("typed from the file name"
                              if buyer_order.po_from_filename(fname)[0] == po.strip()
                              else "read automatically from the PDF")
                    log_event("BUYER_ORDER_SET", user_id=started_by, at=started_at,
                              detail=f"Buyer Order No {po} {whence} "
                                     f"(recorded against the person who started the process)", **common)
                if (vendor or "").strip():
                    src = "the PDF" if (itype or "").upper() in ("SERVICE", "EXPENSES") else "Service First"
                    log_event("VENDOR_CODE_SET", user_id=started_by, at=started_at,
                              detail=f"NAV Vendor Code {vendor} taken automatically from {src} "
                                     f"(recorded against the person who started the process)", **common)
                n += 1
            log_event("BATCH_PROCESSED", batch=batch_name, user_id=started_by, at=started_at,
                      entity="BATCH", detail=f"{n} invoice(s) processed", _cur=cur)
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()


def record_part_description_update(purchase_order_no, description, user_id=None, part_no_map_id=None):
    """A part description was corrected on Part Description Mapping: stamp who
    and when on the matching tbl_Purchase_Line rows (this PO's lines whose
    invoice description equals the description that was saved) and add an
    audit event per invoice. Returns {"count": how many lines were stamped,
    "header_ids": the DATA MISMATCH ones among them - the caller
    (app.py's part_description_update_save) re-validates just those against
    Service First, since fixing the description is exactly what a DATA
    MISMATCH invoice was waiting on; any other status is left untouched}.
    Sample: record_part_description_update('SPRPUR/2026/08/12-85974', 'DELL ADAPTER 65W', 7, 1234)"""
    po = (purchase_order_no or "").strip()
    norm = re.sub(r"\s+", " ", (description or "").strip()).lower()
    if not po or not norm:
        return {"count": 0, "header_ids": []}
    try:
        ensure_audit_table()
        conn = get_connection()
        try:
            cur = conn.cursor()
            _ensure_header_line_audit_columns(cur)
            cur.execute(
                "SELECT l.Id, l.Purchase_Header_ID, l.[Description], s.StatusName "
                "FROM dbo.tbl_Purchase_Line l "
                "JOIN dbo.tbl_Purchase_Tracker pt ON pt.Purchase_Header_ID = l.Purchase_Header_ID "
                "JOIN dbo.tbl_Status s ON s.StatusId = pt.StatusID "
                "WHERE LOWER(LTRIM(RTRIM(pt.BuyerOrderNo))) = LOWER(?)", po)
            hits = [(lid, hid, sname) for lid, hid, d, sname in cur.fetchall()
                    if re.sub(r"\s+", " ", (d or "").strip()).lower() == norm]
            for lid, _hid, _sname in hits:
                cur.execute(
                    "UPDATE dbo.tbl_Purchase_Line SET PartDescriptionUpdatedByID = ?, "
                    "PartDescriptionUpdatedDatetime = GETDATE() WHERE Id = ?",
                    user_id, lid)
            for hid in sorted({h for _l, h, _s in hits}):
                log_event("PART_DESCRIPTION_UPDATED", header_id=hid, user_id=user_id, _cur=cur,
                          detail=f"Part description set to '{(description or '').strip()[:200]}' on Part "
                                 f"Description Mapping (Service First part {part_no_map_id})")
            conn.commit()
            mismatch_header_ids = sorted({h for _l, h, sname in hits if (sname or "").upper() == "DATA MISMATCH"})
            return {"count": len(hits), "header_ids": mismatch_header_ids}
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - never breaks the save
        import traceback
        traceback.print_exc()
        return {"count": 0, "header_ids": []}


def get_audit(header_id=None, batch=None, user=None, action=None, entity=None,
              date_from=None, date_to=None, search=None, limit=500):
    """Audit rows, newest first, optionally filtered. `user` matches the user
    name, `search` matches file / invoice no / batch / detail text.
    Sample: get_audit(header_id=42) or get_audit(batch='PIIPS_Batch_...')"""
    ensure_audit_table()
    where, args = [], []
    if header_id:
        where.append("a.Purchase_Header_ID = ?"); args.append(int(header_id))
    if batch:
        where.append("a.BatchName = ?"); args.append(batch)
    if user:
        where.append("u.UserName = ?"); args.append(user)
    if action:
        where.append("a.Action = ?"); args.append(action)
    if entity:
        where.append("a.Entity = ?"); args.append(entity)
    if date_from:
        where.append("a.EventDatetime >= ?"); args.append(date_from)
    if date_to:
        where.append("a.EventDatetime < DATEADD(day, 1, CAST(? AS DATE))"); args.append(date_to)
    if search:
        where.append("(a.FileName LIKE ? OR a.InvoiceNo LIKE ? OR a.BatchName LIKE ? OR a.Detail LIKE ? OR u.UserName LIKE ?)")
        args.extend([f"%{search}%"] * 5)
    sql = ("SELECT TOP (?) a.Id, a.EventDatetime, a.UserId, "
           "ISNULL(COALESCE(NULLIF(u.FullName, ''), u.UserName), 'System') AS UserName, a.Entity, "
           "a.BatchName, a.Purchase_Header_ID, a.FileName, a.InvoiceNo, a.Action, a.FromStatus, a.ToStatus, a.Detail "
           "FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY a.EventDatetime DESC, a.Id DESC")
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, int(limit), *args)
        cols = [d[0] for d in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            d["EventDatetime"] = d["EventDatetime"].strftime("%d-%m-%Y %H:%M:%S") if d["EventDatetime"] else ""
            out.append(d)
        return out
    finally:
        conn.close()


def audit_filter_options():
    """Distinct user names and actions present in the audit log (for the filter
    dropdowns). Sample: audit_filter_options()"""
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT u.UserName FROM dbo.tbl_Audit_Event a JOIN dbo.tbl_User u ON u.UserId = a.UserId ORDER BY 1")
        users = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT DISTINCT Action FROM dbo.tbl_Audit_Event ORDER BY 1")
        return {"users": users, "actions": [r[0] for r in cur.fetchall()]}
    finally:
        conn.close()


def get_user_login_history(user_id, limit=200):
    """One user's own LOGIN/LOGOUT history, newest first - User Management's
    History button (Super Admin only). Entity='USER' audit rows are only
    ever LOGIN/LOGOUT (see login/logout/the idle-session auto-logout, all
    of which log_event with entity='USER'), so no Action filter is needed.
    Sample: get_user_login_history(11)"""
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT TOP (?) Id, EventDatetime, Action, Detail FROM dbo.tbl_Audit_Event "
            "WHERE Entity = 'USER' AND UserId = ? "
            "ORDER BY EventDatetime DESC, Id DESC",
            int(limit), int(user_id))
        rows = cur.fetchall()
        return [{"Id": r[0], "EventDatetime": r[1].strftime("%d-%m-%Y %H:%M:%S") if r[1] else "",
                 "Action": r[2], "Detail": r[3]} for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Login tracking: last login / last logout / currently logged in (Yes/No)
# ---------------------------------------------------------------------------

SESSION_IDLE_MINUTES = 30      # no request for this long -> shown as logged out


def _ensure_login_columns(cur):
    for col, ddl in (("LastLoginDatetime", "DATETIME NULL"), ("LastLogoutDatetime", "DATETIME NULL"),
                     ("IsLoggedIn", "BIT NOT NULL DEFAULT 0"), ("LastSeenDatetime", "DATETIME NULL")):
        cur.execute("IF COL_LENGTH('dbo.tbl_User', ?) IS NULL EXEC('ALTER TABLE dbo.tbl_User ADD [' + ? + '] ' + ?)",
                    col, col, ddl)


def record_login(user_id):
    """Stamp a successful login. Sample: record_login(7)"""
    try:
        conn = get_connection()
        try:
            cur = conn.cursor()
            _ensure_login_columns(cur)
            cur.execute("UPDATE dbo.tbl_User SET LastLoginDatetime = GETDATE(), LastSeenDatetime = GETDATE(), "
                        "IsLoggedIn = 1 WHERE UserId = ?", user_id)
            conn.commit()
        finally:
            conn.close()
        log_event("LOGIN", user_id=user_id, entity="USER", detail="Signed in")
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()


def record_logout(user_id, reason="Signed out"):
    """Stamp a logout. Sample: record_logout(7)"""
    try:
        conn = get_connection()
        try:
            cur = conn.cursor()
            _ensure_login_columns(cur)
            cur.execute("UPDATE dbo.tbl_User SET LastLogoutDatetime = GETDATE(), IsLoggedIn = 0 "
                        "WHERE UserId = ?", user_id)
            conn.commit()
        finally:
            conn.close()
        log_event("LOGOUT", user_id=user_id, entity="USER", detail=reason)
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()


def touch_user(user_id):
    """Note the user is still active (called at most about once a minute per
    user by the API middleware). Sample: touch_user(7)"""
    try:
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute("UPDATE dbo.tbl_User SET LastSeenDatetime = GETDATE() WHERE UserId = ?", user_id)
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def sweep_idle_sessions():
    """Close every session with no request for SESSION_IDLE_MINUTES (browser
    closed / token expired): logged out, logout time = last seen.
    Returns [(UserId, logout_time)]. Sample: sweep_idle_sessions()"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_login_columns(cur)
        conn.commit()
        cur.execute(
            "UPDATE dbo.tbl_User SET IsLoggedIn = 0, LastLogoutDatetime = LastSeenDatetime "
            "OUTPUT inserted.UserId, inserted.LastLogoutDatetime "
            "WHERE IsLoggedIn = 1 AND (LastSeenDatetime IS NULL OR "
            "LastSeenDatetime < DATEADD(minute, ?, GETDATE()))", -SESSION_IDLE_MINUTES)
        timed_out = cur.fetchall()
        conn.commit()
    finally:
        conn.close()
    for uid, at in timed_out:
        log_event("LOGOUT", user_id=uid, entity="USER", at=at, detail="Session timed out (no activity)")
    return timed_out


def user_activity_map():
    """{UserId: {last_login, last_logout, logged_in}} for every user. A session
    with no request for SESSION_IDLE_MINUTES (browser closed, token expired) is
    closed here: shown as logged out, with the last-seen time as its logout
    time. Sample: user_activity_map()"""
    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_login_columns(cur)
        conn.commit()
        cur.execute(
            "UPDATE dbo.tbl_User SET IsLoggedIn = 0, LastLogoutDatetime = LastSeenDatetime "
            "OUTPUT inserted.UserId, inserted.LastLogoutDatetime "
            "WHERE IsLoggedIn = 1 AND (LastSeenDatetime IS NULL OR "
            "LastSeenDatetime < DATEADD(minute, ?, GETDATE()))", -SESSION_IDLE_MINUTES)
        timed_out = cur.fetchall()
        conn.commit()
        cur.execute("SELECT UserId, LastLoginDatetime, LastLogoutDatetime, IsLoggedIn FROM dbo.tbl_User")
        fmt = lambda d: d.strftime("%d-%m-%Y %H:%M:%S") if d else ""
        out = {r[0]: {"last_login": fmt(r[1]), "last_logout": fmt(r[2]), "logged_in": bool(r[3])}
               for r in cur.fetchall()}
    finally:
        conn.close()
    for uid, at in timed_out:
        log_event("LOGOUT", user_id=uid, entity="USER", at=at, detail="Session timed out (no activity)")
    return out


def batch_download_who(batch_names):
    """{batch: {'by', 'at', 'count'}} for the LAST download of each batch,
    from the audit log. Sample: batch_download_who(['PIIPS_Batch_...'])"""
    names = [n for n in (batch_names or []) if n]
    if not names:
        return {}
    ensure_audit_table()
    conn = get_connection()
    try:
        cur = conn.cursor()
        ph = ", ".join("?" for _ in names)
        cur.execute(
            f"SELECT a.BatchName, COALESCE(NULLIF(u.FullName, ''), u.UserName), a.EventDatetime, "
            f"ROW_NUMBER() OVER (PARTITION BY a.BatchName ORDER BY a.EventDatetime DESC, a.Id DESC) rn, "
            f"COUNT(*) OVER (PARTITION BY a.BatchName) cnt "
            f"FROM dbo.tbl_Audit_Event a LEFT JOIN dbo.tbl_User u ON u.UserId = a.UserId "
            f"WHERE a.Action = 'BATCH_DOWNLOADED' AND a.BatchName IN ({ph})", *names)
        out = {r[0]: {"by": r[1] or "System",
                      "at": r[2].strftime("%d-%m-%Y %H:%M:%S") if r[2] else "", "count": r[4]}
               for r in cur.fetchall() if r[3] == 1}
        # A batch downloaded BEFORE downloads were tracked per user has a date
        # in tbl_BatchDownload but no audit row: still show when.
        if _table_exists(cur, "tbl_BatchDownload"):
            cur.execute(
                f"SELECT BatchName, LastDownloadedAt, DownloadCount FROM dbo.tbl_BatchDownload "
                f"WHERE BatchName IN ({ph})", *names)
            for name, at, cnt in cur.fetchall():
                if name not in out:
                    out[name] = {"by": "Not recorded (downloaded before tracking)",
                                 "at": at.strftime("%d-%m-%Y %H:%M:%S") if at else "", "count": cnt}
        return out
    finally:
        conn.close()



if __name__ == "__main__":
    for sid, sname in init_status_table():
        print(f"{sid:>3}  {sname}")
