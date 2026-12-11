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
# "Invoice No."-style caption at all - just a bare, hand-written code
# sitting on the page (Airtel's own convention: "PTEXPINV-2627-").
# Recognized by this specific prefix, not a generic "any code near the
# top" guess, which would be far too prone to grabbing unrelated text.
#
# Purely numeric after the prefix by the same business rule as gl_code.py
# (a plain, hand-written reference code) - so a letter OCR'd where a
# digit belongs is always a misread, never a real character, and safe to
# normalize rather than reject outright (same physical confusable shapes
# gl_code.py's own table already validated - "Q" is this module's own
# extra one, a handwritten "2" misread as "Q", e.g. "Q6Q7" for "2627").
_DIGIT_CONFUSION_GROUPS = ["0OUD", "1ILJF", "2ZQ", "4A", "5S", "6G", "8B", "9P"]
_DIGIT_CANON_MAP = {ch: group[0] for group in _DIGIT_CONFUSION_GROUPS for ch in group}


def _normalize_digits(raw):
    """`raw` with every confusable letter mapped to its canonical digit, or
    None if it contains any character that isn't a digit or one of those
    known confusables.
    Sample: _normalize_digits('Q6Q7') -> '2627'"""
    out = []
    for ch in raw:
        if ch.isdigit():
            out.append(ch)
            continue
        mapped = _DIGIT_CANON_MAP.get(ch.upper())
        if mapped is None:
            return None
        out.append(mapped)
    return "".join(out)


_STATEMENT_INVOICE_RE = re.compile(r"(?i)PT\s*EXP\s*INV[\s\-]*([0-9A-Za-z]{2,8})")


def find_statement_invoice_no(text):
    """The bare "PTEXPINV-NNNN" invoice reference some telecom statements
    print with no label at all, or "" if not found (including when the
    code itself is too garbled to normalize into a plausible number).
    Sample: find_statement_invoice_no("blah PTEXPINV-2627- blah") -> "PTEXPINV-2627"
    Sample: find_statement_invoice_no("blah PTEXPINV-Q6Q7- blah") -> "PTEXPINV-2627"
    """
    m = _STATEMENT_INVOICE_RE.search(text or "")
    if not m:
        return ""
    value = _normalize_digits(m.group(1))
    return f"PTEXPINV-{value}" if value else ""


# This statement family's genuine Seller Name (e.g. "Bharti Airtel
# Limited") sits inside a stock legal sentence on its tax-invoice page -
# "Original Copy for Recipient provided by <Name> - Tax Invoice" - not at
# the page's own ordinary Seller Name position. That position is instead
# the page's own running title (e.g. "FIXEDLINE AND Wi-Fi SERVICES"),
# which anchor_extract.py has no way to tell apart from a real letterhead
# on this kind of bill. This phrase has no other plausible meaning, so
# it's trusted outright wherever found - not just a last-resort fallback,
# an unconditional override of anchor_extract's own (wrong) reading.
# Recognized by the sentence's own shape, same as parse_charges_summary -
# generalizes to any vendor using this same statement wording.
_SELLER_FROM_INVOICE_LINE_RE = re.compile(
    r"(?i)provided\s*by\s+(?P<name>.+?)\s*[-–]\s*tax\s*invoice"
)


def find_statement_seller_name(text):
    """The genuine Seller Name off this statement family's own "Original
    Copy for Recipient provided by <Name> - Tax Invoice" sentence, or ""
    if that sentence isn't found at all.
    Sample: find_statement_seller_name(
        "Original Copy for Recipient provided by Bharti Airtel Limited- Tax Invoice"
    ) -> "Bharti Airtel Limited"
    """
    m = _SELLER_FROM_INVOICE_LINE_RE.search(text or "")
    return m.group("name").strip(" ,.-") if m else ""


