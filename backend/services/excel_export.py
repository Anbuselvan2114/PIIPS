"""
Excel export for PIIPS.

Generates a workbook with three sheets (Purchase Header, Purchase Line,
Reservation Entry) matching the template in "excel format/excel.xlsx".
Which JSON field fills each Excel column is decided by a user-defined
mapping (see the Mapping menu) stored in SQL Server (tbl_FieldMapping).

- Purchase Header : one row per invoice (header-level fields).
- Purchase Line   : one row per line item (item fields, plus header fields
                    like the invoice number for Document No.).
- Reservation Entry : left empty for now (headers preserved).
"""

import os
import re

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from backend.reading.invoice_schema import build_invoice_json, fit_address, fit_name


from backend.paths import PROJECT_ROOT
BASE_DIR = PROJECT_ROOT  # project top folder (config.json, format_model.json, frontend/)

TEMPLATE_PATH = os.path.join(BASE_DIR, "excel format", "excel.xlsx")

# In the template, row 1 is a title, row 2 is blank, row 3 holds the column
# names, so data rows start at row 4.
HEADER_ROW = 3

PER_INVOICE_SHEET = "Purchase Header"
# Sheets with one row per line item.
PER_ITEM_SHEETS = {"Purchase Line", "Reservation Entry"}
EMPTY_SHEETS = set()

# Reservation Entry.Source Type = 39 means "Purchase Line" table in BC.
PURCHASE_LINE_SOURCE_TYPE = "39"

# The three sheets, in order. Used when the template file is unavailable
# (columns then come from the DB, tbl_SheetColumn).
KNOWN_SHEETS = ["Purchase Header", "Purchase Line", "Reservation Entry"]


# ---------------------------------------------------------------------------
# Mapping persistence
# ---------------------------------------------------------------------------

def load_mapping():
    """Active {sheet: {column: json_field}} from the DB. Returns {} if the
    database is unavailable so processing/reads degrade gracefully."""
    try:
        from backend.db import database
        return database.get_field_mapping()
    except Exception:  # noqa: BLE001 - DB optional at read time
        return {}


def save_mapping(mapping, user_id=None):
    from backend.db import database
    return database.save_field_mapping(mapping, user_id)


# ---------------------------------------------------------------------------
# Template introspection
# ---------------------------------------------------------------------------

def template_columns():
    """Return {sheet_title: [column names]} read from the template row 3.
    Returns {} if the template file is not available."""
    if not os.path.exists(TEMPLATE_PATH):
        return {}
    cols = {}
    wb = openpyxl.load_workbook(TEMPLATE_PATH, read_only=True)
    for ws in wb.worksheets:
        header = []
        for row in ws.iter_rows(min_row=HEADER_ROW, max_row=HEADER_ROW,
                                values_only=True):
            header = [str(c).strip() for c in row if c is not None]
        cols[ws.title] = header
    wb.close()
    return cols


def load_columns():
    """Saved column customizations {sheet: [columns]} from the DB (may be
    partial). Returns {} if the database is unavailable."""
    try:
        from backend.db import database
        return database.get_sheet_columns()
    except Exception:  # noqa: BLE001 - DB optional at read time
        return {}


def save_columns(columns, user_id=None):
    from backend.db import database
    return database.save_sheet_columns(columns, user_id)


def sheet_columns():
    """
    Effective columns per sheet: the user's customized list (tbl_SheetColumn)
    when present, otherwise the template's columns. Works even if the
    template file is missing, as long as the DB has the sheet.
    """
    tmpl = template_columns()
    custom = load_columns()

    sheets = list(tmpl.keys())
    for s in KNOWN_SHEETS:
        if s not in sheets:
            sheets.append(s)

    result = {}
    for sheet in sheets:
        if isinstance(custom.get(sheet), list):
            result[sheet] = custom[sheet]
        else:
            result[sheet] = tmpl.get(sheet, [])
    return result


def available_fields():
    """
    JSON field names available for mapping, derived from the invoice schema:
      header -> scalar top-level fields (one value per invoice)
      item   -> per-line-item fields
    """
    sample = build_invoice_json(
        {"Fields": {}, "Items": [{}], "TaxSummary": []},
        "sample.pdf",
    )
    header = [
        k for k, v in sample.items()
        if k not in ("items", "sf_items") and not isinstance(v, (list, dict))
    ]
    item = list(sample["items"][0].keys()) if sample.get("items") else []
    return {"header": header, "item": item}


# ---------------------------------------------------------------------------
# Value resolution
# ---------------------------------------------------------------------------

def _resolve(spec, header, item):
    """
    Resolve one column's value from its mapping spec:
      ""        -> blank
      "=text"   -> literal constant 'text'
      "field"   -> item[field] if present else header[field] else blank
    """
    if not spec:
        return ""
    if spec.startswith("="):
        return spec[1:]
    if item is not None and spec in item:
        return item[spec]
    if spec in header:
        return header[spec]
    return ""


# ---------------------------------------------------------------------------
# Row building (shared by Excel export and DB save)
# ---------------------------------------------------------------------------

def _cell_value(inv, item, sheet, smap, col):
    """Mapped column -> JSON value; unmapped -> template static value."""
    spec = smap.get(col, "")
    if spec:
        return _resolve(spec, inv, item)
    static = (inv.get("_static") or {}).get(sheet, {})
    return static.get(col, "")


