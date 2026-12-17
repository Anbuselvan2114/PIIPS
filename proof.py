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
OFF_PATTERN_REASON = ("Vendor Invoice No. {number} does not match this vendor's invoice numbers. "
                      "If the vendor has changed its invoice numbering, train this PDF as a new "
                      "sample and upload it again.")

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
    does not count - vendors do change it (0079 -> 00128) - nor does a month
    written into it (AUG -> OCT)."""
    number = re.sub(r"\s", "", str(number or "")).upper()
    # A month in the number changes from bill to bill like the digits do
    # ("ZCPLM2627AUG392" -> "ZCPLM2627OCT067").
    number = re.sub(r"(?<=[\d/\-])(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(?=\d)", "@", number)
    return re.sub(r"\d+", "#", number)


def _near_miss(value, known):
    """True when `value` is not one of the vendor's known values but so close
    to one that it can only be a misreading of it."""
    flat = [re.sub(r"[^a-z0-9]", "", str(k).lower()) for k in known]
    v = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    return bool(v) and v not in flat and any(
        difflib.SequenceMatcher(None, v, k, autojunk=False).ratio() >= 0.85 for k in flat if k)


_VENDOR_SHAPES = None


def vendor_invoice_no_shapes(gstin, format_name=None):
    """The vendor's own invoice No. rule: the shapes kept on its trained
    format in format_model.json ("invoice_no_shapes", added at every
    training - see format_model._learn_invoice_no_shape), or an empty set
    for a vendor with none. Re-read when the file changes.
    Never crosses from one vendor to another: with `format_name` (the
    template the bill matched) the rule is used only when that template
    belongs to this same GSTIN.
    Sample: vendor_invoice_no_shapes("27BITPS2801M1ZM") -> {"JIS/#-#/#"}"""
    global _VENDOR_SHAPES
    import json
    import os
    from format_model import MODEL_FILE
    try:
        stamp = os.path.getmtime(MODEL_FILE)
        if _VENDOR_SHAPES is None or _VENDOR_SHAPES[0] != stamp:
            with open(MODEL_FILE, encoding="utf-8") as fp:
                shapes, owners = {}, {}
                for fmt in json.load(fp).get("formats", []):
                    owner = str(fmt.get("seller_gstin") or fmt.get("invoice_no_vendor_gstin")
                                or "").strip().upper()
                    owners[fmt.get("name")] = owner
                    if owner and fmt.get("invoice_no_shapes"):
                        shapes.setdefault(owner, set()).update(fmt["invoice_no_shapes"])
            _VENDOR_SHAPES = (stamp, shapes, owners)
    except (OSError, ValueError):
        return set()
    gstin = str(gstin or "").strip().upper()
    if format_name and _VENDOR_SHAPES[2].get(format_name) != gstin:
        return set()
    return _VENDOR_SHAPES[1].get(gstin, set())


def invoice_no_off_pattern(data, history=None):
    """True when the invoice No. does not have one of its vendor's shapes:
    those set in invoice_no_patterns.json plus the vendor's accepted bills.
    False when the vendor has no shape set (nothing to compare with).
    Sample: invoice_no_off_pattern({"seller_gstin": "08AAFCC6416Q1Z6",
                                    "invoice_no": "R/2627/07461"}) -> True"""
    number = str(data.get("invoice_no") or "")
    known = vendor_invoice_no_shapes(data.get("seller_gstin"), data.get("_format_name"))
    if not number or not known:
        return False
    known = known | {invoice_no_shape(n) for n in (history or {}).get("invoice_no", ())}
    return invoice_no_shape(number) not in known


_MONTHS_RE = r"(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)"


def _number_tokens(number):
    """[(kind, text)] of an invoice No.: "#" for a run of digits, "@" for a
    month written in it, else the character itself (upper case).
    Sample: _number_tokens("R/26") -> [("R", "R"), ("/", "/"), ("#", "26")]"""
    tokens, text = [], re.sub(r"\s", "", str(number or ""))
    i = 0
    while i < len(text):
        digits = re.match(r"\d+", text[i:])
        month = re.match(_MONTHS_RE + r"(?=\d)", text[i:], re.I) if re.search(r"[\d/\-]$", text[:i]) else None
        if digits:
            tokens.append(("#", digits.group())); i += len(digits.group())
        elif month:
            tokens.append(("@", month.group())); i += 3
        else:
            tokens.append((text[i].upper(), text[i])); i += 1
    return tokens


_LOOKALIKE_LETTERS = {"L": "I", "1": "I", "|": "I", "0": "O", "5": "S", "8": "B", "2": "Z", "6": "G"}


def complete_invoice_no(number, shapes):
    """A scanned invoice No. that misses its vendor's shape by ONE letter or
    separator, put right from that shape - or "" when that is not certain.
    Only the vendor's fixed letters are ever restored, never a digit, and
    only when exactly one of the vendor's shapes fits.
    Sample: complete_invoice_no("R/2627/07461", {"RJ/#/#"}) -> "RJ/2627/07461"
    Sample: complete_invoice_no("J/2627/07461", {"RJ/#/#", "TJ/#/#"}) -> "" """
    import difflib
    read = _number_tokens(number)
    kinds = [k for k, _ in read]
    fixes = []
    for shape in shapes or ():
        want = list(shape)      # a shape is already "#"/"@"/characters
        ops = [op for op in difflib.SequenceMatcher(None, kinds, want, autojunk=False).get_opcodes()
               if op[0] != "equal"]
        if len(ops) != 1:
            continue
        tag, i1, i2, j1, j2 = ops[0]
        if max(i2 - i1, j2 - j1) != 1 or {"#", "@"} & set(kinds[i1:i2] + want[j1:j2]):
            continue
        # Never drop a character that was read (RJ -> RJI may be the
        # vendor's real new numbering), and a clearly different letter
        # (TJ for RJ) is never swapped - only a look-alike is (l for I).
        if tag == "delete" or (tag == "replace" and not _LOOKALIKE_LETTERS.get(kinds[i1]) == want[j1]
                               and not _LOOKALIKE_LETTERS.get(want[j1]) == kinds[i1]):
            continue
        # A letter shaped like a digit (O, I, S, B, Z, G) next to digits may
        # already have been read AS a digit ("...300TH" for "...30OTH"):
        # adding it would leave that wrong digit in place.
        beside = {read[i1 - 1][0] if i1 > 0 else "", read[i2][0] if i2 < len(read) else ""}
        if tag == "insert" and "#" in beside and set(want[j1:j2]) & set("OQDILSBZG"):
            continue
        around = (read[i1 - 1][1] if i1 > 0 else "") + (read[i2][1] if i2 < len(read) else "")
        lower = any(ch.islower() for ch in around)
        added = [(k, k.lower() if lower else k) for k in want[j1:j2]]
        fixes.append(read[:i1] + added + read[i2:])
    if len(fixes) != 1:
        return ""
    return "".join(text for _, text in fixes[0])


def contradictions(data, history):
    """Fields that contradict the vendor's own earlier invoices. `history` is
    database.vendor_history()[seller GSTIN], or None for a new vendor."""
    wrong = []
    if invoice_no_off_pattern(data, history):
        wrong.append("Vendor Invoice No.")
    if not history:
        return wrong
    shapes = {invoice_no_shape(n) for n in history.get("invoice_no", ())}
    if ("Vendor Invoice No." not in wrong
            and not vendor_invoice_no_shapes(data.get("seller_gstin"))
            and len(history.get("invoice_no", ())) >= 3 and len(shapes) == 1
            and invoice_no_shape(data.get("invoice_no")) not in shapes):
        wrong.append("Vendor Invoice No.")
    if _near_miss(data.get("seller_name"), history.get("name", ())):
        wrong.append("Vendor Name")
    pin, pins = str(data.get("seller_pincode") or ""), history.get("pin", ())
    if len(pin) == 6 and pins and pin not in pins and any(
            len(p) == 6 and sum(a != b for a, b in zip(pin, p)) == 1 for p in pins):
        wrong.append("Vendor PIN Code")
    return wrong


def _flat(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


_DIGIT_LOOKALIKES = str.maketrans("OoQDlI|!iSsBZz", "00001111155822")


def complete_pin(read, address, earlier):
    """The PIN of a scanned bill whose PIN could not be read with certainty,
    completed from the vendor's earlier accepted bills - or "" when that is
    not safe. Only when:
      - this bill's address is the same as theirs (a vendor's other branch
        has another address, and a new address is never completed),
      - at least 2 of those bills agree on one PIN for it, and none disagree,
      - what WAS read matches that PIN: letters that look like digits
        (O, l, I, S, B, Z) count as those digits; at most 2 characters were
        unreadable, of which at most 1 was read as another digit; or 1 digit
        is missing. A clearly different PIN (600034 for 600017) is never
        replaced.
    `earlier` = [(address, pin)] of the vendor's last accepted bills.
    Sample: complete_pin("6OO0l7", "No 22 Habibullah Road T Nagar Chennai",
                         [("No 22 Habibullah Road T Nagar Chennai", "600017")] * 2) -> "600017" """
    read, here = re.sub(r"\s", "", str(read or "")), _flat(address)
    if not read or len(here) < 10:
        return ""
    pins = {}
    for their_address, pin in earlier or ():
        there = _flat(their_address)
        if there and difflib.SequenceMatcher(None, here, there, autojunk=False).ratio() >= 0.9:
            pins[pin] = pins.get(pin, 0) + 1
    if len(pins) != 1:
        return ""
    (pin, count), = pins.items()
    if count < 2 or not re.fullmatch(r"[1-9]\d{5}", pin):
        return ""
    read = read.translate(_DIGIT_LOOKALIKES)
    if len(read) == 6:
        wrong = [(a, b) for a, b in zip(read, pin) if a != b]
        if len(wrong) <= 2 and sum(a.isdigit() for a, _ in wrong) <= 1:
            return pin
    if len(read) == 5 and any(pin[:i] + pin[i + 1:] == read for i in range(6)):
        return pin
    return ""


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

    number = str(data.get("invoice_no") or "")
    if number and invoice_no_off_pattern(data, history) and page.code(number):
        # Read clearly, but one letter of the vendor's fixed prefix is off
        # ("R/2627/07461" for "RJ/2627/07461"): restored from the vendor's
        # own invoice No. shapes - its digits are always the bill's own.
        known = vendor_invoice_no_shapes(data.get("seller_gstin"), data.get("_format_name")) | {
            invoice_no_shape(n) for n in (history or {}).get("invoice_no", ())}
        fixed = complete_invoice_no(number, known)
        if fixed:
            data["invoice_no"] = fixed
            data.setdefault("value_repairs", []).append(
                f"Vendor Invoice No. read as \"{number}\" on this scan, completed to {fixed} "
                f"from this vendor's invoice numbers - please check.")
    check("Vendor Invoice No.", page.code(number))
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
    for label, side, city, pin, kind in (
            ("Vendor Address", "seller", "Pay_to_City", "seller_pincode", "vendor"),
            ("Ship-to Address", ship, ship_city, ship_pin, "ship")):
        address = " ".join(str(data.get(f"{side}_address{i}") or "") for i in (1, 2)).strip()
        town = str(data.get(city) or "")
        # The city is a name from the list of known cities, not raw text.
        printed = re.sub(re.escape(town) + r"\W*$", "", address, flags=re.I) if town else address
        address_ok, pin_ok = page.text(printed), page.code(data.get(pin))
        if address_ok and not pin_ok:
            # A misread PIN at an address this vendor has billed from
            # before: complete it from those bills (see complete_pin), and
            # show the user that it was completed.
            read = str(data.get(pin) or "")
            fixed = complete_pin(read, address, (history or {}).get(kind + "_addresses"))
            if fixed:
                keys = (("seller_pincode", "Pay_to_Post_Code", "pincode") if kind == "vendor"
                        else (pin, "Ship_to_Post_Code"))
                for key in keys:
                    data[key] = fixed
                data.setdefault("pin_repairs", []).append(
                    f"{'Vendor' if kind == 'vendor' else 'Ship-to'} PIN code was not clear on "
                    f"this scan (read as \"{read}\"); {fixed} is taken from this vendor's "
                    f"earlier bills with the same address - please check.")
                pin_ok = True
        check(label, address_ok)
        check(label.replace("Address", "PIN Code"), pin_ok)
    # An English word of an address read with a look-alike digit ("FLO0R"):
    # spelled right after the check above, which compares the scan as read.
    import english_words
    for key in ("seller_address1", "seller_address2", "Pay_to_Address1", "Pay_to_Address2",
                "buyer_address1", "buyer_address2", "consignee_address1", "consignee_address2"):
        if data.get(key):
            data[key] = english_words.fix(data[key])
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
