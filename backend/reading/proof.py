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
    from backend.reading import invoice_schema
    text = re.sub(r"(?i)(?<![a-z])ju[i1|](?![a-z])", "Jul", text)     # "8-JuI-26"
    return {d for d in (invoice_schema._normalize_date(m) for m in _DATE_RE.findall(text)) if d}


class _Page:
    """What both readings of the bill agree on."""

    def __init__(self, pages):
        from backend.reading import ocr_engine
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
    from backend.reading.format_model import MODEL_FILE
    try:
        stamp = os.path.getmtime(MODEL_FILE)
        if _VENDOR_SHAPES is None or _VENDOR_SHAPES[0] != stamp:
            with open(MODEL_FILE, encoding="utf-8") as fp:
                shapes, owners, addresses = {}, {}, {}
                for fmt in json.load(fp).get("formats", []):
                    owner = str(fmt.get("seller_gstin") or fmt.get("invoice_no_vendor_gstin")
                                or "").strip().upper()
                    owners[fmt.get("name")] = owner
                    if owner and fmt.get("invoice_no_shapes"):
                        shapes.setdefault(owner, set()).update(fmt["invoice_no_shapes"])
                    if isinstance(fmt.get("vendor_address"), dict):
                        addresses[fmt.get("name")] = fmt["vendor_address"]
            _VENDOR_SHAPES = (stamp, shapes, owners, addresses)
    except (OSError, ValueError):
        return set()
    gstin = str(gstin or "").strip().upper()
    if format_name and _VENDOR_SHAPES[2].get(format_name) != gstin:
        return set()
    return _VENDOR_SHAPES[1].get(gstin, set())


