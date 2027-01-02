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


# Navision's G/L No. field: digits only (never a letter or any other
# character), at least 6 and at most 40 (the field is NVARCHAR(40)). A
# reading that doesn't fit is not used at all - the invoice then goes to
# G/L CODE DOESN'T EXIST instead of being saved with a wrong code.
GL_CODE_RE = re.compile(r"\d{6,40}")


def is_valid(code):
    """Sample: is_valid('40401014') -> True; is_valid('9992') -> False;
    is_valid('4040-1014') -> False"""
    return bool(GL_CODE_RE.fullmatch(str(code or "")))


def _normalize_digits(raw):
    """`raw` with every confusable letter mapped to its canonical digit, or
    None if it contains any character that isn't a digit or one of those
    known confusables (not a plausible GL Code reading at all).
    Sample: _normalize_digits('A0401014') -> '40401014'
    Sample: _normalize_digits('9992') -> '9992'
    Sample: _normalize_digits('40X01014') -> None"""
    out = []
    for ch in raw or "":
        if ch.isdigit():
            out.append(ch)
            continue
        mapped = _DIGIT_CANON_MAP.get(ch.upper())
        if mapped is None:
            return None
        out.append(mapped)
    code = "".join(out)
    return code if is_valid(code) else None


# The caption itself - "/" or "." punctuation between "G" and "L"
# tolerated or absent, case-insensitive. The "L" itself is also accepted
# as a garbled "t" (a handwritten "L" is routinely misread as "t" by
# OCR - e.g. "G/t Code"), or dropped entirely rather than merely
# misread - a real example OCR'd the whole caption as "Gcode8-A0301012"
# (no "L"/"t" survived at all, not even a garbled one, and the "/L" is
# simply gone), which used to slip past both this regex (needed that
# character) AND _GARBLED_LABEL_RE below (needs a word boundary right
# before "code" - "G" immediately against "code" with nothing between
# them leaves no such boundary, since both are plain letters). Making
# the character optional closes that gap: `\bg` still anchors on an
# actual word starting with "g" (never a mid-word substring), so this
# only ever fires on a caption that is AT LEAST missing its "L"/"t" -
# the one real risk this accepts is a genuine, unrelated "G-code"/"Gcode"
# mention (e.g. CNC/3D-printing G-code) that happens to be followed by
# its own colon/dash + 3+ alnum value, which would be misread as this
# caption - judged acceptable since that term essentially never appears
# on a tax invoice, the domain this module operates in.
#
# The same real example's separator ("code:-" misread as "code8-") also
# glues a digit directly onto "code" itself, with no boundary afterward
# either (a digit is a word character too, same reason the "L" gap
# above needed handling) - plain `\b` alone no longer closes the match
# here. Rather than loosening `\b` itself (risking it matching inside an
# unrelated real word like "codebase"), a narrow second alternative is
# added: a single digit immediately followed by one of the separator
# punctuation marks `_INLINE_VALUE_RE` itself already recognizes
# (`:`, `;`, `-`) is accepted as an equally-valid way to end the caption,
# since that exact shape (one glued digit, then real separator
# punctuation) is what a misread colon/dash looks like here - a genuine
# word simply continuing past "code" (e.g. "coder", "codebase") never
# has a digit-then-punctuation pair sitting right there.
# OCR routinely reads a printed/handwritten "GL" as "GIL" or "G1L" (a stray
# "i"/"1" stroke between the G and the L). That is ALWAYS a misread of "GL" here,
# never a different caption, so an optional "i"/"1" is tolerated right after the G
# - "GIL Code 40402001" now reads the same as "GL Code 40402001". An "s" is still
# NOT allowed there, so a real "GST Code" caption can never match.
_LABEL_RE = re.compile(r"(?i)\bg[\s/.]*[i1]?[lt]?\s*code(?:\b|(?=\d[:;\-]))")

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
#
# The second form is a handwritten "G/L" run straight into "code" with its
# stroke read as a letter ("GrC0de-40301014" for "G/L Code:-40301014").
# "s" is excluded from that stroke so a "GST Code" caption never counts there.
# The first form's `.{0,4}` leading-noise allowance is broader, though: it also
# swallows a short real word before "code" ("GST Code", "HSN Code", "SAC Code",
# "IFS Code"), which would otherwise be read as a garbled GL caption. Those known
# non-GL "<x> Code" captions are excluded up front, alongside the address codes.
_GARBLED_LABEL_RE = re.compile(r"(?i)^(?!\W*(?:pin|zip|post(?:al)?|gst|hsn|sac|ifs)\s*c[o0]de\b)(?:.{0,4}\b|g[^\ss]{1,2})c[o0]de\b")
# ("Pin Code- 785612" is an address pin code, never a GL Code caption.)