# A freight/courier/forwarding line has no Navision item master entry of
# its own (see ocr_engine.py's "charge": True lines) - BC books it as a
# fixed service line instead.
_FREIGHT_NO = "FRIEGHT IN"


def _freight_line_override(sheet, col, inv, item):
    """Forced Purchase Line values for:
      - a freight/charge item on a PART invoice (no Navision item master
        entry of its own - forces No. to the fixed _FREIGHT_NO constant,
        on top of GST Group Type/Code) - PART's own regular (non-charge)
        lines are untouched by this function entirely, same as before,
      - ANY line on a SERVICE invoice (a service invoice's own lines are
        never goods, so GST Group Type/Code use the exact same
        "Service ..." shape as a PART freight line; No. - which SERVICE
        never gets from Service First, unlike PART - is the template's
        own single static value instead of sitting blank forever),
      - ANY line on an EXPENSES invoice (split off SERVICE - same GST
        Group Type/Code shape, but No. has no fixed template value at
        all: it's this specific line's own hand-written GL Code instead
        (see gl_code.py/processor.py), since an Expenses invoice's GL
        Code varies per line item rather than being one constant for the
        whole vendor/template).
    Returns None if this row/column is neither."""
    if sheet != "Purchase Line":
        return None
    invoice_type = (inv.get("_invoice_type") or "").strip().upper()
    is_part_charge = invoice_type == "PART" and bool((item or {}).get("_charge"))
    is_service_line = invoice_type == "SERVICE"
    is_expenses_line = invoice_type == "EXPENSES"
    if not is_part_charge and not is_service_line and not is_expenses_line:
        return None

    if col == "No.":
        if is_part_charge:
            return _FREIGHT_NO
        if is_service_line:
            return (inv.get("_static") or {}).get("Purchase Line", {}).get("No.", "")
        if is_expenses_line:
            return (item or {}).get("_gl_code", "")
        return None
    if col == "GST Group Type":
        return "Service"
    if col == "GST Group Code":
        # `and rate` would treat a genuine 0% (falsy) as "no rate at all"
        # and collapse this back down to the bare "Service", losing the
        # rate a line with no GST is legitimately supposed to show
        # ("Service 0%", not just "Service") - only a rate that isn't a
        # number at all (never actually resolved) falls back.
        rate = (item or {}).get("TaxPercentage")
        try:
            rate_n = float(rate) if rate not in (None, "") else None
        except (TypeError, ValueError):
            rate_n = None
        return f"Service {rate_n:g}%" if rate_n is not None else "Service"
    return None


def _link_override(sheet, col, inv, item):
    """
    Enforce the cross-sheet relationship keys (BC join chain):

      Purchase Header.Document Type = Purchase Line.Document Type
      Purchase Header.No.           = Purchase Line.Document No.
      Reservation Entry.Source Type     = 39
      Reservation Entry.Source Subtype  = Purchase Line.Document Type
      Reservation Entry.Source ID       = Purchase Line.Document No.
      Reservation Entry.Source Ref. No. = Purchase Line.Line No.

    Returns the forced value for a link column, or None if `col` is not one.
    """
    doc_type = inv.get("Document Type", "")
    doc_no = inv.get("Document No.", "")
    line_no = (item or {}).get("Line_No", "")

    if sheet == "Purchase Header":
        if col == "Document Type":
            return doc_type
        if col == "No.":
            return doc_no
        if col == "Location GST Reg. No.":
            # This one receiving location's own GSTIN - PDF-read first
            # (whichever of Buyer/Consignee GSTIN actually came off THIS
            # vendor's bill - see invoice_schema.py/processor.py, which
            # already cross-fills one from the other when only one
            # position reads correctly), falling back to the Template's
            # own static value (configured once per business location,
            # see Template.jsx's isLocationGstReg) only when this
            # particular bill states no GSTIN for this consumer at all
            # (e.g. a GST-unregistered recipient) - that location's own
            # registration number doesn't change from one bill to the
            # next, so a fixed value is exactly right for a gap no PDF
            # read could ever fill.
            pdf_value = str(inv.get("buyer_gstin") or "").strip()
            if pdf_value:
                return pdf_value
            static = (inv.get("_static") or {}).get("Purchase Header", {})
            return static.get(col, "")
        if col == "Consignment Note No.":
            # BC's field is too short for the full SPRPUR/YYYY/MM/DD-NNNNN
            # buyer's order token (see buyer_order.py) - strip the constant
            # "SPRPUR/" prefix, keeping only the part that's actually
            # unique per order, e.g. "SPRPUR/2026/07/27-85557" ->
            # "2026/07/27-85557".
            return re.sub(r"^[S5]PRPUR/?", "", inv.get("buyer_order_no", "") or "",
                          flags=re.IGNORECASE)
    elif sheet == "Purchase Line":
        if col == "Document Type":
            return doc_type
        if col == "Document No.":
            return doc_no
        if col == "Line No.":
            return line_no
        if col == "Type" and (item or {}).get("_charge"):
            # A freight/courier charge on a PART invoice stays a
            # "Charge (Item)" line. On SERVICE/EXPENSES its "No." is a G/L
            # code like any other line's, so its Type is the template's own
            # Purchase Line value too.
            static_type = ((inv.get("_static") or {}).get("Purchase Line") or {}).get("Type")
            if (inv.get("_invoice_type") or "").strip().upper() == "PART" or not static_type:
                return item.get("Type", "")
            return static_type
        freight = _freight_line_override(sheet, col, inv, item)
        if freight is not None:
            return freight
    elif sheet == "Reservation Entry":
        if col == "Source Type":
            return PURCHASE_LINE_SOURCE_TYPE
        if col == "Source Subtype":
            # BC's Source Subtype is the numeric Document Type option value,
            # not the text ("Order"/etc.) Purchase Header/Line carry - every
            # purchase invoice PIIPS creates is an Order, whose BC option
            # value is 1, so this is a fixed constant like Source Type.
            return "1"
        if col == "Source ID":
            return doc_no
        if col == "Source Ref. No.":
            return line_no
        # One reservation entry per unit -> quantity is always 1.
        if col in ("Quantity", "Quantity (Base)"):
            return "1"
    return None


