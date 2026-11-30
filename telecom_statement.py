"""
"Charges summary" statement detection for SERVICE invoices.

Some SERVICE vendors (telecom/utility providers, e.g. Bharti Airtel's own
postpaid Wi-Fi statements) don't print an ordinary GST tax-invoice table
(Description/HSN/Qty/Rate/Amount) at all - they print a recurring-bill
summary shaped like:

    This Month's Charges Summary
    Services                 No. of Connections   Plan Charges   Other Charges   Total
    Wi-Fi-042233994844_wifi          1                1599.0          299.0        1898.00
    Taxes (GST)                                        287.82          53.82        341.64

Recognized by this table's own distinctive caption/shape, not by vendor
name, so it generalizes to any vendor printing the same statement shape,
not just Bharti Airtel.

Tax is never its own line item here - same rule as every other invoice
in PIIPS (see invoice_schema.py). The "Taxes (GST)" row is used only to
derive one overall tax rate, applied to the real service row(s) like any
other invoice's own GST %.

Also provides find_statement_invoice_no() for this kind of bill's own
invoice reference, which some of these statements print with no
"Invoice No."-style caption at all - just a bare code sitting on the page
(Airtel's own convention: "PTEXPINV-2627-").
"""

import re

_SUMMARY_MARKER_RE = re.compile(r"(?i)this month'?s?\s+charges\s+summary")

_STOP_RE = re.compile(r"(?i)^\s*(this month'?s?\s+charges|total\s+payable\s+amount)\b")

_NUM = r"[\d,]+\.\d+"

# A real billed service row: description, then (connections count, plan
# charges, other charges, total) - four numbers in a row, in that order.
_SERVICE_ROW_RE = re.compile(
    rf"^(?P<desc>.+?)\s+(?P<conn>\d+)\s+(?:Rs\.?|₹)?\s*(?P<plan>{_NUM})\s+"
    rf"(?:Rs\.?|₹)?\s*(?P<other>{_NUM})\s+(?:Rs\.?|₹)?\s*(?P<total>{_NUM})\s*$"
)

# The tax row itself - same shape minus the connections count (GST isn't
# "per connection").
_TAX_ROW_RE = re.compile(
    rf"(?i)^\s*taxes\s*\(gst\)\s+(?:Rs\.?|₹)?\s*(?P<plan>{_NUM})\s+"
    rf"(?:Rs\.?|₹)?\s*(?P<other>{_NUM})\s+(?:Rs\.?|₹)?\s*(?P<total>{_NUM})\s*$"
)


def _clean_num(s):
    try:
        return float(s.replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_charges_summary(text):
    """([{"description", "quantity", "amount"}, ...], tax_rate_percent) for
    a "This Month's Charges Summary"-shaped statement found in free OCR
    `text`, or ([], 0) if no such table is present. Tax is never returned
    as its own item (see this module's docstring) - tax_rate_percent is
    the overall GST % implied by the table's own "Taxes (GST)" row against
    the sum of the real service rows' own totals, rounded to 1 decimal.

    Sample: parse_charges_summary(
        "This Month's Charges Summary\\n"
        "Wi-Fi-042233994844_wifi 1 1599.0 299.0 1898.00\\n"
        "Taxes (GST) 287.82 53.82 341.64\\n"
        "This month's charges 2239.64"
    ) -> ([{"description": "Wi-Fi-042233994844_wifi", "quantity": 1.0, "amount": 1898.0}], 18.0)
    """
    m = _SUMMARY_MARKER_RE.search(text or "")
    if not m:
        return [], 0
    services = []
    tax_total = None
    for line in text[m.end():].splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _STOP_RE.match(stripped):
            break
        tm = _TAX_ROW_RE.match(stripped)
        if tm:
            tax_total = _clean_num(tm.group("total"))
            continue
        sm = _SERVICE_ROW_RE.match(stripped)
        if sm:
            total = _clean_num(sm.group("total"))
            if total is not None:
                services.append({
                    "description": sm.group("desc").strip(" -"),
                    "quantity": _clean_num(sm.group("conn")) or 1.0,
                    "amount": total,
                })
    if not services:
        return [], 0
    taxable = sum(s["amount"] for s in services)
    rate = round(tax_total / taxable * 100, 1) if tax_total and taxable else 0
    return services, rate


# Some of these statements print their own invoice reference with no
# "Invoice No."-style caption at all - just a bare code sitting on the
# page (Airtel's own convention: "PTEXPINV-2627-"). Recognized by this
# specific prefix, not a generic "any code near the top" guess, which
# would be far too prone to grabbing unrelated text.
_STATEMENT_INVOICE_RE = re.compile(r"(?i)PT\s*EXP\s*INV[\s\-]*([0-9]{2,8})")


def find_statement_invoice_no(text):
    """The bare "PTEXPINV-NNNN" invoice reference some telecom statements
    print with no label at all, or "" if not found.
    Sample: find_statement_invoice_no("blah PTEXPINV-2627- blah") -> "PTEXPINV-2627"
    """
    m = _STATEMENT_INVOICE_RE.search(text or "")
    return f"PTEXPINV-{m.group(1)}" if m else ""