# A numbered-list entry: "1.", "1)", "1 -", ... followed by a run of
# digits (or confusable letters - see _normalize_digits) - the Nth entry
# is the Nth line item's own code. Not anchored with `(?!\d)`/`\b` on the
# value itself since `\s*$` (end of line) already bounds it.
_NUMBERED_RE = re.compile(r"^\s*\d+\s*[.)\-]\s*([0-9A-Za-z]{3,})\s*$")

# The same entry in a list that must be proven before it is preferred over a
# code already found: a full-length code, its own number possibly lost
# (") 40101009").
_LIST_ENTRY_RE = re.compile(r"^\W*(\d?)\s*[.)]\s*([0-9A-Za-z]{6,40})(?:\s{2,}.*)?$")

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

# OCR sometimes collapses the whole "GL Code <value>" stamp into a SINGLE run with
# no spaces, no separator and "CODE" misread as "C0DE" (the "O" read as a zero) - a
# real case printed "GL CODE 40402001" at the top of the page and came back as the
# one token "GLC0DE40402001". None of the captions above catch it: _LABEL_RE's
# literal "code" never matches "c0de", and its value needs a ':'/';'/'-' separator
# that isn't there; _GARBLED_LABEL_RE needs "code" at line start with a separated
# value too. So the glued form is recognised directly: "GL"/"G/L" (the "/" a real
# slash, dot or space) + "code" (its "o" allowed as a "0") + a 6-40 char value that
# may sit straight against "code" or be separated by punctuation. An "s" is NOT
# allowed between "g" and "code" (so "GST Code..." never matches) and neither is a
# letter like "i" (so a garbled "GIL..." never matches) - same precision as the
# other captions; the value still goes through _normalize_digits, so a non-numeric
# reading is dropped rather than saved wrong.
_GLUED_VALUE_RE = re.compile(r"(?i)\bg[\s/.]*[i1]?l?\s*c[o0]de[\s:;\-]*([0-9A-Za-z]{6,40})(?!\w)")


def find_gl_code_list(text):
    """The numbered list of codes (two or more) written under a "GL Code"
    caption, or [] when there is none. The first code may sit on the caption's
    own line. Entries must be on consecutive lines and count 1, 2, 3...

    Sample: find_gl_code_list("GL Code:-40401013\\n2)40402003") -> ["40401013", "40402003"]
    Sample: find_gl_code_list("Gcode:\\n) 40101009\\n2)40301011") -> ["40101009", "40301011"]
    """
    lines = [ln.strip() for ln in (text or "").splitlines()]
    for i, line in enumerate(lines):
        if not (_LABEL_RE.search(line) or _GARBLED_LABEL_RE.match(line)):
            continue
        inline = re.search(r"[:;\-)]\s*([0-9A-Za-z]{6,40})(?!\w)", line)
        first = _normalize_digits(inline.group(1)) if inline else None
        codes = [first] if first else []
        for later in lines[i + 1:]:
            m = _LIST_ENTRY_RE.match(later)
            value = _normalize_digits(m.group(2)) if m else None
            if not value or (m.group(1) and int(m.group(1)) != len(codes) + 1):
                break
            codes.append(value)
        if len(codes) >= 2:
            return codes
    return []


def find_gl_codes(text):
    """Every hand-written GL Code value found in free OCR `text`, in the
    order printed - [] if no "GL Code" caption is found at all.

    A caption followed immediately by its own value on the SAME line
    returns that one code. A caption followed by a NUMBERED LIST on the
    lines below it returns each entry's code in order.

    Sample: find_gl_codes("GL Code:- 40401014") -> ["40401014"]
    Sample: find_gl_codes("GL Code:\\n1. 40401014\\n2. 9898787") -> ["40401014", "9898787"]
    Sample: find_gl_codes("no such caption here") -> []
    """
    listed = find_gl_code_list(text)
    if listed:
        return listed
    lines = (text or "").splitlines()
    # A single glued "GL CODE<value>" stamp (no separator, "CODE" read "C0DE") - a
    # whole-caption-plus-value run that the per-line caption rules below never catch.
    for line in lines:
        m = _GLUED_VALUE_RE.search(line.strip())
        if m:
            value = _normalize_digits(m.group(1))
            if value:
                return [value]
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