def _description_override(sheet, col, inv, item, smap):
    """Purchase Line "Description" can be given a template static value
    (Template.jsx's deliberate carve-out letting Description be configured
    even though it's normally PDF-mapped - see Template.jsx's
    isDescriptionOverride) for a vendor whose own printed description is
    noise-filled and better replaced with a clean fixed value. When that
    static value is set, it wins for "Description" - but rather than just
    discarding the invoice's real extracted text, that original wording is
    diverted into "Narration" instead, so it's not lost. Returns None for
    every other sheet/column, or when Description has no static override at
    all (the ordinary case - Narration is then left untouched/blank exactly
    as it always was)."""
    if sheet != "Purchase Line" or item is None:
        return None
    static_desc = (inv.get("_static") or {}).get("Purchase Line", {}).get("Description", "")
    if not static_desc:
        return None
    if col == "Description":
        return static_desc
    if col == "Narration":
        desc_spec = smap.get("Description", "")
        return _resolve(desc_spec, inv, item) if desc_spec else (item.get("Description") or "")
    return None


def _address_override(sheet, col, inv):
    """Purchase Header's "Pay-to Address"/"Buy-from Address" can be given a
    template static value (same Template screen mechanism as the
    Description override above) for a vendor whose own printed address
    block is unreliable to extract (e.g. a utility bill with no standard
    letterhead address at all, or OCR noise that consistently garbles it) -
    when set, it wins over the normally-mapped OCR value. Unlike
    Description, there's no twin field to divert the real value into: the
    static value here IS the intended replacement, not a fallback for data
    that's merely missing. Returns None for every other sheet/column, or
    when this column has no static override configured at all (the
    ordinary case - the normal mapped OCR value is used exactly as
    before)."""
    if sheet != "Purchase Header" or col not in ("Pay-to Address", "Buy-from Address"):
        return None
    static_addr = (inv.get("_static") or {}).get("Purchase Header", {}).get(col, "")
    return static_addr or None


def _row(inv, item, sheet, smap, cols):
    """Build one row dict: relationship keys win, else mapped, else static."""
    row = {}
    for c in cols:
        ov = _link_override(sheet, c, inv, item)
        if ov is None:
            ov = _description_override(sheet, c, inv, item, smap)
        if ov is None:
            ov = _address_override(sheet, c, inv)
        row[c] = ov if ov is not None else _cell_value(inv, item, sheet, smap, c)
    if sheet == "Purchase Line" and item is not None:
        # The PDF's own raw HSN reading, kept alongside the mapped
        # "HSN/SAC Code" (which Service First may have since blanked - see
        # _line_missing_fields) purely so the mandatory-field gate can tell
        # "SF failed to confirm an HSN the PDF actually had" apart from
        # "neither the PDF nor SF ever had one" - not itself a real column,
        # never written to the database.
        row["_pdf_hsn"] = str(item.get("hsn") or "")
    if sheet == "Purchase Header":
        _fit_header_fields(row)
    elif sheet == "Purchase Line":
        for col in ("Description", "Narration"):
            text = str(row.get(col) or "")
            if len(text) > _LINE_TEXT_MAX:
                row[col] = text[:text.rfind(" ", 1, _LINE_TEXT_MAX + 1)
                                if " " in text[1:_LINE_TEXT_MAX + 1] else _LINE_TEXT_MAX].rstrip(" ,")
    return row


# Navision took line texts of up to 228 characters; every longer than 250 had
# to be entered there by hand.
_LINE_TEXT_MAX = 250


def _fit_header_fields(row):
    """Keep every name and address of a header row within the length
    Navision accepts, whichever way it was filled (PDF, scan, template value,
    configuration) - a longer one makes Navision refuse the invoice."""
    for addr, addr2 in OPTIONAL_HEADER_FIELDS.items():
        if addr in row:
            first, second = fit_address(row.get(addr), row.get(addr2))
            if (first, second) != (str(row.get(addr) or "").strip(),
                                   str(row.get(addr2) or "").strip()):
                row[addr] = first
                if addr2 in row:
                    row[addr2] = second
    for col in ("Pay-to City", "Ship-to City", "Buy-from City"):
        # The PIN has its own column, whatever a template value carries here.
        if re.search(r"\d{3}\s?\d{3}\b", str(row.get(col) or "")):
            row[col] = re.sub(r"[\s,\-–]*\b\d{3}\s?\d{3}\b[\s.,\-–]*", " ", str(row[col])).strip()
        if len(str(row.get(col) or "")) > 30:
            row[col] = str(row[col])[:30].strip()
    for col in ("Pay-to Name", "Ship-to Name", "Buy-from Vendor Name"):
        if len(str(row.get(col) or "")) > 50:
            row[col] = fit_name(row[col])


