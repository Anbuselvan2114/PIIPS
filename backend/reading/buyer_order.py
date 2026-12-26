"""
Buyer's Order No. (PO) detection for PIIPS.

Some vendors don't print the buyer's PO in a fixed field — instead it is
written (often by hand) somewhere on the page in the SPRPUR form:

    SPRPUR/2026/04/27-83650
            |    |  |    |
        prefix  yyyy mm dd  serial

`find_buyer_order_no(text)` scans free OCR text for such a token and reports
whether the match is trustworthy ("confident"), garbled and in need of a
human check ("doubtful"), or absent ("none"). The anchor extractor only reads
labelled fields, so this fills the gap for handwritten / stray POs.

OCR frequently mangles handwriting (S->5, O->0, l->1, Z->2, B->8, letters in
the date groups). A "doubtful" match is returned upper-cased and lightly
repaired but is never trusted automatically — the caller parks the invoice so
a user can confirm it.
"""

import difflib
import re
from datetime import date


# Prefix, allowing the common OCR confusion of a leading 'S' read as '5'.
_PREFIX = r"[S5]PRPUR"

# Strict, trustworthy PO: SPRPUR/YYYY/MM/DD-NNNNN (spaces around separators
# tolerated; serial 4-6 digits to allow for the sample range). dd/serial
# captured by name so a glued trailing date (see _GLUED_DATE_TAIL_RE below)
# can be told apart from a genuinely longer serial.
_STRICT_RE = re.compile(
    _PREFIX + r"\s*/\s*\d{4}\s*/\s*\d{2}\s*/\s*(?P<dd>\d{2})\s*-\s*(?P<serial>\d{4,6})",
    re.IGNORECASE,
)

# The PO's own "Dated" value, printed immediately after the serial with NO
# separator at all (e.g. "...-8764928-Oct-26" is really PO "...-87649" plus
# that same Buyer's Order row's own "28-Oct-26" Dated value, glued straight
# on) - _STRICT_RE's greedy \d{4,6} has no way to know where the real
# serial ends, so it silently steals the glued date's leading day digit(s).
# Matched separately here (day digits optional - see the correction below,
# which only trusts a day-digit split when it reconstructs a day equal to
# the PO's own day-of-month, since a PO's "Dated" value is overwhelmingly
# the same day the PO itself was raised) so those stolen digits can be
# given back to the date instead of staying wrongly glued onto the serial.
_GLUED_DATE_TAIL_RE = re.compile(r"^(\d{0,2})-[A-Za-z]{3}-\d{2}\b")

# Loose PO: the same skeleton (prefix, three '/'-separated groups, a '-', a
# trailing group) but each group is any run of letters/digits — so a mangled
# date or serial still matches and can be flagged doubtful.
_LOOSE_RE = re.compile(
    _PREFIX + r"\s*/\s*[A-Za-z0-9]{1,6}\s*/\s*[A-Za-z0-9]{1,4}\s*/\s*"
    r"[A-Za-z0-9]{1,4}\s*-\s*[A-Za-z0-9]{1,8}",
    re.IGNORECASE,
)

# Prefix + a clean date + trailing hyphen, serial not required here - used
# to re-anchor when the serial doesn't immediately follow the hyphen (see
# _serial_after below).
_ANCHOR_RE = re.compile(
    _PREFIX + r"\s*/\s*\d{4}\s*/\s*\d{2}\s*/\s*\d{2}\s*-",
    re.IGNORECASE,
)


# A PO whose PREFIX is misspelt ("SPRPUE/", "SPRRUR/", "SPPUR/", "SPRPUR-"...)
# but whose remainder still has the exact PO shape year/month/day-serial.
# The prefix is one alphanumeric word that must resemble "SPRPUR" (see
# _PREFIX_MIN_RATIO) so an unrelated "INV/2026/04/27-1234" is never taken.
_FUZZY_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,8})\s*[/\\-]\s*(\d{4})\s*[/\\-]\s*(\d{2})"
    r"\s*[/\\-]\s*(\d{2})\s*[-–]\s*(\d{4,6})(?!\d)"
)
_PREFIX_MIN_RATIO = 0.6


