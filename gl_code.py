"""
Hand-written "GL Code" detection for SERVICE invoices.

SERVICE never calls Service First (see service_api.py), so a line's
Purchase Line "No." normally just falls back to the business template's
own static value (see excel_export._freight_line_override). Some
accounts users instead write the correct No. directly onto the scanned
page as a hand-written "GL Code" annotation - either one code for the
whole invoice, or a numbered list with one code per line item, e.g.:

    GL Code:- 40401014

    GL Code:
    1. 9992
    2. 9898787

A single code applies to every line item on the invoice; a numbered
list applies its Nth code to the invoice's Nth line item, in order (see
processor.py's SERVICE branch for how codes are distributed onto items -
this module only finds and parses them, same division of responsibility
as buyer_order.py/vendor_code.py for their own hand-written fields).
"""

import re

# The caption itself - "/" or "." punctuation between "G" and "L"
# tolerated or absent, case-insensitive. The "L" itself is also accepted
# as a garbled "t" (a handwritten "L" is routinely misread as "t" by
# OCR - e.g. "G/t Code").
_LABEL_RE = re.compile(r"(?i)\bg[\s/.]*[lt]\s*code\b")

# The "GL"/"G/L" half is sometimes lost entirely to OCR, leaving only a
# garbled "code" at the very start of its own line (e.g. "C0de:-" for
# "GL Code:-") - same gap vendor_code.py's own garbled-caption fallback
# fills for "Vendor Code". Line-start-anchored (never a substring match)
# since an ordinary "code" elsewhere on the page (HSN/SAC tables, "Place
# of Supply (Code)", ...) always has real text before it on the same
# line, unlike this caption's own standalone stamp - and only trusted
# when a numeric value immediately follows on the same line (see
# find_gl_codes), never on its own.
_GARBLED_LABEL_RE = re.compile(r"(?i)^\W{0,4}c[o0]de\b")

# A numbered-list entry: "1.", "1)", "1 -", ... followed by a run of
# digits - the Nth entry is the Nth line item's own code.
_NUMBERED_RE = re.compile(r"^\s*\d+\s*[.)\-]\s*(\d{3,})\s*$")

# A bare code value straight after the caption's own separator on the
# SAME line ("GL Code:- 40401014") - at least 3 digits, the shortest
# real example seen so far. Not anchored to the end of the line: OCR can
# merge an unrelated handwritten annotation from elsewhere on the page
# (e.g. the invoice number, written in the opposite corner) onto the same
# text row, trailing right after the code - `(?!\d)` still stops the
# match at the end of this one contiguous digit run rather than reading
# past it into unrelated text.
_INLINE_VALUE_RE = re.compile(r"[:;\-]\s*(\d{3,})(?!\d)")


def find_gl_codes(text):
    """Every hand-written GL Code value found in free OCR `text`, in the
    order printed - [] if no "GL Code" caption is found at all.

    A caption followed immediately by its own value on the SAME line
    returns that one code. A caption followed by a NUMBERED LIST on the
    lines below it returns each entry's code in order.

    Sample: find_gl_codes("GL Code:- 40401014") -> ["40401014"]
    Sample: find_gl_codes("GL Code:\\n1. 9992\\n2. 9898787") -> ["9992", "9898787"]
    Sample: find_gl_codes("no such caption here") -> []
    """
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        inline = _INLINE_VALUE_RE.search(stripped)
        if _LABEL_RE.search(stripped):
            if inline:
                return [inline.group(1)]
        elif _GARBLED_LABEL_RE.match(stripped) and inline:
            # Only trusted together with an inline value - a bare garbled
            # "code" word alone is too generic/risky to anchor on by itself.
            return [inline.group(1)]
        else:
            continue

        codes = []
        for later in lines[i + 1:]:
            m = _NUMBERED_RE.match(later.strip())
            if not m:
                if codes:
                    break
                continue
            codes.append(m.group(1))
        if codes:
            return codes
    return []