def build_rows(invoices, mapping=None):
    """
    Build the rows for every sheet from the invoices + mapping + static
    values. Returns {sheet: {"columns": [...], "rows": [ {col: value} ] }}.
    Purchase Header -> one row per invoice; Purchase Line -> one per item;
    Reservation Entry -> one row per sf_item (from Service First).
    """
    mapping = mapping or load_mapping()
    columns = sheet_columns()
    result = {}

    for sheet, cols in columns.items():
        smap = mapping.get(sheet, {})
        rows = []

        if sheet == "Reservation Entry":
            # One row per reservation (sf_item) fetched from Service First.
            for inv in invoices:
                for sf in inv.get("sf_items", []):
                    rows.append(_row(inv, sf, sheet, smap, cols))
        elif sheet in PER_ITEM_SHEETS:
            # One row per line item.
            for inv in invoices:
                for item in inv.get("items", []):
                    rows.append(_row(inv, item, sheet, smap, cols))
        else:
            # One row per invoice (Purchase Header).
            for inv in invoices:
                rows.append(_row(inv, None, sheet, smap, cols))

        result[sheet] = {"columns": cols, "rows": rows}

    return result


def build_rows_grouped(invoices, mapping=None):
    """
    Like build_rows, but grouped per invoice so the DB layer can link
    child rows to the inserted Purchase Header Id:

        {
          "columns": {sheet: [cols]},
          "groups": [ {"header": {..}, "lines": [..], "reservations": [..]} ]
        }
    """
    mapping = mapping or load_mapping()
    columns = sheet_columns()
    ph_cols = columns.get("Purchase Header", [])
    pl_cols = columns.get("Purchase Line", [])
    re_cols = columns.get("Reservation Entry", [])
    ph_map = mapping.get("Purchase Header", {})
    pl_map = mapping.get("Purchase Line", {})
    re_map = mapping.get("Reservation Entry", {})

    groups = []
    for inv in invoices:
        header = _row(inv, None, "Purchase Header", ph_map, ph_cols)
        lines, reservations = [], []
        for item in inv.get("items", []):
            lines.append(_row(inv, item, "Purchase Line", pl_map, pl_cols))
        # One reservation row per sf_item (from Service First), not per unit.
        for sf in inv.get("sf_items", []):
            reservations.append(_row(inv, sf, "Reservation Entry", re_map, re_cols))
        groups.append({
            "invoice_no": inv.get("invoice_no", ""),
            "header": header,
            "lines": lines,
            "reservations": reservations,
        })

    return {
        "columns": {
            "Purchase Header": ph_cols,
            "Purchase Line": pl_cols,
            "Reservation Entry": re_cols,
        },
        "groups": groups,
    }


# ---------------------------------------------------------------------------
# Mandatory-field validation — final gate before an invoice counts as ready.
# Columns are checked on the fully-resolved row (link-override, then mapped
# JSON field, then template static value) built by build_rows_grouped/_row.
# ---------------------------------------------------------------------------

# "No." (header) / "Document No." (line) / "Source ID" (reservation) are
# deliberately NOT in these lists: they're saved blank on purpose (see
# database.save_grouped) and only become real once the invoice is marked
# Loaded — an invoice otherwise ready must not be downgraded to
# DATA MISMATCH just because that future value isn't set yet.
REQUIRED_HEADER_FIELDS = [
    "Pay-to Name", "Pay-to Address", "Ship-to Name", "Ship-to Address",
    "Posting Date", "Payment Terms Code", "Due Date", "Location Code",
    "Vendor Posting Group", "Vendor Invoice No.", "Buy-from Vendor Name",
    "Buy-from Address", "Ship-to Country/Region Code", "Bal. Account Type",
    "Status", "IC Status", "State", "Structure", "GST Vendor Type",
    "GST Order Address State", "Is Employee",
    "InvoiceNo",
]

# Shown in the Dashboard's Fields popup right under their mandatory
# counterpart, but NEVER part of the mandatory-field gate: a short address
# fits entirely in "Address", so a blank "Address 2" is expected and only
# ever displays as "Optional" (see database.get_invoice_field_check). Keyed
# by the required field each one follows.
OPTIONAL_HEADER_FIELDS = {
    "Pay-to Address": "Pay-to Address 2",
    "Buy-from Address": "Buy-from Address 2",
    "Ship-to Address": "Ship-to Address 2",
}

REQUIRED_LINE_FIELDS = [
    "Line No.", "Type", "Location Code", "Description",
    "Quantity", "Direct Unit Cost", "Line Amount", "TDS Nature of Deduction",
    "GST Group Code", "GST Group Type", "GST Base Amount",
]

# Purchase Line "No." (Nav Item No.) and "HSN/SAC Code" are mandatory only
# for an "Item" line: "No." must resolve a Nav Item No. from Service First,
# and a genuine part always has an HSN classification (the PDF itself
# states one). A "Charge (Item)" line (freight/courier — never looked up in
# SF) has no Nav Item No. at all, and its HSN/SAC Code stays optional: many
# vendors simply don't print one on a freight/courier line, so requiring it
# would block otherwise-complete invoices over data that was never on the
# PDF to begin with.
_LINE_TYPE_REQUIRED_FIELD = {
    "Item": ["No.", "HSN/SAC Code"],
}