def _serial_after(text, pos):
    """A 4-6 digit serial starting right at `pos` (only whitespace before
    it), or - when a facing column's own text sits there instead - the
    last 4-6 digit run on the very next physical line.

    A two-column page (seller block | "Reference No. & Date." box) gets
    flattened into one row of plain text per physical row, so the row
    that starts "SPRPUR/2026/08/03-" often ends there, and the row below
    it interleaves the OTHER column's own text ahead of the real serial:
    "GSTIN:29LLZPS1935B1ZA                    85734" - naive whitespace-
    only bridging stops at "GSTIN", this looks past it instead.
    """
    tail = text[pos:]
    same_line = tail.split("\n", 1)[0]
    m = re.match(r"\s*(\d{4,6})\b", same_line)
    if m:
        return m.group(1)
    parts = tail.split("\n", 2)
    if len(parts) >= 2:
        digits = re.findall(r"\d{4,6}", parts[1])
        if digits:
            return digits[-1]
    return None



# The PO typed onto the end of a PART PDF's file name by a user, after a "_",
# for an invoice whose printed PO is missing or unreadable. "/" can't be used
# in a Windows file name, so the PO's own "/" are typed as "-" (or "_"):
#     "Avantika - 194_SPRPUR-2026-09-10-86617.pdf"
# A trailing " (pages 1-2)" (split multi-invoice PDF) or "_1" (copy number)
# after it is allowed. The serial has 5 digits today and may grow to 6
# (99999 -> 100000).
_FILENAME_PO_RE = re.compile(
    r"_\s*([S5]PRPUR\S*?)\s*(?:_\d{1,2})?\s*(?:\([^()]*\))?\s*$", re.IGNORECASE)
_FILENAME_PO_PARTS_RE = re.compile(
    r"[S5]PRPUR[-_. ]+(\d{4})[-_. ]+(\d{2})[-_. ]+(\d{2})[-_. ]+(\d{5,6})", re.IGNORECASE)


def po_from_filename(filename):
    """(PO, problem) typed at the end of a PDF's file name. ("", "") when the
    name carries no PO; ("", reason) when it tries to but the PO is not a
    valid SPRPUR/YYYY/MM/DD-NNNNN, so the caller never falls back to a guess.
    Sample: po_from_filename("Avantika - 194_SPRPUR-2026-09-10-86617.pdf")
            -> ("SPRPUR/2026/09/10-86617", "")
    Sample: po_from_filename("Avantika - 194.pdf") -> ("", "")
    Sample: po_from_filename("Avantika - 194_SPRPUR-2026-13-10-86617.pdf")
            -> ("", "PO in the file name is not valid: SPRPUR-2026-13-10-86617")"""
    import os
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    m = _FILENAME_PO_RE.search(stem)
    if not m:
        return "", ""
    typed = m.group(1)
    parts = _FILENAME_PO_PARTS_RE.fullmatch(typed)
    if parts:
        year, month, day, serial = parts.groups()
        try:
            raised = date(int(year), int(month), int(day))
        except ValueError:
            raised = None
        if raised and raised <= date.today():
            return f"SPRPUR/{year}/{month}/{day}-{serial}", ""
    return "", f"PO in the file name is not valid: {typed}"

def _normalise(token):
    """Strip internal whitespace and upper-case a matched PO token.
    Sample: _normalise('sprpur/ 2026 /04/27- 83650') -> 'SPRPUR/2026/04/27-83650'
    """
    return re.sub(r"\s+", "", token).upper()


def _is_strict(token):
    """True when a whitespace-free token matches the trustworthy PO shape.
    Sample: _is_strict('SPRPUR/2026/04/27-83650') -> True
    """
    return bool(re.fullmatch(_PREFIX + r"/\d{4}/\d{2}/\d{2}-\d{4,6}", token,
                             re.IGNORECASE))


def looks_like_po(value):
    """True when `value` is already a clean SPRPUR PO (used to decide whether
    the anchor-extracted value needs to be re-scanned).
    Sample: looks_like_po('SPRPUR/2026/04/27-83650') -> True
    """
    return _is_strict(_normalise(value or ""))


