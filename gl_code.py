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

# GL Code is purely numeric by business rule - never a letter or any other
# character - so a letter OCR'd where a digit belongs is always a misread,
# never a genuinely different value. Same physical confusable shapes
# vendor_code.py's own _CONFUSION_GROUPS already validated for handwriting
# (a handwritten "4" is routinely misread as "A" too - see the real
# "A0401014" for "40401014" case this was added for). Canonical digit is
# each group's own first character.
_DIGIT_CONFUSION_GROUPS = ["0OUD", "1ILJF", "2Z", "4A", "5S", "6G", "8B", "9P"]
_DIGIT_CANON_MAP = {ch: group[0] for group in _DIGIT_CONFUSION_GROUPS for ch in group}


def _normalize_digits(raw):
    """`raw` with every confusable letter mapped to its canonical digit, or
    None if it contains any character that isn't a digit or one of those
    known confusables (not a plausible GL Code reading at all).
    Sample: _normalize_digits('A0401014') -> '40401014'
    Sample: _normalize_digits('9992') -> '9992'
    Sample: _normalize_digits('40X01014') -> None"""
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
# find_gl_codes), never on its own. Up to 4 characters of leading noise
# are tolerated before "code" (OCR sometimes reads a stray mark - a
# checkbox glyph, a pen stroke - as its own short junk token first, e.g.
# "i/ C0de:-") - `.{0,4}` rather than `\W{0,4}` so that noise can itself
# include word characters, while the `\b` right before "code" still
# requires an actual word boundary there, so a real compound word like
# "zipcode" (no boundary between "zip" and "code") is still correctly
# never matched, same as before.
_GARBLED_LABEL_RE = re.compile(r"(?i)^.{0,4}\bc[o0]de\b")

# A numbered-list entry: "1.", "1)", "1 -", ... followed by a run of
# digits (or confusable letters - see _normalize_digits) - the Nth entry
# is the Nth line item's own code. Not anchored with `(?!\d)`/`\b` on the
# value itself since `\s*$` (end of line) already bounds it.
_NUMBERED_RE = re.compile(r"^\s*\d+\s*[.)\-]\s*([0-9A-Za-z]{3,})\s*$")

# A bare code value straight after the caption's own separator on the
# SAME line ("GL Code:- 40401014") - at least 3 digits/confusable-letters
# (see _normalize_digits), the shortest real example seen so far. Not
# anchored to the end of the line: OCR can merge an unrelated handwritten
# annotation from elsewhere on the page (e.g. the invoice number, written
# in the opposite corner) onto the same text row, trailing right after
# the code, separated by real whitespace (OCR preserves the horizontal
# gap between two unrelated handwritten annotations as literal spaces) -
# `(?!\w)` still stops the match at the end of this one contiguous run
# rather than reading past it into unrelated text.
_INLINE_VALUE_RE = re.compile(r"[:;\-]\s*([0-9A-Za-z]{3,})(?!\w)")

# Some vendors write the caption as "GL NO:" instead of "GL Code:" - the
# caption's own "Code" word still gets written/printed, but lands on its
# OWN next row instead of staying on this one (a real example: "GL
# NO:40401004" on one row, a lone "Code" on the row right after it) -
# _LABEL_RE alone never matches this row at all (no "code" on it), and
# the lone "Code" row that follows has no inline value of its own either
# (see _GARBLED_LABEL_RE), so neither existing path catches it. Recognized
# directly here instead, independent of wherever "Code" itself ends up -
# the "GL"/"G/L" + "NO" + a value already fully identifies the caption on
# its own.
_GL_NO_RE = re.compile(r"(?i)\bg[\s/.]*l\s*no\.?\s*[:;\-]\s*([0-9A-Za-z]{3,})(?!\w)")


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
        inline_value = _normalize_digits(inline.group(1)) if inline else None
        gl_no_match = _GL_NO_RE.search(stripped)
        if _LABEL_RE.search(stripped):
            if inline_value:
                return [inline_value]
        elif gl_no_match:
            value = _normalize_digits(gl_no_match.group(1))
            if value:
                return [value]
        elif _GARBLED_LABEL_RE.match(stripped) and inline_value:
            # Only trusted together with an inline value - a bare garbled
            # "code" word alone is too generic/risky to anchor on by itself.
            return [inline_value]
        else:
            continue

        codes = []
        for later in lines[i + 1:]:
            m = _NUMBERED_RE.match(later.strip())
            if not m:
                if codes:
                    break
                continue
            value = _normalize_digits(m.group(1))
            if not value:
                if codes:
                    break
                continue
            codes.append(value)
        if codes:
            return codes
    return []