# Source Ref. No. (Reservation Entry) is deliberately NOT in this list: it's
# only resolved once the Purchase Line's own Document No./Line No. become
# real at Load time (see the REQUIRED_HEADER_FIELDS comment above) — it can
# be null before then.
REQUIRED_RESERVATION_FIELDS = [
    "Positive", "Item No.", "Location Code", "Quantity (Base)",
    "Reservation Status", "Creation Date", "Source Type", "Source Subtype",
    "Expected Receipt Date", "Serial No.",
    "Qty. per Unit of Measure", "Quantity", "Suppressed Action Msg.",
    "Planning Flexibility", "Qty. to Handle (Base)", "Qty. to Invoice (Base)",
    "Disallow Cancellation", "Correction", "Item Tracking",
    "Untracked Surplus",
]


def _is_blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


# ---------------------------------------------------------------------------
# Field source (Dashboard "Fields" drill-down popup: where did this value
# come from — Service First / a business Template / the PDF itself).
# ---------------------------------------------------------------------------

# JSON field names Service First (_HEADER_FROM_SF / _enrich_items in
# service_api.py) populates directly.
_SF_HEADER_FIELDS = {
    "Nav_VendorCode", "Pay_to_Vendor_No", "Location_Code", "Location_State_Code",
    "GST_Order_Address_State", "Buy_from_Vendor_No", "Currency_Code",
    "Gen_Bus_Posting_Group", "PaymentTermsName",
}
_SF_LINE_FIELDS = {
    "Nav_Item_No", "ProductNo", "PartSpecification",
    "HSN_Percentage_Description", "TaxPercentage", "GST_%", "Nav_Part_Description",
}

# JSON field names computed by processor.py's own business logic rather than
# being a plain passthrough of any single source (payment_terms_code/
# Due_Date combine PaymentTermsName (SF) with a PDF/default fallback through
# resolve_payment_terms()/add_days_to_date() - neither SF nor PDF alone
# determines the final value, the app's rule does). HSN_Type is seeded as
# the literal constant "Goods" for every line (see invoice_schema.py) -
# service_api._apply_hsn_map CAN overwrite it if Service First's own
# response happens to carry a different HSN_Type, so it's not a pure
# constant in the strictest sense, but that override has never actually
# been observed to fire across the full sample corpus - in practice it's
# always just "Goods", so "System" is the honest, useful label for what a
# Dashboard user would see, not "Service First" (which correctly implies
# "this can be permanently blank without SF" - not true here, it always
# has a value).
_SYSTEM_COMPUTED_FIELDS = {"payment_terms_code", "Due_Date", "HSN_Type"}

# Columns whose value is a computed relationship key (see _link_override)
# rather than a mapped JSON field or template static value — classified by
# what actually determines them, ignoring any configured mapping. "System"
# for ones the app computes outright (a sequence number, a fixed constant,
# BC relationship keys); "Template" only where a template's own static
# value is genuinely the primary driver (with a hardcoded fallback used
# solely when nothing was configured).
_LINK_OVERRIDE_SOURCE = {
    ("Purchase Header", "Document Type"): "Template",
    ("Purchase Header", "No."): "System",
    ("Purchase Header", "Consignment Note No."): "System",
    ("Purchase Line", "Document Type"): "Template",
    ("Purchase Line", "Document No."): "System",
    ("Purchase Line", "Line No."): "System",
    ("Reservation Entry", "Source Type"): "System",
    ("Reservation Entry", "Source Subtype"): "System",
    ("Reservation Entry", "Source ID"): "System",
    ("Reservation Entry", "Source Ref. No."): "System",
    ("Reservation Entry", "Quantity"): "System",
    ("Reservation Entry", "Quantity (Base)"): "System",
}


# Columns whose value the app derives itself (from the PDF's own stated GST
# rate) for a SERVICE/EXPENSES invoice, in place of the Service First lookup
# a PART invoice gets them from - "System" like any other computed column,
# and required (neither ever calls Service First, so it can't just be waved
# through as "Service First-sourced, so blank is fine").
_SERVICE_SYSTEM_FIELDS = {("Purchase Line", "GST Group Code")}

# Purchase Line "No." (Nav Item No.) for a SERVICE invoice specifically -
# SERVICE never calls Service First, so unlike PART it has no lookup to
# resolve this from at all; it's the template's own single static value
# instead (see _freight_line_override). PART's own "No." is untouched -
# still Service First-sourced, via the ordinary field mapping.
_SERVICE_TEMPLATE_FIELDS = {("Purchase Line", "No.")}

# Purchase Line "No." for an EXPENSES invoice instead - EXPENSES has no
# fixed template value for it at all (unlike SERVICE): it's each line's
# own hand-written GL Code (see gl_code.py/processor.py), so its source is
# "PDF", not "Template".
_EXPENSES_PDF_FIELDS = {("Purchase Line", "No.")}


