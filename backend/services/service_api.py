"""
Service First / NAV backend integration for PIIPS.

Supplies two things the OCR alone cannot:

  * Reservation Entries (sf_items) — the serial / part rows already received
    in Service First for an invoice's purchase order, fetched from
    /api/purchase/GetSparePurchaseItem (keyed by the invoice's buyer_order_no).
  * HSN / item master details — /api/Purchase/GetHSNDetails, used to enrich
    each line item with its Navision item no., HSN type and tax percentage.

The base URL comes from config (sf_api_url); when it isn't configured the
lookups are skipped and the invoice is processed without reservation rows.

`enrich_invoice(data)` runs both lookups for one invoice dict, applies the
Service First defaults, and returns a small verdict:

    {"status": "processed" | "pending in SF", "is_active": bool,
     "errors": [reason, ...]}

which the processor uses to stamp tbl_Purchase_Tracker and to surface errors
on the dashboard.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from rapidfuzz import fuzz

from backend.db import config_store


# One reusable session for all backend calls.
_session = requests.Session()

_SPARE_PATH = "/api/purchase/GetSparePurchaseItem"
_HSN_PATH = "/api/Purchase/GetHSNDetails"
_MISMATCH_PATH = "/api/Purchase/GetPurchaseLineSpecificationMismatchRecord"
_UPDATE_DESC_PATH = "/api/Purchase/UpdateInvoiceDescriptionInPurchaseLine"

_TIMEOUT = 60


def _base_url():
    return (config_store.load_config().get("sf_api_url") or "").rstrip("/")


def _clean(value):
    return str(value or "").strip().lower()


# Vendor invoice wording and Navision's own catalog description are never
# byte-identical ("1. HP LJ P1505 PICKUP ROLLER 18%" vs. Nav's "PICKUP
# ROLLER - HP1505") - word order and vendor-added noise (numbering, GST %,
# unit) differ even for the same part. token_set_ratio scores on the words
# each shares regardless of order/duplication, so it tolerates that noise
# while still catching a genuinely different part description.
_DESC_MISMATCH_THRESHOLD = 45


def _description_mismatch(nav_desc, pdf_desc):
    """True if `nav_desc` (Nav_Part_Description) doesn't look like it
    describes the same part as `pdf_desc` (the PDF's own item line). A
    blank nav_desc always counts as a mismatch - nothing to compare."""
    nav_desc = str(nav_desc or "").strip()
    pdf_desc = str(pdf_desc or "").strip()
    if not nav_desc:
        return True
    if not pdf_desc:
        return False  # nothing on our side to compare against - don't flag
    return fuzz.token_set_ratio(nav_desc.upper(), pdf_desc.upper()) < _DESC_MISMATCH_THRESHOLD


# ---------------------------------------------------------------------------
# Backend calls
# ---------------------------------------------------------------------------

# A single combined call covering a whole processing run's worth of POs/
# items (as designed - see fetch_sf_batch) can run into the hundreds of
# entries for a large run, and this backend times out or 500s on a
# request that big well within the 60s timeout - confirmed directly
# against the real API. Worse, get_spare_purchase_items/get_hsn_details
# used to fail the ENTIRE request as one unit, so one slow/oversized call
# wiped out matches for every invoice in the run, not just the
# ones that were actually the problem. Chunking keeps each HTTP call
# small enough to reliably succeed, and a chunk that still fails only
# costs that chunk's own items - not everyone else's.
_CHUNK_SIZE = 25

# A large run (hundreds of invoices) can split into dozens of chunks -
# fetched one after another, that's dozens of sequential HTTP round trips
# stacking up (confirmed: a 893-invoice run stalled near the very end of
# its progress bar on this). requests.Session is safe to share across
# threads (its own connection pool handles concurrent use), so chunks are
# fetched a handful at a time instead - each chunk still fails/succeeds
# independently (a slow or broken chunk never blocks the others, same as
# before), just not waited on one at a time.
_CHUNK_WORKERS = 8


def _chunked(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _run_chunks(chunks, fetch_one):
    """Run `fetch_one(chunk)` for every chunk, a few at a time instead of
    one after another. `fetch_one` must do its own error handling (log and
    return None/[] on failure) - a chunk that raises here is treated as
    producing nothing, same as the existing per-chunk try/except already
    guaranteed when this ran sequentially."""
    chunks = list(chunks)
    if not chunks:
        return []
    if len(chunks) == 1:
        return [fetch_one(chunks[0])]
    with ThreadPoolExecutor(max_workers=min(_CHUNK_WORKERS, len(chunks))) as pool:
        return list(pool.map(fetch_one, chunks))


def get_spare_purchase_items(order_numbers):
    """{order_no_lower: [reservation_row, ...]} for the given PO numbers.
    A chunk that errors is skipped (logged, not raised) so the rest of a
    large run's chunks still get their real answer.
    Sample: get_spare_purchase_items(['SPRPUR/2026/04/27-83650'])"""
    base = _base_url()
    if not base:
        return {}

    payload = [
        {"SpareRequestOrderNumber": str(n).strip()}
        for n in (order_numbers or []) if n and str(n).strip()
    ]
    if not payload:
        return {}

    def _fetch(chunk):
        try:
            # GetSparePurchaseItem's [HttpGet] controller still expects a
            # JSON body (same shape as GetHSNDetails/GetPurchaseLineSpecific-
            # ationMismatchRecord) - a POST now gets 405 (Allow: GET).
            resp = _session.get(base + _SPARE_PATH, json=chunk, timeout=_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - backend optional
            print(f"Spare purchase API error (chunk of {len(chunk)}): {exc}")
            return []
        rows = data.get("result", data) if isinstance(data, dict) else data
        return rows if isinstance(rows, list) else []

    grouped = {}
    for rows in _run_chunks(_chunked(payload, _CHUNK_SIZE), _fetch):
        for row in rows:
            if isinstance(row, dict):
                key = _clean(row.get("SpareRequestOrderNumber"))
                if key:
                    grouped.setdefault(key, []).append(row)
    return grouped


def get_hsn_details(hsn_items):
    """{(po_lower, part_lower): row} of HSN/item-master details. A chunk
    that errors is skipped (logged, not raised) so the rest of a large
    run's chunks still get their real answer.
    Sample: get_hsn_details([{'PartSpecification': 'Oil Filter', 'PurchaseOrderNo': 'SPRPUR/2026/04/27-83650'}])"""
    base = _base_url()
    if not base or not hsn_items:
        return {}

    def _fetch(chunk):
        try:
            # GetHSNDetails' controller is now [HttpGet] too - still expects
            # a JSON body; a POST now gets 405 (Allow: GET).
            resp = _session.get(base + _HSN_PATH, json=chunk, timeout=_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - backend optional
            print(f"HSN details API error (chunk of {len(chunk)}): {exc}")
            return []
        if isinstance(data, dict):
            return (data.get("PartViewModelList") or data.get("Data")
                    or data.get("Items") or [])
        return data if isinstance(data, list) else []

    hsn_map = {}
    for rows in _run_chunks(_chunked(hsn_items, _CHUNK_SIZE), _fetch):
        for row in rows:
            if not isinstance(row, dict):
                continue
            po = _clean(row.get("PurchaseOrderNo"))
            part = _clean(row.get("PartSpecification"))
            if po and part:
                hsn_map[(po, part)] = row
    return hsn_map


def get_specification_mismatch_records(order_numbers):
    """List of Service First purchase-line records (SpareRequestID,
    PurchaseOrderNo, PartID, PartNo, PartSpecification, UnitPrice, UnitTotal,
    Nav_Part_Description) for the given Purchase Order numbers -
    GetPurchaseLineSpecificationMismatchRecord, for the Part Description
    Update menu (lets a user compare Service First's own item-master
    description against what's on the invoice). A chunk that errors is
    skipped (logged, not raised) so the rest of a large run's chunks still
    get their real answer.
    Sample: get_specification_mismatch_records(['SPRPUR/2026/04/27-83650'])"""
    base = _base_url()
    order_numbers = [str(n).strip() for n in (order_numbers or []) if n and str(n).strip()]
    if not base or not order_numbers:
        return []

    payload = [{"PurchaseOrderNo": n} for n in order_numbers]

    def _fetch(chunk):
        try:
            # Unlike GetSparePurchaseItem/GetHSNDetails (POST), this endpoint
            # is a GET that still expects a JSON body - confirmed live: POST
            # returns 405 (Allow: GET), a bodyless GET returns 415, and GET
            # with a JSON body returns 200 with real rows.
            resp = _session.get(base + _MISMATCH_PATH, json=chunk, timeout=_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - backend optional
            print(f"Specification mismatch API error (chunk of {len(chunk)}): {exc}")
            return []
        if isinstance(data, dict):
            return (data.get("PartViewModelList") or data.get("Data")
                    or data.get("Items") or data.get("result") or [])
        return data if isinstance(data, list) else []

    records = []
    for rows in _run_chunks(_chunked(payload, _CHUNK_SIZE), _fetch):
        records.extend(row for row in rows if isinstance(row, dict))
    return records


def update_invoice_description(part_no_map_id, nav_part_description):
    """Push a corrected Nav_Part_Description back to Service First for one
    part - UpdateInvoiceDescriptionInPurchaseLine, the Part Description
    Mapping screen's Update button. A genuine POST (confirmed live), taking
    a single PartViewModel object (not a PartViewModelCollection/list like
    the three GET-with-a-JSON-body endpoints) and returning {"status": int}
    rather than echoing the model back. `part_no_map_id` is
    stores_SparePurchaseLine.PartNoMapID (a GetPurchaseLineSpecification-
    MismatchRecord row's own "PartNoMapID" field - NOT its "PartID").
    Sample: update_invoice_description(126823, '8GB 1Rx16 DDR4 3200 LAPTOP RAM')"""
    base = _base_url()
    if not base:
        raise RuntimeError("Service First API URL is not configured")
    payload = {"PartNoMapID": part_no_map_id, "Nav_Part_Description": nav_part_description}
    resp = _session.post(base + _UPDATE_DESC_PATH, json=payload, timeout=_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def apply_sf_item_defaults(rows):
    """Fill the Service First reservation defaults on each row (in place).
    Sample: apply_sf_item_defaults([{'Nav_Item_No': 'ITM-1001'}])"""
    today = datetime.now().strftime("%Y-%m-%d")
    for row in rows:
        row.setdefault("Positive", "TRUE")
        row.setdefault("Suppressed_Action_Msg", 1)
        row.setdefault("Quantity_Base", 1)
        row.setdefault("Quantity_Invoiced_Base", 1)
        row.setdefault("Qty_per_Unit_of_Measure", 1)
        row.setdefault("Quantity", 1)
        row["Creation Date"] = today
        row["Expected Receipt Date"] = today
    return rows


# ---------------------------------------------------------------------------
# Header field mapping from the first reservation row
# ---------------------------------------------------------------------------

_HEADER_FROM_SF = {
    "Nav_VendorCode": "Nav_VendorCode",
    "Pay_to_Vendor_No": "Nav_VendorCode",
    "Location_Code": "Location_Code",
    "Location_State_Code": "Location_State_Code",
    "GST_Order_Address_State": "GST_Order_Address_State",
    "Buy_from_Vendor_No": "Buy_from_Vendor_No",
    "Currency_Code": "Currency_Code",
    "Gen_Bus_Posting_Group": "Gen_Bus_Posting_Group",
    "PaymentTermsName": "PaymentTermsName",
}


def _description_forms(item):
    """The texts one line may be registered under in Service First, in the
    order they are tried: the description as shown, the text before its
    serial numbers were taken out, then both without a closing "," or "."
    (how parts were registered before that punctuation was kept).
    Sample: {"Description": "Fan,"} -> ["Fan,", "Fan"]"""
    forms = []
    for text in (item.get("Description"), item.get("_description_raw")):
        text = str(text or "").strip()
        if text and text not in forms:
            forms.append(text)
    for text in list(forms):
        text = text.rstrip(" ,.-")
        if text and text not in forms:
            forms.append(text)
    return forms


def _older_wordings(text):
    """How an earlier version of the reader saved the same line. It lost a
    few digits where a wrapped row began ("TFT 19 INCH" -> "TFT INCH",
    "3M WARRANTY" -> "M WARRANTY"), a model number alone on the last row
    ("PickUp Roller 1213" -> "PickUp Roller"), a "P/N: A / B" list and the
    space after a code. Parts registered in Service First from that text
    still carry it, so it is asked for when the correct text is unknown
    there. One change at a time; never the line's own first word.
    Sample: _older_wordings("TFT 19 INCH MONITOR") -> ["TFT INCH MONITOR", "TFT 19INCH MONITOR"]"""
    text = str(text or "").strip()
    words = text.split()
    found = []

    def _add(value):
        value = value.strip()
        if len(value) >= 5 and value != text and value not in found:
            found.append(value)

    for i, word in enumerate(words):
        before, after = words[:i], words[i + 1:]
        if i:
            if re.fullmatch(r"\d{1,3}", word) or (not after and re.fullmatch(r"\d{3,6}", word)):
                _add(" ".join(before + after))
            lead = re.match(r"\d{1,3}(?=[A-Za-z])", word)
            if lead:
                _add(" ".join(before + [word[lead.end():]] + after))
            tail = re.search(r"(?<=\d)(?:/\d{3,5})+$", word)
            if tail:
                groups = tail.group(0).split("/")[1:]
                for keep in range(len(groups)):
                    _add(" ".join(before + [word[:tail.start()]
                                            + "".join("/" + g for g in groups[:keep])] + after))
        if after and re.search(r"\d$", word) and after[0][:1].isalpha():
            _add(" ".join(before + [word + after[0]] + after[1:]))
    _add(re.sub(r"(?i)(P/N\s*:)\s*[A-Z0-9]{4,7}(?:\s*/\s*[A-Z0-9]{4,7})+(?=\s|$)", r"\1", text))
    _add(re.sub(r",\s*(?=\d+\s*DAYS\b)", ", , ", text, flags=re.I))
    return found


def _older_forms(items):
    """{id(item): [older wording, ...]} for the part lines of one invoice.
    A wording that fits more than one of its lines ("19 INCH TFT" and
    "22 INCH TFT" -> "INCH TFT") cannot tell them apart and is left out."""
    parts = [item for item in items if not item.get("_charge")]
    current = {id(item): {_clean(t) for t in _description_forms(item)} for item in parts}
    older, owners = {}, {}
    for item in parts:
        texts = []
        for form in _description_forms(item):
            for text in _older_wordings(form):
                if _clean(text) not in current[id(item)] and text not in texts:
                    texts.append(text)
        older[id(item)] = texts
        for key in {_clean(t) for t in texts}:
            owners.setdefault(key, set()).add(tuple(sorted(current[id(item)])))
    taken = {key for keys in current.values() for key in keys}
    return {
        key: [t for t in texts if _clean(t) not in taken and len(owners[_clean(t)]) == 1]
        for key, texts in older.items()
    }


def _find_row(hsn_map, order_no, texts):
    """The first of `texts` Service First has an item number for, else the
    first it knows at all."""
    known = None
    for text in texts:
        info = hsn_map.get((_clean(order_no), _clean(text)))
        if info and str(info.get("Nav_Item_No") or "").strip():
            return info
        known = known or info
    return known


def _fetch_hsn_map(invoices):
    """GetHSNDetails for [(data, order_no), ...]: first by the text as
    printed, then - only for lines still without an item number - by its
    older wordings."""
    hsn_map = get_hsn_details([row for data, order_no in invoices
                               for row in _hsn_lookup_items(data, order_no)])
    retry, asked = [], set()
    for data, order_no in invoices:
        items = data.get("items", []) or []
        older = _older_forms(items)
        for item in items:
            if item.get("_charge"):
                continue
            row = _find_row(hsn_map, order_no, _description_forms(item))
            if row and str(row.get("Nav_Item_No") or "").strip():
                continue
            for text in older[id(item)]:
                key = (_clean(order_no), _clean(text))
                if key not in asked:
                    asked.add(key)
                    retry.append({"PartSpecification": text, "PurchaseOrderNo": order_no})
    if retry:
        hsn_map.update(get_hsn_details(retry))
    return hsn_map


def _hsn_lookup_items(data, order_no):
    """{'PartSpecification', 'PurchaseOrderNo'} rows this invoice needs
    looked up in GetHSNDetails - no API call, just what to ask for. Split
    out from _apply_hsn_map so a whole batch's items can be combined into
    one GetHSNDetails call instead of one per invoice."""
    items = []
    for item in data.get("items", []) or []:
        if item.get("_charge"):
            continue  # freight / courier lines aren't Navision parts
        # Ask about both the displayed (noise-stripped) Description and the
        # pre-cleanup text (see ocr_engine/invoice_schema's
        # _description_raw), when they differ: which one SF's own
        # registered PartSpecification matches isn't consistent across
        # vendors - some keep serials/alternate P/N codes inline, some were
        # entered without them - so _apply_hsn_map tries both rather than
        # assuming one convention everywhere.
        items.extend({"PartSpecification": text, "PurchaseOrderNo": order_no}
                     for text in _description_forms(item))
    return items


def _without_serials(item):
    """The line's text without serial-number words (8+ characters mixing
    letters and digits, or 8+ digits), to tell the same part printed once
    per unit from two different parts.
    Sample: {"Description": "18.5 LED MONITOR RAA06UW05165"} -> 18.5 led monitor"""
    words = str(item.get("Description") or "").lower().split()
    return " ".join(w for w in words
                    if not re.fullmatch(r"(?=(?:.*\d){4})[a-z0-9]{8,}", w))


def _line_quantity(item):
    try:
        return max(1, int(float(item.get("Quantity") or 1)))
    except (TypeError, ValueError):
        return 1


def _apply_hsn_map(data, order_no, hsn_map, received=()):
    """Enrich this invoice's line items (item no., HSN, tax) from an
    already-fetched {(po_lower, part_lower): row} map - no API call.
    `received` is the PO's GetSparePurchaseItem rows, one per unit."""
    # Only blank a not-yet-confirmed No. when SF integration is actually
    # active - build_invoice_json's PDF-HSN fallback is the real, intended
    # value when SF isn't configured at all (nothing to defer to), not a
    # placeholder standing in for an unconfirmed match.
    sf_active = bool(_base_url())
    items = data.get("items", []) or []
    older = _older_forms(items)

    def _apply_info(item, info):
        # GetHSNDetails is the authoritative item-master lookup: no match at
        # all, or a match whose own Nav_Item_No is blank, means SF doesn't
        # recognize this line's description -> flag it as a new template
        # needing manual review/retraining, regardless of any later
        # GetSparePurchaseItem positional fallback in enrich_invoice.
        missing = not (info and str(info.get("Nav_Item_No") or "").strip())
        item["_hsn_nav_item_no_missing"] = missing
        if missing and sf_active:
            # SF couldn't confirm this line at all - don't leave the PDF's
            # raw HSN/SAC code sitting in No. looking like a real match;
            # blank it so a saved No. always means SF actually confirmed it.
            item["ProductNo"] = ""
        if not info:
            return
        # Only overwrite a field when SF actually has a value for it — an SF
        # match whose own record is missing a piece (no code, no tax rate,
        # ...) must not blank out what build_invoice_json/the PDF already
        # seeded it with. TaxPercentage in particular drives the "GST %"
        # column, and SF's item master frequently has the Nav_Item_No but
        # not a rate, which used to silently wipe out the PDF-derived rate.
        new_product_no = info.get("ProductNo") or info.get("Nav_Item_No", "")
        if new_product_no:
            item["ProductNo"] = new_product_no
        item["Nav_Item_No"] = info.get("Nav_Item_No", "")
        if info.get("PartSpecification"):
            item["PartSpecification"] = info["PartSpecification"]
        if info.get("Nav_Part_Description"):
            item["Nav_Part_Description"] = info["Nav_Part_Description"]
        if info.get("HSN_Type"):
            item["HSN_Type"] = info["HSN_Type"]
        if info.get("HSN_Percentage_Description"):
            item["HSN_Percentage_Description"] = info["HSN_Percentage_Description"]
        if info.get("TaxPercentage"):
            item["TaxPercentage"] = info["TaxPercentage"]
            item["GST_%"] = info["TaxPercentage"]

    def _lookup(desc_item):
        # Try the displayed (noise-stripped) Description first - the
        # convention that already works for most vendors - and only fall
        # back to the pre-cleanup text when that finds nothing, rather than
        # preferring one over the other everywhere (see _hsn_lookup_items).
        # Last, the wordings an earlier version saved (see _older_wordings).
        return _find_row(hsn_map, order_no,
                         _description_forms(desc_item) + older[id(desc_item)])

    found = {}
    for item in items:
        if item.get("_charge"):
            continue
        info = _lookup(item)
        found[id(item)] = info
        _apply_info(item, info)

    # A vendor can print the SAME physical part twice on one PO as separate
    # serialized units (e.g. "18.5 LED MONITOR ... RAA06UW05165" / "...
    # RAA06UW05168", two individual monitors) - PIIPS keeps these as two
    # Purchase Lines (each its own serial), but Service First tracks
    # purchasing demand by PART, not by serial, so it only ever has ONE
    # record - and one Nav_Part_Description - covering both. Whichever
    # unit's own PDF text doesn't happen to equal that one confirmed string
    # can never get its own GetHSNDetails match by exact text, no matter how
    # many times a description gets "confirmed" on Part Description Mapping
    # - only one sibling's text can ever be the confirmed one at a time. So
    # such a line takes its sibling's Nav Item No/HSN data - but only when it
    # really is the same part: same HSN/SAC, same Rate, the same text apart
    # from the serial number, AND Service First received enough units of that
    # item for both lines. Same HSN and Rate alone is not proof (a Dell and
    # an Acer adapter at one price); those stay unmatched -> DATA MISMATCH.
    units = {}
    for row in received:
        key = _clean(row.get("Nav_Item_No"))
        units[key] = units.get(key, 0) + 1

    def _enough_received(nav_item_no, item):
        key = _clean(nav_item_no)
        used = sum(_line_quantity(other) for other in items
                   if not other.get("_charge") and not other.get("_hsn_nav_item_no_missing")
                   and _clean(other.get("Nav_Item_No")) == key)
        return used + _line_quantity(item) <= units.get(key, 0)

    for item in items:
        if item.get("_charge") or not item.get("_hsn_nav_item_no_missing"):
            continue
        hsn = str(item.get("hsn") or "").strip()
        if not hsn:
            continue
        for other in items:
            if (other is item or other.get("_charge") or other.get("_hsn_nav_item_no_missing")
                    or str(other.get("hsn") or "").strip() != hsn
                    or other.get("rate") != item.get("rate")
                    or _without_serials(other) != _without_serials(item)
                    or not _enough_received(other.get("Nav_Item_No"), item)):
                continue
            found[id(item)] = found[id(other)]
            _apply_info(item, found[id(item)])
            break


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _attach_sf_parts(invoices):
    """Put Service First's own parts of each PO (name, mapped description,
    price) on its invoice for _swapped_mapping_problem. When that call fails
    nothing is attached and the check is simply not made."""
    by_po = {}
    for row in get_specification_mismatch_records(sorted({order_no for _, order_no in invoices})):
        by_po.setdefault(_clean(row.get("PurchaseOrderNo")), []).append({
            k: row.get(k) for k in ("PartNo", "PartSpecification", "UnitPrice", "Nav_Part_Description")})
    for data, order_no in invoices:
        data["_sf_parts"] = by_po.get(_clean(order_no), [])


def _swapped_mapping_problem(data):
    """Reason text when two descriptions are mapped to each other's part in
    Service First: each line carries the price of the part the OTHER line is
    mapped to. A plain price difference with the PO is not a swap and is not
    reported. "" when nothing is wrong.
    Sample: keyboard A (2850) mapped to part B (3500) and B (3500) to A (2850)"""
    def price(value):
        try:
            return round(float(str(value or 0).replace(",", "")), 2)
        except ValueError:
            return 0.0

    items = data.get("items") or []
    older = _older_forms(items)
    lines = []
    for item in items:
        if item.get("_charge"):
            continue
        for text in _description_forms(item) + older[id(item)]:
            part = next((p for p in data.get("_sf_parts") or []
                         if _clean(p.get("Nav_Part_Description")) == _clean(text)), None)
            if part:
                lines.append((item, price(item.get("rate")), part, price(part.get("UnitPrice"))))
                break
    for i, (item, rate, part, part_price) in enumerate(lines):
        for other, other_rate, other_part, other_price in lines[i + 1:]:
            if part is not other_part and rate != other_rate \
                    and rate == other_price and other_rate == part_price:
                return (
                    f'Wrong mapping in Service First: "{item.get("Description")}" ({rate:g}) is mapped to '
                    f'{part.get("PartSpecification")} ({part_price:g}), and "{other.get("Description")}" '
                    f'({other_rate:g}) is mapped to {other_part.get("PartSpecification")} ({other_price:g}). '
                    "They look exchanged - correct them in Part Description Mapping.")
    return ""


def fetch_sf_batch(invoices):
    """
    One-shot batched Service First lookup for a whole processing run - a
    single GetSparePurchaseItem call covering every invoice's PO, and a
    single GetHSNDetails call covering every invoice's items, instead of
    two HTTP round trips per invoice. `invoices` is an iterable of invoice
    `data` dicts (only buyer_order_no/items are read). Returns
    (spare_map, hsn_map), both pass straight into apply_sf_batch.

    Sample: fetch_sf_batch([{'buyer_order_no': 'SPRPUR/2026/04/27-83650', 'items': []}])
    """
    order_nos = []
    with_order = []
    for data in invoices:
        order_no = (data.get("buyer_order_no") or "").strip()
        if order_no:
            order_nos.append(order_no)
            with_order.append((data, order_no))

    spare_map = get_spare_purchase_items(order_nos) if order_nos else {}
    hsn_map = _fetch_hsn_map(with_order) if with_order else {}
    _attach_sf_parts(with_order)
    return spare_map, hsn_map


def apply_sf_batch(data, spare_map, hsn_map):
    """
    Apply the results of a prior fetch_sf_batch() to one invoice and
    evaluate it - the batched-run equivalent of enrich_invoice(), with no
    HTTP calls of its own. Returns the same verdict shape enrich_invoice
    does.

    Sample: apply_sf_batch(data, spare_map, hsn_map)
    """
    order_no = (data.get("buyer_order_no") or "").strip()
    rows = spare_map.get(_clean(order_no), []) if order_no else []
    return _apply_sf_to_invoice(data, order_no, rows, hsn_map)


def enrich_invoice(data):
    """
    Populate data["sf_items"] (reservation rows) from Service First for this
    invoice's buyer_order_no, enrich its line items with HSN / vendor details,
    then evaluate the invoice. Returns the verdict from `evaluate_invoice`:

        {"status", "is_active", "is_synced", "errors", "reason"}

    Makes its own HTTP calls for just this one invoice - for a whole batch
    of invoices, use fetch_sf_batch()/apply_sf_batch() instead so the run
    makes one GetSparePurchaseItem/GetHSNDetails call in total rather than
    one pair per invoice.

    Sample: enrich_invoice({'buyer_order_no': 'SPRPUR/2026/04/27-83650', 'seller_gstin': '33AAAAA0000A1Z5', 'items': []})
    """
    order_no = (data.get("buyer_order_no") or "").strip()

    rows = []
    if _base_url() and order_no:
        rows = get_spare_purchase_items([order_no]).get(_clean(order_no), [])

    hsn_map = _fetch_hsn_map([(data, order_no)]) if rows else {}
    if rows:
        _attach_sf_parts([(data, order_no)])

    return _apply_sf_to_invoice(data, order_no, rows, hsn_map)


def _apply_sf_to_invoice(data, order_no, rows, hsn_map):
    """Shared by enrich_invoice() and apply_sf_batch(): given the
    GetSparePurchaseItem rows for this invoice's PO and the (possibly
    much larger, batch-wide) GetHSNDetails map, enrich `data` in place
    and return its verdict. No HTTP calls."""
    # GetHSNDetails/GetHSNDetails-derived fields (item code, GST %,
    # description) don't depend on GetSparePurchaseItem succeeding - the
    # two are separate calls (see fetch_sf_batch) and GetSparePurchaseItem
    # is, in practice, the far less reliable of the two (frequent
    # timeouts). Apply HSN data unconditionally so a missing/failed
    # reservation lookup never discards HSN data that was fetched fine -
    # the invoice can still fail its verdict below for lacking reservation
    # data, but its Purchase Line fields won't be blanked out for it.
    _apply_hsn_map(data, order_no, hsn_map, rows)

    if rows:
        apply_sf_item_defaults(rows)
        data["sf_items"] = rows

        # Vendor / header fields come from the first reservation row.
        first = rows[0]
        for dest, src in _HEADER_FROM_SF.items():
            data[dest] = first.get(src, "")

        # Link each reservation row to its Purchase Line item so
        # Reservation Entry.Source Ref. No. = Purchase Line.Line No. for
        # the matching Item No./No. (join key: Nav_Item_No). Preferred
        # match: by Nav_Item_No, when the HSN lookup above resolved it.
        # Queued (not a plain {key: item} dict) because two DIFFERENT
        # Purchase Lines can share the same Nav_Item_No - the same physical
        # part printed as separate serialized units on one PO (see
        # _apply_hsn_map's sibling fallback just above) - a plain dict would
        # let the SECOND item silently overwrite the first, so every
        # matching SF row ends up attributed to just the LAST such line,
        # leaving the other(s) with no reservation at all even though they
        # were just as genuinely received. Each item queues once per its own
        # Quantity (a single line with Quantity > 1 needs that many
        # reservation rows too), and every incoming SF row for that key
        # claims the next queued slot in line order.
        items = [it for it in data.get("items", []) if not it.get("_charge")]
        by_nav = {}
        for it in items:
            key = _clean(it.get("Nav_Item_No"))
            if not key:
                continue
            try:
                qty = max(1, int(float(it.get("Quantity") or 1)))
            except (TypeError, ValueError):
                qty = 1
            by_nav.setdefault(key, []).extend([it] * qty)
        matched = set()
        for sf in rows:
            key = _clean(sf.get("Nav_Item_No"))
            queue = by_nav.get(key)
            if queue:
                it = queue.pop(0)
                sf["Line_No"] = it.get("Line_No", "")
                matched.add(id(it))

        # Any SF reservation row not yet matched by Nav_Item_No still needs
        # a Line_No so Reservation Entry.Source Ref. No. can point at
        # *some* Purchase Line row - pair the remainder positionally
        # (same sequence on the PO) purely for that cross-reference.
        # Reservation Entry rows are per-unit (see _link_override's
        # Quantity note), so a line item with Quantity > 1 legitimately
        # has multiple reservation rows for the same item — expand each
        # unmatched item by its own quantity before pairing.
        #
        # Deliberately does NOT backfill Nav_Item_No/ProductNo from this
        # pairing (unlike the confirmed Nav_Item_No match above) - a
        # same-position SF row is not a confirmed identity match, only a
        # sequence coincidence, and No. must only ever hold a value SF
        # actually confirmed by description (see _apply_hsn_map).
        unmatched_sf = [sf for sf in rows if not sf.get("Line_No")]
        expanded_items = []
        for it in items:
            if id(it) in matched:
                continue
            try:
                qty = max(1, int(float(it.get("Quantity") or 1)))
            except (TypeError, ValueError):
                qty = 1
            expanded_items.extend([it] * qty)
        if unmatched_sf and len(unmatched_sf) == len(expanded_items):
            for sf, it in zip(unmatched_sf, expanded_items):
                sf["Line_No"] = it.get("Line_No", "")
    else:
        data.setdefault("sf_items", [])

    return evaluate_invoice(data)


def _received_quantity_problem(items, sf_items):
    """Reason text when a line's item no. was not received on this PO, or is
    billed for more units than Service First received; "" when all is fine.
    `sf_items` holds one row per received unit.
    Sample: 2 lines of item X, 1 X received ->
    "Item X is billed for 2 but Service First received 1 - ..." """
    received, billed, names = {}, {}, {}
    for row in sf_items:
        key = _clean(row.get("Nav_Item_No"))
        received[key] = received.get(key, 0) + 1
    for item in items:
        key = _clean(item.get("Nav_Item_No"))
        if item.get("_charge") or not key:
            continue
        billed[key] = billed.get(key, 0) + _line_quantity(item)
        names[key] = str(item.get("Nav_Item_No")).strip()
    for key, quantity in billed.items():
        if quantity > received.get(key, 0):
            return (f"Item {names[key]} is billed for {quantity} but Service First received "
                    f"{received.get(key, 0)} - check Part Description Mapping")
    return ""


def evaluate_invoice(data):
    """
    Decide the tracker verdict for one extracted invoice. Returns:

        {"status", "is_active", "is_synced", "errors": [...], "reason": str}

    is_synced is 1 when the invoice's part was received in Service First
    (reservation rows exist), 0 otherwise. Any failing check sets is_active
    False and a single human-readable `reason`; checks are ordered from the
    most fundamental (can't identify the seller) downward.

    Sample: evaluate_invoice({'seller_gstin': '33AAAAA0000A1Z5', 'buyer_order_no': 'SPRPUR/2026/04/27-83650', 'sf_items': [], 'items': []})
    """
    seller_gst = str(data.get("seller_gstin") or "").strip()
    order_no = str(data.get("buyer_order_no") or "").strip()
    sf_items = data.get("sf_items") or []
    is_synced = bool(sf_items)
    # Saved with the invoice so the Dashboard can show it.
    data["sf_problem"] = _swapped_mapping_problem(data) if sf_items else ""
    data.pop("_sf_parts", None)

    # tbl_status names are stored UPPER CASE — keep every status string here
    # upper case too (also matches the per-status folder names).
    def fail(reason, status="PENDING IN SF"):
        return {"status": status, "is_active": False, "is_synced": is_synced,
                "errors": [reason], "reason": reason}

    # 8 — no Buyer's Order No. on the PDF (nothing to look up in SF). Checked
    # BEFORE the seller GSTIN: a missing PO has its own manual-entry workflow
    # (Buyer Order Entry), so an invoice lacking one lands there even when the
    # vendor also has no readable GSTIN, instead of being parked under a
    # provisional status the final completeness gate turns into DATA MISMATCH.
    if not order_no:
        return fail(data.get("buyer_order_problem") or "Buyer order no is empty in pdf",
                    status="BUYER ORDER NO DOESN'T EXIST")

    # 8b — a SPRPUR PO was found but OCR left it garbled (e.g. a handwritten
    # note). Park it in the same review queue so a user can confirm the value
    # before it's trusted for the Service First lookup.
    if data.get("buyer_order_doubtful"):
        return fail("Buyer order no format is doubtful — please verify",
                    status="BUYER ORDER NO DOESN'T EXIST")

    # 16 — seller GSTIN could not be captured from the PDF.
    if not seller_gst:
        return fail("seller gst could nt be captured")

    # Service-First-dependent checks (only when the backend is configured).
    if _base_url():
        # Part not yet received in Service First.
        if not sf_items:
            return fail("Part not yet received in Service First")

        # 1 & 2 — a Purchase Line "No." (Navision item no.) is empty. Freight /
        # courier charge lines aren't Navision parts, so skip them here.
        items = data.get("items") or []
        for it in items:
            if it.get("_charge"):
                continue
            # GetHSNDetails (the item-master lookup) never resolved this
            # line's description at all -> SF has no idea what this part
            # is. The invoice's own FORMAT is still recognized (this only
            # runs once fmt_model already matched it) - it's SF's item
            # catalog that's incomplete, not the template, so this is a
            # DATA MISMATCH (Purchase Line's [No.] stays blank), not a NEW
            # TEMPLATE. Still flagged for retraining copy below, same as
            # the genuine "PENDING IN SF" case, since a human should look at
            # why SF doesn't know this part.
            if it.get("_hsn_nav_item_no_missing"):
                msg = ("The field [No.] is blank in Purchase Line table — "
                       "Service First doesn't recognize this item")
                return {"status": "DATA MISMATCH", "is_active": False,
                        "is_synced": is_synced, "errors": [msg],
                        "reason": msg, "new_format": True}
            # SF resolved a Nav_Item_No/ProductNo above but it (or the raw
            # HSN lookup) ended up literally blank or the string "null" -
            # a mandatory, Service-First-sourced Purchase Line field with
            # nothing in it, same class of gap as the two checks around
            # this one, so it's DATA MISMATCH too rather than the generic
            # PENDING IN SF.
            nav = str(it.get("ProductNo") or it.get("Nav_Item_No") or "").strip()
            if not nav or nav.lower() == "null":
                msg = "The field [No.] is blank in Purchase Line table"
                return {"status": "DATA MISMATCH", "is_active": False,
                        "is_synced": is_synced, "errors": [msg],
                        "reason": msg, "new_format": True}
            # SF resolved a Nav_Item_No, but its own Nav_Part_Description is
            # either blank or describes something else entirely - trusting
            # it (or the blank) would load the wrong part into BC, so this
            # needs a human to confirm before it's ready.
            if _description_mismatch(it.get("Nav_Part_Description"), it.get("Description")):
                msg = ("Nav Part Description is empty or doesn't match the "
                       "PDF's item description")
                return {"status": "DATA MISMATCH", "is_active": False,
                        "is_synced": is_synced, "errors": [msg],
                        "reason": msg, "new_format": True}

        # Purchase Line is fine — now check the Reservation Entry side: every
        # row GetSparePurchaseItem returned must itself carry a Nav_Item_No
        # and a Nav_VendorCode, or SF hasn't finished mapping this part/
        # vendor yet.
        for sf in sf_items:
            if not str(sf.get("Nav_Item_No") or "").strip():
                return fail("Nav item No not mapped in SF", status="DATA MISMATCH")
            if not str(sf.get("Nav_VendorCode") or "").strip():
                return fail("NAV Vendor Code not Mapped in SF", status="DATA MISMATCH")

        # Every line has an item no., but it must also be an item this PO
        # really received, and not for more units than were received - two
        # descriptions swapped between parts of the same price in Service
        # First (laptop HDD / desktop HDD) show up nowhere else.
        problem = _received_quantity_problem(items, sf_items)
        if problem or data["sf_problem"]:
            return fail(problem or data["sf_problem"], status="DATA MISMATCH")

        return {"status": "READY TO LOAD", "is_active": True, "is_synced": True,
                "errors": [], "reason": ""}

    # No SF backend configured: extraction-level checks passed.
    return {"status": "EXTRACTED", "is_active": True, "is_synced": is_synced,
            "errors": [], "reason": ""}