_GSTIN_SHAPE_RE = re.compile(r"^(\d{2})[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
# State codes of GST Nos.: 01-38, 97 (other territory), 99 (centre).
_GSTIN_STATES = {f"{n:02d}" for n in range(1, 39)} | {"97", "99"}


def gstin_valid(code):
    """A GST No. that is right in every part: 15 characters, a real state
    code (1-2), a PAN (3-12: 5 letters, 4 digits, 1 letter), an entity
    number (13), "Z" (14) and the right check character (15).
    Sample: gstin_valid("33AABFI4973R1ZT") -> True; gstin_valid("33AABFI4073R1ZT") -> False"""
    from backend.reading import anchor_extract
    code = str(code or "").strip().upper()
    m = _GSTIN_SHAPE_RE.match(code)
    return bool(m) and m.group(1) in _GSTIN_STATES and anchor_extract._gstin_checksum_ok(code)


# Characters a scan mixes up with each other (both ways).
_GSTIN_LOOK_ALIKES = {frozenset(p) for p in (
    "09", "08", "06", "0O", "0D", "0Q", "1I", "1L", "17", "2Z", "38", "35", "56", "58", "5S",
    "68", "6G", "8B", "89", "OQ", "OD", "CG", "EF", "MN", "UV")}


_GST_TAX_RE = re.compile(r"(?i)\b(?:C|S|I|UT)\s?GST\b")
_TAX_INVOICE_RE = re.compile(r"(?i)\btax\s*invoice\b")
# "GSTIN", "GST No.", "GST Reg" - and the same misread ("OSTIN", "GST1N").
_GST_LABEL_RE = re.compile(r"(?i)(?:\b[GOCQ0]S[T7][I1lL!|][NM]\b|\bGST\s*(?:IN|NO|N0|REG|NUMBER|#))")
_PARTY_CAPTION_RE = re.compile(
    r"(?i)(?:buyer|consignee|bill(?:ed)?\s*to|ship(?:ped)?\s*to|billing|shipping|delivery\s*address|"
    r"customer|sold\s*to|party|m/s)")


def vendor_registered_signs(data, pages):
    """Why the vendor of a bill whose GST No. was read blank is in fact
    GST-registered ([] = nothing says so: an unregistered vendor).
      1. GST tax charged (CGST/SGST/IGST/UTGST, or a GST % on a line) -
         an unregistered vendor cannot charge GST;
      2. the vendor's template was trained with a GST No.;
      3. a GST label printed in the vendor's block (above the Buyer /
         Consignee captions) - the number after it was not read;
      4. this vendor's earlier bills carried a GST No.;
      5. the bill is titled "Tax Invoice".
    Sample: vendor_registered_signs({"items": [{"TaxPercentage": 18}]}, []) -> ["GST tax charged"]"""
    boxes = [b for p in pages or [] for b in (p.get("Boxes") or [])]
    text = " ".join(str(b.get("text") or "") for b in boxes)
    signs = []
    rates = []
    for item in data.get("items") or []:
        try:
            rates.append(float(item.get("TaxPercentage") or 0))
        except (TypeError, ValueError):
            pass
    if any(r > 0 for r in rates) or _GST_TAX_RE.search(text):
        signs.append("GST tax charged")
    if format_vendor_gstin(data.get("_format_name")):
        signs.append("vendor's template has a GST No.")
    first_page = (pages or [{}])[0].get("Boxes") or []
    captions = [b["top"] for b in first_page if _PARTY_CAPTION_RE.search(str(b.get("text") or ""))]
    vendor_block_end = min(captions) if captions else None
    if vendor_block_end is not None and any(
            b["top"] < vendor_block_end and _GST_LABEL_RE.search(str(b.get("text") or ""))
            for b in first_page):
        signs.append("GST label printed in the vendor's block")
    if data.get("_registered_before"):
        signs.append("vendor's earlier bills have a GST No.")
    if _TAX_INVOICE_RE.search(text):
        signs.append("titled Tax Invoice")
    return signs


# What a look-alike character really is, by the kind of position it sits in.
_AS_DIGIT = {"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "|": "1", "S": "5", "B": "8", "Z": "2", "G": "6"}
_AS_LETTER = {"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G"}
# GST No. layout (user rules 2026-12-18): 1-2 state code - digits; 3-7 PAN
# letters; 8-11 PAN digits; 12 PAN letter; 13 registration number for the
# same PAN in the state - a digit; 14 always "Z"; 15 check character.
_GSTIN_KINDS = "DDLLLLLDDDDLDZ"


def fix_gstin_shape(code):
    """A GST No. printed or read with a look-alike character in a position
    that cannot hold it ("06AAMCD0910DIZ6": letter I as the registration
    number) put right, position by position - but only when the number as
    printed fails its check and the corrected one passes it; "" otherwise.
    The check character (15th) is never changed.
    Sample: fix_gstin_shape("06AAMCD0910DIZ6") -> "06AAMCD0910D1Z6"
            fix_gstin_shape("33AABCP8005C2ZZ") -> "" (already right)"""
    raw = re.sub(r"[^A-Z0-9|]", "", str(code or "").upper())
    if len(raw) != 15 or gstin_valid(raw):
        return ""
    out = []
    for ch, kind in zip(raw, _GSTIN_KINDS):
        if kind == "D" and not ch.isdigit():
            ch = _AS_DIGIT.get(ch, ch)
        elif kind == "L" and not ch.isalpha():
            ch = _AS_LETTER.get(ch, ch)
        elif kind == "Z" and ch != "Z":
            ch = "Z" if ch in "2" else ch
        out.append(ch)
    fixed = "".join(out) + raw[14]
    # PAN 4th character (GST 6th) is the holder type: C company, P person,
    # F firm/LLP, H HUF, T trust, A AOP, B BOI, G government, J artificial
    # juridical person, L local authority (E, K also issued).
    if fixed[5] not in _PAN_HOLDER_TYPES:
        return ""
    return fixed if fixed != raw and gstin_valid(fixed) else ""


_PAN_HOLDER_TYPES = set("ABCEFGHJKLPT")


def complete_gstin(read, known):
    """The party's own known GST No. (a vendor's from its template, a
    customer location's from its template's Location GST Reg. No. - never one
    party's for another) when `read` is that number misread in
    exactly one look-alike character and `read` itself fails the check
    character; "" otherwise. Never used for a blank, a number that passes
    its check, two or more differences, or a difference in the state code
    (first two digits).
    Sample: complete_gstin("33AABFI4073R1ZT", "33AABFI4973R1ZT") -> "33AABFI4973R1ZT"
            complete_gstin("33AABFI4071R1ZT", "33AABFI4973R1ZT") -> "" """
    from backend.reading import anchor_extract
    read = re.sub(r"[^A-Z0-9]", "", str(read or "").upper())
    known = str(known or "").upper()
    if len(read) != 15 or len(known) != 15 or read == known:
        return ""
    if gstin_valid(read) or not gstin_valid(known):
        return ""
    diff = [i for i in range(15) if read[i] != known[i]]
    if len(diff) != 1 or diff[0] < 2 or frozenset(read[diff[0]] + known[diff[0]]) not in _GSTIN_LOOK_ALIKES:
        return ""
    return known


def format_vendor_gstin(format_name):
    """GST No. of the vendor whose template `format_name` is ("" if the
    template has none). Only ever used to refuse, never to fill a value in.
    Sample: format_vendor_gstin("format32") -> 27BITPS2801M1ZM"""
    if not format_name:
        return ""
    vendor_invoice_no_shapes("")          # loads the template cache
    return (_VENDOR_SHAPES or (None, {}, {}))[2].get(format_name) or ""


def format_vendor_address(format_name):
    """The vendor address confirmed by the user on template `format_name`
    ({"address1", "address2", "city", "pincode"} kept as "vendor_address" in
    format_model.json), or {} when none was confirmed.
    Sample: format_vendor_address("format99") -> {"address1": "No. 144, ...", ...}"""
    if not format_name:
        return {}
    vendor_invoice_no_shapes("")          # loads the template cache
    cache = _VENDOR_SHAPES or (None, {}, {}, {})
    return dict(cache[3].get(format_name) or {}) if len(cache) > 3 else {}


def _house_numbers(text):
    """Numbers of 1-5 digits in an address (house / door numbers), leaving
    out a PIN and a run of zeros read from an unclear PIN ("Chen-000")."""
    return {n for n in re.findall(r"\d+", str(text or "")) if len(n) <= 5 and set(n) != {"0"}}


def known_address_matches(read_lines, known):
    """True when an unclear vendor address reading is the user-confirmed
    address of the same vendor: every house number of the confirmed address
    is read, no other house number is, and the reading is still alike
    (similarity >= 0.5 on letters and digits). Used only on a scan, only
    with the template of this same vendor (see unproven).
    Sample: known_address_matches(["Rozotered Ofica No 144.kRrMaig.AmsSehi.Chean"],
                                  {"address1": "No. 144, N.P.K.R.R. Maaligai, Anna Salai"}) -> True
            known_address_matches(["No 145, NPKRR Maaligai"], ...same...) -> False"""
    stored = " ".join(str(known.get(k) or "") for k in ("address1", "address2"))
    target = _flat(stored + " " + str(known.get("city") or ""))
    numbers = _house_numbers(stored)
    if not target or not numbers:
        return False
    for line in read_lines:
        line = str(line or "")
        if not line.strip() or _house_numbers(line) != numbers:
            continue
        if difflib.SequenceMatcher(None, _flat(line), target, autojunk=False).ratio() >= 0.5:
            return True
    return False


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


def join_split_invoice_no(number, pages, shapes):
    """An invoice No. printed with a space inside it ("GST 25-26/4119") whose
    first part alone was read ("GST"): when the word right after it on the
    same PDF completes one of the vendor's shapes, the whole number as
    printed - else "". Only this PDF's own text is used, and only when
    exactly one join fits.
    Sample: join_split_invoice_no("GST", pages, {"GST#-#/#"}) -> "GST 25-26/4119" """
    number = str(number or "").strip()
    if not number or not shapes:
        return ""
    texts = []
    for page in pages or []:
        texts.append(page.get("Text") or "")
        texts.append(" ".join(b.get("text", "") for b in page.get("Boxes") or []))
    found = set()
    pattern = re.compile(r"(?<![A-Za-z0-9])" + re.escape(number) + r"[ \t]+(\S+)")
    for text in texts:
        for m in pattern.finditer(text):
            joined = f"{number} {m.group(1)}"
            if invoice_no_shape(joined) in shapes:
                found.add(joined)
    return found.pop() if len(found) == 1 else ""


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
    from backend.reading import gl_code
    from backend.reading.ocr_engine import reading_key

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
    from backend.reading import anchor_extract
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
    # Mandatory fields are never blank: a scan that still has one empty
    # after the zoomed re-read (ocr_engine._missed_header_boxes) goes to
    # Poor PDF, never on with the field left out.
    check("Vendor Invoice No.", bool(number.strip()) and page.code(number))
    date = str(data.get("invoice_date") or "")
    check("Invoice Date", bool(date.strip()) and date in page.dates)
    # A vendor GST No. misread in one look-alike character ("4073" for
    # "4973"): its check character fails, and it is the matched vendor's own
    # GST No. but for that one character - completed from the vendor's
    # template, with a note (user-approved 2026-12-17, like the PIN).
    read_gstin = str(data.get("seller_gstin") or "")
    fixed_gstin = complete_gstin(read_gstin, format_vendor_gstin(data.get("_format_name")))
    if fixed_gstin:
        data["seller_gstin"] = fixed_gstin
        data.setdefault("value_repairs", []).append(
            f"Vendor GST No. read as \"{read_gstin}\" on this scan, completed to {fixed_gstin} "
            f"from this vendor's template - please check.")
    # The same for the customer (our receiving location): compared only
    # with that location's own GST No. configured on the template.
    for field in ("buyer_gstin", "consignee_gstin"):
        read_gstin = str(data.get(field) or "")
        fixed_gstin = complete_gstin(read_gstin, data.get("_location_gstin"))
        if fixed_gstin:
            data[field] = fixed_gstin
            data.setdefault("value_repairs", []).append(
                f"Location GST No. read as \"{read_gstin}\" on this scan, completed to "
                f"{fixed_gstin} from this location's template - please check.")
    for label, field in (("Vendor GST No.", "seller_gstin"), ("Location GST No.", "buyer_gstin"),
                         ("Location GST No.", "consignee_gstin")):
        # Printed but misread, mis-spelt, wrong shape or wrong length: not
        # clear (user rule 2026-12-17).
        code = str(data.get(field) or "").strip()
        check(label, not code or gstin_valid(code))
    # A blank vendor GST No. means an unregistered vendor only when nothing
    # says the vendor is registered; otherwise its GST No. was printed and
    # not read - not clear.
    if not str(data.get("seller_gstin") or "").strip() and vendor_registered_signs(data, pages):
        check("Vendor GST No.", False)
    check("Vendor Name", bool(str(data.get("seller_name") or "").strip())
          and page.text(data.get("seller_name")))
    # An EXPENSES bill is shipped to whoever it is billed to (see processor.py).
    ship, ship_city, ship_pin = (
        ("buyer", "buyer_city", "buyer_pincode") if invoice_type == "EXPENSES"
        else ("consignee", "consignee_city", "Ship_to_Post_Code"))
    for label, side, city, pin, kind in (
            ("Vendor Address", "seller", "Pay_to_City", "seller_pincode", "vendor"),
            ("Ship-to Address", ship, ship_city, ship_pin, "ship")):
        address = " ".join(str(data.get(f"{side}_address{i}") or "") for i in (1, 2)).strip()
        if kind == "ship" and invoice_type == "EXPENSES" and not address:
            # An EXPENSES bill that prints no Ship-to address at all: it is
            # filled after this check by the user-approved rule (configured
            # office by GST No. + PIN, else the Ship-to name - see
            # processor._fill_missing_address), so nothing here is unclear.
            # A printed address that is not clear still fails below.
            continue
        town = str(data.get(city) or "")
        # The city is a name from the list of known cities, not raw text.
        printed = re.sub(re.escape(town) + r"\W*$", "", address, flags=re.I) if town else address
        address_ok, pin_ok = page.text(printed), page.code(data.get(pin))
        if kind == "vendor" and not (address_ok and pin_ok):
            # A vendor address too faint to read on this scan, when the user
            # has confirmed this vendor's address on its template: used only
            # if what was read is clearly that address (same house number,
            # alike - see known_address_matches), with a note to check.
            known = format_vendor_address(data.get("_format_name"))
            if (known and format_vendor_gstin(data.get("_format_name"))
                    == str(data.get("seller_gstin") or "").strip().upper()
                    and known_address_matches([data.get("seller_address1"), data.get("seller_address2"),
                                               address], known)):
                data["seller_address1"] = data["Pay_to_Address1"] = known.get("address1", "")
                data["seller_address2"] = data["Pay_to_Address2"] = known.get("address2", "")
                if known.get("city"):
                    data[city] = known["city"]
                for key in ("seller_pincode", "Pay_to_Post_Code", "pincode"):
                    data[key] = known.get("pincode", "")
                data.setdefault("value_repairs", []).append(
                    "Vendor address was not clear on this scan; it is taken from this vendor's "
                    "template (confirmed address) - please check.")
                address = " ".join(str(data.get(f"seller_address{i}") or "") for i in (1, 2)).strip()
                address_ok = pin_ok = bool(address) and bool(known.get("pincode"))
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
        check(label, bool(address) and address_ok)
        check(label.replace("Address", "PIN Code"), pin_ok)
    # An English word of an address read with a look-alike digit ("FLO0R"):
    # spelled right after the check above, which compares the scan as read.
    from backend.reading import english_words
    for key in ("seller_address1", "seller_address2", "Pay_to_Address1", "Pay_to_Address2",
                "buyer_address1", "buyer_address2", "consignee_address1", "consignee_address2"):
        if data.get(key):
            data[key] = english_words.fix(data[key])
    check("Ship-to Name", bool(str(data.get(f"{ship}_name") or "").strip())
          and page.text(data.get(f"{ship}_name")))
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


INCOMPLETE_INVOICE = ("Incomplete invoice - the Vendor Invoice No., Vendor GST No. and Vendor "
                      "Address are not in this PDF. Please upload the full invoice (all pages).")


def vendor_part_missing(data):
    """True when none of the vendor's own details was found: no Vendor
    Invoice No., no Vendor GST No. and no Vendor Address. The file holds
    only part of the bill (a summary/statement page without the tax invoice
    pages), not a misread one.
    Sample: vendor_part_missing({"invoice_no": "", "seller_gstin": "",
    "seller_address1": ""}) -> True"""
    return not any(str(data.get(k) or "").strip() for k in (
        "invoice_no", "seller_gstin", "seller_address1", "seller_address2"))


def poor_pdf_reason(fields):
    """Sample: "Poor PDF - not clear: Invoice Date, Vendor Name. Please upload
    a clearer PDF." """
    return f"{POOR_PDF} - not clear: {', '.join(fields).rstrip('.')}. Please upload a clearer PDF."