# The Seller's own GSTIN sits in this statement family's charges-in-detail
# page footer ("...GST registration no:33AAACB2894G1ZU under Category...")
# - not anywhere on its tax invoice page at all (that page's own "GST No"
# is the BUYER's). Recognized by this specific caption, a standard 15-
# character GSTIN shape right after it.
_SELLER_GSTIN_RE = re.compile(r"(?i)gst\s*registration\s*no\.?\s*:?\s*([0-9A-Z]{15})")


def find_statement_seller_gstin(text):
    """The Seller's own GSTIN off this statement family's "GST
    registration no:..." footer caption, or "" if not found.
    Sample: find_statement_seller_gstin(
        "GST registration no:33AAACB2894G1ZU under Category..."
    ) -> "33AAACB2894G1ZU"
    """
    m = _SELLER_GSTIN_RE.search(text or "")
    return m.group(1).upper() if m else ""


# A utility bill's own invoice number sometimes lands squashed onto a grid
# row with NO real separation at all between its own label and value, and
# the value and the NEXT cell's label/value too (a real example, TANGEDCO's
# own bill: "Circle | Chennai-Central | [Invoice] No L402261142845463/
# Date21/11/2026" - "Invoice" itself garbled down to an unrecognizable
# stray character, "No" glued directly onto its own value with no colon or
# space, then "/Date" glued onto ITS OWN value too). None of
# anchor_extract.py's ordinary label matching can ever catch this -
# recognized here instead purely by this row's own distinctive shape: a
# long alphanumeric code immediately followed by "/Date" and an actual
# date, which nothing else on an ordinary invoice page is ever shaped
# like. Tried as a fallback, same priority as find_statement_invoice_no -
# a vendor that actually labels its Invoice No. properly is read by the
# ordinary anchor first, same as always.
_UTILITY_INVOICE_NO_RE = re.compile(
    r"(?i)\bno\.?\s*([A-Z0-9]{8,})\s*/\s*date\s*\d{1,2}/\d{1,2}/\d{2,4}"
)


def find_utility_invoice_no(text):
    """The Invoice No. off a utility bill's own squashed "No<code>/
    Date<date>" grid row (see note above), or "" if not found.
    Sample: find_utility_invoice_no("No L402261142845463/Date21/11/2026")
        -> "L402261142845463"
    """
    m = _UTILITY_INVOICE_NO_RE.search(text or "")
    return m.group(1) if m else ""


# A utility bill (TANGEDCO's own electricity bill, e.g.) calls its buyer
# the "Consumer" - its own section heading reads "Name/Address &GST of the
# Consumer", with the actual name sitting on the very next row (same
# label-on-one-row/value-on-the-row-below shape anchor_extract.py already
# handles for other fields, but this exact heading isn't one of its own
# recognized Buyer Name phrases, so it never claims that row at all - the
# row's own first grid cell, "Circle" ("Chennai-Central" on this bill),
# gets wrongly read as the Buyer Name instead since nothing else claims
# that position). The value row is itself a multi-column grid row (the
# consumer's name on the left, unrelated fields like "Solar RTS"/"Reverse
# Charge" to its right) - split on a run of 2+ spaces (the same large gap
# OCR preserves between unrelated grid cells elsewhere on this page) and
# keep only the first cell.
_CONSUMER_NAME_LABEL_RE = re.compile(r"(?i)name\s*/\s*address\b.*\bconsumer\b")


def find_utility_consumer_name(text):
    """The real buyer/consumer name off a utility bill's own "Name/Address
    ... of the Consumer" section (see note above), or "" if not found.
    Sample: find_utility_consumer_name(
        "Name/Address &GST of the Consumer    Meter No   5841224\\n"
        "TN SENAITHALAIVAR MAHAJANA SANGAM CHARITABLE TRUST    SolarRTS    NO"
    ) -> "TN SENAITHALAIVAR MAHAJANA SANGAM CHARITABLE TRUST"
    """
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if not _CONSUMER_NAME_LABEL_RE.search(line):
            continue
        for later in lines[i + 1:]:
            stripped = later.strip()
            if not stripped:
                continue
            name = re.split(r"\s{2,}", stripped)[0].strip()
            return name
        break
    return ""