def field_source(sheet, col, mapping=None, invoice_type=None):
    """'Service First' / 'Template' / 'PDF' / 'System' / 'None' — where a
    Purchase Header/Line/Reservation Entry column's value comes from, for
    the Dashboard's Fields drill-down popup and the Template screen.
    'System' means the app computes it outright (a business rule, a
    sequence number, a BC relationship key) rather than passing through any
    single source untouched. A reservation row only exists at all because
    of a Service First reservation, so any column actually mapped there
    reads straight from that sf_item data (unlike Purchase Line, its
    mapping specs aren't a PDF/SF mix — every mapped Reservation Entry
    column is Service First). An unmapped column falls back to the
    business Template's static value; everything else is extracted straight
    from the PDF. ('None' — nothing populates it at all — is a Template-
    screen-only refinement layered on top of this by the caller, since it
    depends on whether a static value has actually been entered.)
    Sample: field_source('Purchase Header', 'Location Code')"""
    if col == "InvoiceNo":
        return "PDF"

    itype = (invoice_type or "").strip().upper()
    if itype in ("SERVICE", "EXPENSES"):
        if (sheet, col) in _SERVICE_SYSTEM_FIELDS:
            return "System"
        if itype == "SERVICE" and (sheet, col) in _SERVICE_TEMPLATE_FIELDS:
            return "Template"
        if itype == "EXPENSES" and (sheet, col) in _EXPENSES_PDF_FIELDS:
            return "PDF"

    override_source = _LINK_OVERRIDE_SOURCE.get((sheet, col))
    if override_source:
        return override_source

    mapping = mapping if mapping is not None else load_mapping()
    spec = (mapping.get(sheet) or {}).get(col, "")
    if not spec or spec.startswith("="):
        return "Template"
    if spec in _SYSTEM_COMPUTED_FIELDS:
        return "System"
    if sheet == "Reservation Entry":
        return "Service First"
    sf_fields = _SF_HEADER_FIELDS if sheet == "Purchase Header" else _SF_LINE_FIELDS
    return "Service First" if spec in sf_fields else "PDF"


def required_fields_for_line_type(line_type, invoice_type=None):
    """REQUIRED_LINE_FIELDS plus the Type-conditional fields ("No." and
    "HSN/SAC Code" for an Item line; neither for a Charge (Item) line), for
    a given line's Type value. Used by both the mandatory-field gate and
    the Dashboard's per-invoice Fields drill-down, so they always agree on
    what's required.

    An EXPENSES line is never Type "Item" (it's "G/L Account", or "Charge
    (Item)" for a rounding/freight line) - the Type-conditional rule above
    would otherwise never require "No." for one at all. EXPENSES has no
    fixed template value for it like SERVICE does (see _EXPENSES_PDF_FIELDS)
    - it's each line's own hand-written GL Code - so it's unconditionally
    required there regardless of Type, on top of (not instead of) the
    ordinary Type-conditional rule.
    Sample: required_fields_for_line_type('Item')"""
    extra = _LINE_TYPE_REQUIRED_FIELD.get((line_type or "").strip(), [])
    if (invoice_type or "").strip().upper() == "EXPENSES" and "No." not in extra:
        extra = extra + ["No."]
    return REQUIRED_LINE_FIELDS + extra


def _is_none_source(sheet, col, mapping):
    """True when a blank field's source is the "None" case (see
    field_source's docstring): nothing is actually configured to populate
    it - no PDF mapping, no Service First mapping, no static Template
    value entered either. Mirrors database.get_invoice_field_check's own
    Template-blank-means-None refinement, reused here so a field nobody
    ever intended to fill can't itself cause DATA MISMATCH - only a field
    that's genuinely supposed to come from the PDF/Service First/a real
    Template value/System and doesn't should."""
    return field_source(sheet, col, mapping) == "Template"


def _line_missing_fields(line, mapping=None, invoice_type=None):
    missing = set()
    for f in required_fields_for_line_type(line.get("Type"), invoice_type):
        if not _is_blank(line.get(f)):
            continue
        if _is_none_source("Purchase Line", f, mapping):
            continue
        # HSN/SAC Code on a part (Item) line only counts as missing when
        # the PDF itself actually had one that Service First failed to
        # confirm (see database.get_invoice_field_check's with_hsn_fields,
        # which applies the identical rule to the Fields popup) - if the
        # PDF never printed one either, there was nothing for SF to
        # confirm in the first place, so it's not a real data problem.
        if f == "HSN/SAC Code" and _is_blank(line.get("_pdf_hsn")):
            continue
        # A SERVICE/EXPENSES invoice never calls Service First at all (see
        # processor.py's own invoice_type in ("SERVICE", "EXPENSES") branch
        # - it skips the SF calls entirely) - so any field whose only
        # source is SF (e.g. "No." / Nav Item No. for SERVICE, keyed on a
        # PO that neither invoice type carries to begin with) can never be
        # anything but permanently blank there. Same exemption already
        # applied to the Dashboard's Fields popup (see
        # database.get_invoice_field_check's is_service), now applied to
        # the actual verdict gate too so it doesn't keep one of these
        # invoices parked in DATA MISMATCH forever over a check that was
        # never actually run.
        if invoice_type in ("SERVICE", "EXPENSES") and field_source("Purchase Line", f, mapping, invoice_type) == "Service First":
            continue
        missing.add(f)
    return missing


