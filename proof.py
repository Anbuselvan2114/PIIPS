"""
Proof of the values read from a SCAN.

A scanned bill may reach READY TO LOAD only when every value taken from it is
proven; otherwise it goes to UNSUPPORTED as "Poor PDF", naming the fields. A
value is proven when two separate readings of the same print agree
(ocr_engine._second_look), or when it proves itself: a GSTIN by its check
digit, a quantity by rate and amount. The vendor's own earlier invoices can
only reject a reading that contradicts them - they never supply, replace or
complete a value.

A born-digital PDF carries its own text, so nothing was "read" and nothing
here applies to it.
"""

import difflib
import re

POOR_PDF = "Poor PDF"

# Amounts first: neighbouring columns can be read as one ("3,000.00540.00").
_NUMBER_RES = (re.compile(r"\d[\d,]*(?:\.\d{2}|\.\d)?"), re.compile(r"\d[\d,]*(?:\.\d+)?"))
_DATE_RE = re.compile(
    r"\d{1,2}\s*[-/.–— ]*\s*(?:[A-Za-z0]{3,9}[-/.,'–— ]*\d{2,4}|\d{1,2}[-/.–—]\d{2,4})")


def _alike(k):
    """In words, capital I, small l and "!" are the same printed stroke."""
    return k.replace("I", "L")


def _readings(pages):
    """[(first reading, second reading)] of every printed line."""
    return [(b.get("text") or "", b.get("second") or "")
            for page in pages or [] for b in page.get("Boxes") or []
            if b.get("second") and not b.get("handwritten") and not b.get("table_line")]


def _numbers(text):
    found = set()
    for m in (n for rx in _NUMBER_RES for n in rx.findall(text)):
        try:
            found.add(round(float(m.replace(",", "")), 2))
        except ValueError:
            pass
    return found


def _dates(text):
    import invoice_schema
    text = re.sub(r"(?i)(?<![a-z])ju[i1|](?![a-z])", "Jul", text)     # "8-JuI-26"
    return {d for d in (invoice_schema._normalize_date(m) for m in _DATE_RE.findall(text)) if d}


class _Page:
    """What both readings of the bill agree on."""

    def __init__(self, pages):
        import ocr_engine
        self.key = ocr_engine.reading_key
        lines = _readings(pages)
        self.pairs = [(self.key(a), self.key(b)) for a, b in lines]
        self.words = [tuple(_alike(self.key(t.replace("!", "I"))) for t in line) for line in lines]
        self.numbers, self.dates = set(), set()
        for a, b in lines:
            self.numbers |= _numbers(a) & _numbers(b)
            self.dates |= _dates(a) & _dates(b)

    def code(self, value):
        """A number or code: the exact characters, in one printed line or
        split over two."""
        k = self.key(value)
        has = lambda part: any(part in a and part in b for a, b in self.pairs)  # noqa: E731
        whole = {a for a, b in self.pairs if a == b}     # a last digit alone on the next line
        return not k or has(k) or any(
            has(k[:i]) and (has(k[i:]) if len(k) - i >= 3 else k[i:] in whole)
            for i in range(3, len(k)))

    def _has(self, k):
        k = _alike(k)
        return any(k in a and k in b for a, b in self.words)

    def text(self, value):
        """The whole value, or else each of its words, is in both readings
        (a value printed over two lines is proven piece by piece)."""
        k = self.key(value)
        if not k or self._has(k):
            return True
        for word in re.split(r"[\s,;:()/-]+", str(value)):
            w = self.key(word)
            if not w or self._has(w):
                continue
            if not any(self._has(w[:i]) and self._has(w[i:]) for i in range(3, len(w) - 2)):
                return False
        return True

    def number(self, value):
        try:
            return round(float(str(value).replace(",", "")), 2) in self.numbers
        except ValueError:
            return False


def invoice_no_shape(number):
    """"EM-000981/26-27" -> "EM-#/#-#": the letters and separators, which stay
    the same from one invoice of a vendor to the next. The length of a number
    does not count - vendors do change it (0079 -> 00128)."""
    return re.sub(r"\d+", "#", re.sub(r"\s", "", str(number or "")).upper())


def _near_miss(value, known):
    """True when `value` is not one of the vendor's known values but so close
    to one that it can only be a misreading of it."""
    flat = [re.sub(r"[^a-z0-9]", "", str(k).lower()) for k in known]
    v = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    return bool(v) and v not in flat and any(
        difflib.SequenceMatcher(None, v, k, autojunk=False).ratio() >= 0.85 for k in flat if k)