def resembles_po(value):
    """True when `value` at least STARTS like a SPRPUR PO - a prefix word
    resembling "SPRPUR" followed by a separator ("SPRPUR/2026/08/1",
    "SPRPU/..."): a truncated/misread PO worth a human check, unlike an
    unrelated reference ("PO-2627-101042", "MAIL", "/") that isn't a PO of
    ours at all.
    Sample: resembles_po('SPRPUR/2026/08/1') -> True; resembles_po('PO-2627-101042') -> False"""
    m = re.match(r"\s*([A-Za-z0-9]{4,8})\s*[/\-]", value or "")
    if not m:
        return False
    return difflib.SequenceMatcher(None, m.group(1).upper(), "SPRPUR").ratio() >= _PREFIX_MIN_RATIO


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
           "jul", "aug", "sep", "oct", "nov", "dec")


def _is_later_date(po, day, rest):
    """True when `day` + `rest` ("14" + "-Aug-26 ...") is a date on or up to
    60 days after the PO's own date - the invoice's "Dated" cell glued onto
    the PO, not two more digits of its serial."""
    m = re.match(r"-([A-Za-z]{3})-(\d{2})\b", rest)
    pm = re.search(r"/(\d{4})/(\d{2})/(\d{2})-", po)
    if not m or not pm or m.group(1).lower() not in _MONTHS:
        return False
    try:
        printed = date(2000 + int(m.group(2)), _MONTHS.index(m.group(1).lower()) + 1, int(day))
        raised = date(*map(int, pm.groups()))
    except ValueError:
        return False
    return 0 <= (printed - raised).days <= 60


def find_buyer_order_no(text):
    """
    Scan free OCR `text` for a SPRPUR buyer's order number.

    Sample inputs:
        "... Buyer Order SPRPUR/2026/04/27-83650 ..."  -> ("SPRPUR/2026/04/27-83650", "confident")
        "hand note SPRPUR/205/ann/20-8z45"             -> ("SPRPUR/205/ANN/20-8Z45", "doubtful")
        "no po written here"                           -> ("", "none")

    Returns (value, confidence) with confidence in {"confident","doubtful","none"}.
    A confident match is a clean SPRPUR/YYYY/MM/DD-NNNNN. A doubtful match has
    the right skeleton but a mangled group; it is returned (upper-cased) for a
    user to verify. When nothing matches, ("", "none").
    """
    if not text:
        return "", "none"

    # Some vendors type the PO with backslashes ("SPRPUR\\2026\\09\\02-86413").
    text = text.replace("\\", "/")

    # Trustworthy match first.
    m = _STRICT_RE.search(text)
    if m:
        token = _normalise(m.group(0))
        serial = m.group("serial")
        dm = _GLUED_DATE_TAIL_RE.match(text[m.end():])
        if dm:
            # How many digits still need to come from the END of `serial`
            # (on top of whatever's already visible in the glued tail) to
            # reconstruct a 2-digit day. required==0 means the tail alone
            # already IS a full day - nothing was actually stolen.
            leftover = dm.group(1)
            required = 2 - len(leftover)
            if 0 < required <= len(serial) - 4:
                candidate_day = serial[-required:] + leftover
                if candidate_day == m.group("dd") or _is_later_date(
                        token, candidate_day, text[m.end() + len(leftover):]):
                    token = token[:-required]
        return token, "confident"

    # The strict/loose forms above both assume the serial sits right after
    # the hyphen with only whitespace between - a two-column page can
    # interleave the facing column's own text there instead once OCR
    # flattens rows into plain text. The prefix+date+hyphen is unambiguous
    # on its own, so anchor on just that and look separately for the
    # serial (same line, or the last digit run on the next physical line).
    am = _ANCHOR_RE.search(text)
    if am:
        serial = _serial_after(text, am.end())
        if serial:
            return _normalise(am.group(0) + serial), "confident"

    # Skeleton match with garbled groups -> doubtful (needs human confirmation).
    m = _LOOSE_RE.search(text)
    if m:
        return _normalise(m.group(0)), "doubtful"

    # Prefix misspelt (or a separator other than "/") around an otherwise
    # perfect year/month/day-serial tail -> also doubtful; the value is kept
    # exactly as read so the user sees what was printed and corrects it.
    for fm in _FUZZY_RE.finditer(text):
        prefix = fm.group(1).upper()
        if difflib.SequenceMatcher(None, prefix, "SPRPUR").ratio() >= _PREFIX_MIN_RATIO:
            return _normalise(fm.group(0)), "doubtful"

    return "", "none"