def missing_required_fields(header, lines, reservations=None, mapping=None, invoice_type=None):
    """{"field", "sheet", "source"} dicts, one per mandatory Purchase
    Header/Line/Reservation Entry column that's empty/null for this
    invoice (the header row, every line item row, and every reservation
    row) AND actually meant to be filled from somewhere (PDF/Service
    First/a real configured Template value/System) - a field whose only
    possible source is an unset Template value (see _is_none_source) is
    expected to be blank and never counts here. `sheet` disambiguates a
    name that exists on more than one sheet (e.g. "Location Code" is both
    a header and a line column); `source` (via field_source()) is what
    lets a caller tell "the PDF itself should have stated this" apart from
    "Service First failed to supply it" (see processor.py's NEW TEMPLATE
    vs DATA MISMATCH routing - a missing PDF-sourced field means the
    extraction/template itself likely needs work, not just a one-off data
    gap). An empty list means the invoice is complete. `reservations`
    defaults to none checked — invoices with no reservation rows at all
    (e.g. NON-GRN, which never syncs with Service First) aren't penalized
    for having none. `mapping` is the field mapping (load_mapping()'s
    result); loaded fresh if not passed in. `invoice_type` - pass
    "SERVICE" or "EXPENSES" to also exempt any Service-First-sourced field
    (header or line): neither ever calls SF at all (see processor.py), so
    a field only SF could ever have filled (e.g. Location Code, Vendor
    Posting Group, Purchase Line "No." for SERVICE) would otherwise park
    it in DATA MISMATCH forever over a check that was never actually run
    for it."""
    mapping = mapping if mapping is not None else load_mapping()
    found = []
    for f in REQUIRED_HEADER_FIELDS:
        if invoice_type in ("SERVICE", "EXPENSES") and field_source("Purchase Header", f, mapping, invoice_type) == "Service First":
            continue
        if _is_blank(header.get(f)) and not _is_none_source("Purchase Header", f, mapping):
            found.append({"field": f, "sheet": "Purchase Header",
                          "source": field_source("Purchase Header", f, mapping, invoice_type)})
    # "Pay-to Vendor No." (Vendor Code) is never optional for any invoice
    # type - checked here directly, unconditionally, rather than via
    # REQUIRED_HEADER_FIELDS' generic loop above (which it's deliberately
    # left out of, since that loop's own SF-exemption two lines up would
    # otherwise wave a blank one through for PART too). PART gets it from
    # Service First (field_source's natural classification); SERVICE never
    # calls SF at all, so it's instead hand-keyed on the Vendor Code Entry
    # menu - either way, a blank one is a genuine, one-off data problem for
    # THIS invoice, not a template defect, so "source" is left as "Service
    # First" rather than "PDF" even for SERVICE: processor.py's completeness
    # gate routes a missing PDF-sourced field to NEW TEMPLATE (a training
    # gap), and this must land on DATA MISMATCH instead.
    if _is_blank(header.get("Pay-to Vendor No.")):
        found.append({"field": "Pay-to Vendor No.", "sheet": "Purchase Header",
                      "source": "Service First"})
    for line in lines:
        for f in _line_missing_fields(line, mapping, invoice_type):
            found.append({"field": f, "sheet": "Purchase Line",
                          "source": field_source("Purchase Line", f, mapping, invoice_type)})
    for res in (reservations or []):
        for f in REQUIRED_RESERVATION_FIELDS:
            if _is_blank(res.get(f)) and not _is_none_source("Reservation Entry", f, mapping):
                found.append({"field": f, "sheet": "Reservation Entry",
                              "source": field_source("Reservation Entry", f, mapping)})
    seen = set()
    result = []
    for item in found:
        key = (item["sheet"], item["field"])
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    result.sort(key=lambda d: d["field"])
    return result


# ---------------------------------------------------------------------------
# Workbook generation
# ---------------------------------------------------------------------------

def _write_workbook(data, out_path, skip_sheets=None):
    """Write {sheet: {columns, rows}} to an xlsx, preserving the template's
    title/header rows (or a fresh workbook if the template is missing).
    `skip_sheets` (optional) drops a named tab entirely (e.g. "Reservation
    Entry" for a SERVICE/EXPENSES batch, which never has one real row -
    see build_workbook_from_sheets) rather than leaving it as an empty,
    header-only tab."""

    if os.path.exists(TEMPLATE_PATH):
        wb = openpyxl.load_workbook(TEMPLATE_PATH)
    else:
        wb = openpyxl.Workbook()
        default = wb.active
        for name in data.keys():
            if name in (skip_sheets or ()):
                continue
            wb.create_sheet(name)
        wb.remove(default)

    for name in (skip_sheets or ()):
        if name in wb.sheetnames:
            wb.remove(wb[name])

    for ws in wb.worksheets:
        info = data.get(ws.title, {"columns": [], "rows": []})
        cols, rows = info["columns"], info["rows"]

        for ci in range(1, (ws.max_column or 0) + 1):
            ws.cell(row=HEADER_ROW, column=ci, value=None)
        for ci, col in enumerate(cols, start=1):
            ws.cell(row=HEADER_ROW, column=ci, value=col)

        for ri, rowd in enumerate(rows, start=HEADER_ROW + 1):
            for ci, col in enumerate(cols, start=1):
                ws.cell(row=ri, column=ci, value=rowd.get(col, ""))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    wb.save(out_path)
    return out_path


def build_workbook(invoices, mapping, out_path):
    """Write a workbook directly from invoices + mapping (static/relationship)."""
    return _write_workbook(build_rows(invoices, mapping), out_path)


_DOC_NO_SUFFIX_RE = re.compile(r"^(.*?)(\d+)$")