# The "Bill Amount" a utility/Consumer bill states as its own quick-pay
# total (e.g. "Bill Amount Rs.1,00,504/-") - used as this invoice's one
# real line-item amount in place of its detailed charges table, which
# prints as two unrelated tables side-by-side at the same row positions
# with no reliable way to separate them generically (see invoice_schema.py
# for where this is actually used, gated on find_utility_consumer_name
# having already confirmed this bill family).
_BILL_AMOUNT_RE = re.compile(r"(?i)\bbill\s*amount\b\s*(?:rs\.?|₹|inr)?\s*([\d,]+(?:\.\d+)?)")


# The HSN/SAC code a telecom/utility statement states for its own single
# service (e.g. Airtel's own "HSN:998412 Fixed Telephony Service..." footer
# note) - printed as a standalone caption, not as a real table column the
# ordinary item loop ever reads (that page's own real charges table has no
# description text on its HSN row at all, so the generic loop finds no
# usable item there and falls through to this module's own fallback
# items in the first place - see invoice_schema.py). Applied to those
# fallback items so their own required HSN/SAC Code isn't just left blank.
_STATEMENT_HSN_RE = re.compile(r"(?i)\bhsn\s*:?\s*(\d{4,10})\b")


def find_statement_hsn(text):
    """The HSN/SAC code off a telecom/utility statement's own standalone
    "HSN:NNNNNN" caption, or "" if not found.
    Sample: find_statement_hsn("HSN:998412 Fixed Telephony Service") -> "998412"
    """
    m = _STATEMENT_HSN_RE.search(text or "")
    return m.group(1) if m else ""


# A telecom/utility statement explicitly states its own Due Date (e.g.
# Airtel's own "Total Amount Payable: Rs.2239.64   Due Date: 13 Dec 2026",
# or TANGEDCO's own purely-numeric "Due Date  11/12/2026") - more
# trustworthy than computing one from assumed/default payment terms (see
# invoice_schema.py's DEFAULT_PAYMENT_TERMS_DAYS, a 30-day guess used
# whenever the PDF's own Mode/Terms of Payment can't be read), since it's
# the vendor's own stated date, not a fallback guess. Two alternatives -
# "day Month year" text form, or a plain dd/mm/yyyy (or dd-mm-yyyy)
# numeric form - since a utility bill's own grid layout usually states it
# the second way, with no month name anywhere on the page to match the
# first alternative at all.
_STATEMENT_DUE_DATE_RE = re.compile(
    r"(?i)due\s*date\s*:?\s*(\d{1,2}[-\s]*[A-Za-z]{3,}[-\s]*\d{2,4}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})"
)

# A standalone "Due Date" label with no value anywhere on its own line -
# some grid layouts' OCR reading order separates a boxed label from its
# own value entirely (TANGEDCO's own bill: the value "11/12/2026" prints
# on the row directly ABOVE a bare "Due Date" label with nothing after
# it, rather than on the same or the next row), so neither this module's
# own same-line read above, nor an ordinary "look at the next row" bridge,
# can find it.
_DUE_DATE_LABEL_ONLY_RE = re.compile(r"(?i)^\s*due\s*date\s*:?\s*$")
_BARE_NUMERIC_DATE_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")


def find_statement_due_date(text):
    """The Due Date a telecom/utility statement states directly in its own
    header, or "" if not found - normalize with invoice_schema._normalize_
    date before use, same as any other hand-read date.
    Sample: find_statement_due_date("Due Date 13 Dec 2026") -> "13 Dec 2026"
    """
    m = _STATEMENT_DUE_DATE_RE.search(text or "")
    if m:
        return m.group(1).strip()
    # Fallback for the label/value-on-separate-rows layout above - only
    # tried once the ordinary same-line read has already failed, and only
    # for a label line that truly has nothing else on it (so a layout
    # where the value genuinely IS on the same or next line always keeps
    # using that, more direct, read instead). Takes the CLOSEST bare
    # dd/mm/yyyy-shaped date on one of the few rows right before the
    # label - close enough that an unrelated date elsewhere on the page
    # (the invoice date, a reading period) is very unlikely to sit
    # between the two.
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if _DUE_DATE_LABEL_ONLY_RE.match(line):
            for j in range(i - 1, max(i - 6, -1), -1):
                dm = _BARE_NUMERIC_DATE_RE.search(lines[j])
                if dm:
                    return dm.group(0)
            break
    return ""