def contradictions(data, history):
    """Fields that contradict the vendor's own earlier invoices. `history` is
    database.vendor_history()[seller GSTIN], or None for a new vendor."""
    if not history:
        return []
    wrong = []
    shapes = {invoice_no_shape(n) for n in history.get("invoice_no", ())}
    if (len(history.get("invoice_no", ())) >= 3 and len(shapes) == 1
            and invoice_no_shape(data.get("invoice_no")) not in shapes):
        wrong.append("Vendor Invoice No.")
    if _near_miss(data.get("seller_name"), history.get("name", ())):
        wrong.append("Vendor Name")
    pin, pins = str(data.get("seller_pincode") or ""), history.get("pin", ())
    if len(pin) == 6 and pins and pin not in pins and any(
            len(p) == 6 and sum(a != b for a, b in zip(pin, p)) == 1 for p in pins):
        wrong.append("Vendor PIN Code")
    return wrong


def read_twice(code, pages):
    """True when both readings of one line, handwritten or printed, show this
    very code."""
    import gl_code
    from ocr_engine import reading_key

    def shows(text):
        # A G/L code is digits only, so "403o1011" can only be 40301011.
        return k in reading_key(text) or (k.isdigit() and any(
            gl_code._normalize_digits(w) == k for w in re.findall(r"\w{4,}", str(text or ""))))

    k = reading_key(code)
    return any(shows(b.get("text")) and shows(b.get("second"))
               for page in pages or [] for b in page.get("Boxes") or [])


def unproven(data, pages, invoice_type="", history=None):
    """Names of the fields of one scanned invoice that could not be proven.
    Empty = every value taken from the scan is certain."""
    import anchor_extract
    page = _Page(pages)
    bad = []

    def check(label, ok):
        if not ok and label not in bad:
            bad.append(label)

    check("Vendor Invoice No.", page.code(data.get("invoice_no")))
    date = str(data.get("invoice_date") or "")
    check("Invoice Date", not date or date in page.dates)
    for label, field in (("Vendor GST No.", "seller_gstin"), ("Location GST No.", "buyer_gstin"),
                         ("Location GST No.", "consignee_gstin")):
        code = str(data.get(field) or "")
        check(label, not code or anchor_extract._gstin_checksum_ok(code))
    check("Vendor Name", page.text(data.get("seller_name")))
    # An EXPENSES bill is shipped to whoever it is billed to (see processor.py).
    ship, ship_city, ship_pin = (
        ("buyer", "buyer_city", "buyer_pincode") if invoice_type == "EXPENSES"
        else ("consignee", "consignee_city", "Ship_to_Post_Code"))
    for label, side, city, pin in (
            ("Vendor Address", "seller", "Pay_to_City", "seller_pincode"),
            ("Ship-to Address", ship, ship_city, ship_pin)):
        address = " ".join(str(data.get(f"{side}_address{i}") or "") for i in (1, 2)).strip()
        town = str(data.get(city) or "")
        # The city is a name from the list of known cities, not raw text.
        printed = re.sub(re.escape(town) + r"\W*$", "", address, flags=re.I) if town else address
        check(label, page.text(printed) and page.code(data.get(pin)))
    check("Ship-to Name", page.text(data.get(f"{ship}_name")))
    # Page totals added up to lines (see ocr_engine._extract_repeated_total_item):
    # their wording is configured and their amounts are sums, proven together
    # by the printed total they add up to.
    summary = [i for i in data.get("items") or [] if i.get("_summary_line")]
    if summary:
        check("Line Amount", page.number(sum(float(i.get("Amount") or 0) for i in summary)))
    for item in data.get("items") or []:
        if item.get("_summary_line"):
            continue
        check("Description", page.text(item.get("Description")))
        check("HSN/SAC Code", page.code(item.get("HSN") or item.get("HSN_Code") or item.get("hsn")))
        amount, rate, quantity = item.get("Amount"), item.get("rate"), item.get("Quantity")
        check("Line Amount", amount in (None, "") or page.number(amount))
        try:
            product = abs(float(quantity) * float(str(rate).replace(",", "")) - float(amount))
        except (TypeError, ValueError):
            product = None
        if product is None or product > max(1.0, 0.005 * float(amount or 0)):
            check("Quantity", quantity in (None, "") or page.number(quantity))
            check("Unit Cost", rate in (None, "") or page.number(rate))
    if invoice_type == "EXPENSES":
        for code in data.get("_gl_codes") or []:
            check("G/L Code", read_twice(code, pages))
    for label in contradictions(data, history):
        check(label, False)
    return bad


def poor_pdf_reason(fields):
    """Sample: "Poor PDF - not clear: Invoice Date, Vendor Name. Please upload
    a clearer PDF." """
    return f"{POOR_PDF} - not clear: {', '.join(fields).rstrip('.')}. Please upload a clearer PDF."