def renumber_batch(sheet_data, start_doc_no=None, start_entry_no=None):
    """
    Override the auto-generated Document No. / Entry No. in an already-built
    {sheet: {columns, rows}} batch payload before export, per a user-chosen
    starting value (Dashboard > Batches > Document No. / Entry No. inputs).
    Mutates `sheet_data` in place; also returns it.

    Document No.: renumbers Purchase Header["No."] sequentially from
    `start_doc_no`, in row order (fetch_batch orders headers by creation).
    Each header's new value is its own PO_Number_Format (from the template
    active when it was processed - see processor.py/save_grouped) plus the
    running sequence, 6-digit zero-padded (e.g. PO_Number_Format="PO-2627-"
    and start_doc_no=10 -> "PO-2627-000010", start_doc_no=20 ->
    "PO-2627-000020" for the next header). A header with no PO_Number_Format
    on record (no template matched it) instead keeps whatever prefix/padding
    its existing "No." already had, or is just the bare sequence number if
    it never had one either. The same new value is propagated onto
    Purchase Line["Document No."] and
    Reservation Entry["Source ID"] for the rows belonging to that header —
    linked by Purchase_Header_ID (a real FK, present on every row
    database.fetch_batch returns), not by matching the old "No."/
    "Document No."/"Source ID" string values: those are frequently blank
    pre-Load (see excel_export.REQUIRED_*_FIELDS) and were never a
    reliable join key to begin with.

    Entry No.: assigns sequential integers starting at `start_entry_no` to
    every Reservation Entry row across the whole batch, in fetch order.

    Sample: renumber_batch({"Purchase Header": {"rows": [{"Id": 1, "No.": "PO-1"}]}, "Purchase Line": {"rows": []}, "Reservation Entry": {"rows": []}}, start_doc_no=10)
    """
    if start_doc_no is not None:
        header_rows = sheet_data.get("Purchase Header", {}).get("rows", [])
        seq = start_doc_no
        id_to_new_no = {}
        for row in header_rows:
            po_fmt = str(row.get("PO_Number_Format") or "").strip()
            if po_fmt:
                new = f"{po_fmt}{seq:06d}"
            else:
                old = str(row.get("No.") or "").strip()
                m = _DOC_NO_SUFFIX_RE.match(old) if old else None
                new = f"{m.group(1)}{seq:0{len(m.group(2))}d}" if m else str(seq)
            header_id = row.get("Id")
            if header_id is not None:
                id_to_new_no[header_id] = new
            row["No."] = new
            seq += 1

        if id_to_new_no:
            for row in sheet_data.get("Purchase Line", {}).get("rows", []):
                new = id_to_new_no.get(row.get("Purchase_Header_ID"))
                if new is not None:
                    row["Document No."] = new
            for row in sheet_data.get("Reservation Entry", {}).get("rows", []):
                new = id_to_new_no.get(row.get("Purchase_Header_ID"))
                if new is not None:
                    row["Source ID"] = new

    if start_entry_no is not None:
        seq = start_entry_no
        for row in sheet_data.get("Reservation Entry", {}).get("rows", []):
            row["Entry No."] = seq
            seq += 1

    return sheet_data


def build_workbook_from_sheets(data, out_path, skip_sheets=None):
    """Write a workbook from pre-built {sheet: {columns, rows}} (e.g. rows
    read back from the database for a batch). `skip_sheets` - see
    _write_workbook."""
    return _write_workbook(data, out_path, skip_sheets=skip_sheets)


def _prettify_report_column(name):
    """"InvoiceDetails" -> "Invoice Details" - same rule as Reports.jsx's
    own prettifyColumn (and report_pdf.py's copy), kept in sync by hand
    since each lives in a different language/module. Only the displayed
    header text changes; the column KEY used by /run and the frontend's
    DataTable is untouched."""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return name.replace("_", " ").strip()


def write_report_rows_workbook(columns, rows, out_path, sheet_name="Report"):
    """Write a single-sheet workbook straight from a report's generic
    {columns, rows} shape (see database.run_report - rows are plain value
    lists, positionally matching `columns`, not column-keyed dicts the way
    _write_workbook's rows are). Deliberately NOT built on _write_workbook/
    build_workbook_from_sheets: those load the PIIPS invoice TEMPLATE_PATH
    workbook and only ever write into ITS fixed Purchase Header/Line/
    Reservation Entry sheet names - exactly wrong for an arbitrary report's
    own sheet/columns. Always a fresh, templateless workbook instead.
    Sample: write_report_rows_workbook(['A'], [[1], [2]], 'out.xlsx')"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name[:31] or "Report"  # Excel's own sheet-name length cap
    # Composite report columns (e.g. the SLA report's "Invoice Details")
    # pack several labeled sub-values into one cell with CHAR(13)+CHAR(10)
    # between them (see database.py's usp_Report_InvoiceStageSLA) - Excel
    # only honours a bare '\n' as an in-cell line break (with wrap_text
    # on), not '\r\n', so normalize before writing.
    wrap_alignment = Alignment(wrap_text=True, vertical="top")

    def _normalize(value):
        if isinstance(value, str) and "\r\n" in value:
            return value.replace("\r\n", "\n")
        return value

    ws.append([_prettify_report_column(c) for c in columns])
    for row in rows:
        ws.append([_normalize(v) for v in row])
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=len(columns)):
        for cell in row:
            cell.alignment = wrap_alignment
    for idx in range(1, len(columns) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 40
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    wb.save(out_path)
    return out_path