def find_utility_bill_amount(text):
    """The Bill Amount (Net Payable quick-pay total) a utility bill states
    in its own header, or None if not found.
    Sample: find_utility_bill_amount("Bill Amount Rs.1,00,504/-") -> 100504.0
    """
    m = _BILL_AMOUNT_RE.search(text or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


# A utility bill's own street address sits under its "Distribution" field
# (TANGEDCO's own electricity-circle terminology), not under any ordinary
# "Buyer Address"/"Address" label at all - anchor_extract.py has nothing
# to anchor on, so it instead reads some nearby, unrelated grid cell by
# mistake (e.g. "Distribution Habibula Road, rvie Connection Number" - the
# real address glued onto a garbled fragment of a totally different row).
# The "Distribution" row is itself a multi-column grid row ("Distribution
# | Habibula Road | Tariff Applied | LM51 | ..."), so only its own very
# next cell (split the same 2+-space way as find_utility_consumer_name) is
# the actual address - everything after it belongs to unrelated fields.
_DISTRIBUTION_ADDR_RE = re.compile(r"(?i)^\s*distribution\b")


def find_utility_distribution_address(text):
    """The street address off a utility bill's own "Distribution" grid
    row (see note above), or "" if not found.
    Sample: find_utility_distribution_address(
        "Distribution    Habibula Road    Tariff Applied    LM51"
    ) -> "Habibula Road"
    """
    for line in (text or "").splitlines():
        if _DISTRIBUTION_ADDR_RE.match(line):
            parts = re.split(r"\s{2,}", line.strip())
            if len(parts) >= 2 and parts[1].strip():
                return parts[1].strip()
            break
    return ""


# This statement family (telecom AND utility alike) states its own real
# registered/corporate address under a "Registered Office:" caption, not
# under any ordinary Seller-Address label anchor_extract.py knows to look
# for - without it, the generic letterhead-address reader falls back to
# some unrelated nearby text instead (e.g. Bharti Airtel's own garbled
# page-3 section heading "FIXEDLINE AND Wi-Fi SERVICES", or TANGEDCO's own
# "Section" grid-cell value "NUNGAMBAKKAM"). Cut off before the phone/
# e-mail/website contact text that's glued directly onto the same line
# with no real separator - that part was never meant to be part of the
# address. invoice_schema.py still needs to strip the company name's own
# text (also glued on, right after the caption) and reflow the remainder
# through its usual multi-line address splitter.
_REGISTERED_OFFICE_RE = re.compile(
    r"(?i)registered\s*office\s*:?\s*(.+?)"
    r"(?:[.\s]*\btel\.?\s*:?\s*\+?\d|[.\s]*\be-?\s*mail\b|[.\s]*\bwebsite\b|$)"
)


def find_statement_registered_office(text):
    """The seller's real address off this statement family's own
    "Registered Office:..." caption (see note above), or "" if not found.
    The caller still needs to strip the seller's own name from the front
    of the result and reflow it - this only isolates the caption's value
    from the contact text glued onto the same line after it.
    Sample: find_statement_registered_office(
        "Registered Office:Bharti Airtel LimitedPlot No.16Udyog "
        "ViharPhase lVGurugram-122015,HaryanaIndia.Tel+91-124-4248655"
    ) -> "Bharti Airtel LimitedPlot No.16Udyog ViharPhase lVGurugram-122015,HaryanaIndia"
    """
    m = _REGISTERED_OFFICE_RE.search(text or "")
    return m.group(1).strip(" ,.-") if m else ""
    return ""
