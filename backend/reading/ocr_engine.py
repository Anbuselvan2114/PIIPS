
import os
import re
import sys
import threading
import time
import traceback
from collections import Counter

# The born-digital fast path yields real Unicode text (e.g. 'ī', curly quotes)
# that a Windows cp1252 console can't print — a bare print() would raise
# UnicodeEncodeError mid-extraction. Make the debug prints lossless-safe so
# they never abort processing. (Data written to JSON/DB is unaffected.)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - older/redirected streams
        pass

import cv2
import numpy as np
from pdf2image import convert_from_path

try:
    import fitz  # PyMuPDF — read born-digital PDF text layers (fast path)
except Exception:  # noqa: BLE001 - fall back to OCR-only if unavailable
    fitz = None

from backend.reading import anchor_extract
from backend.db import config_store

# Rasterisation DPI used for OCR; the text-layer fast path scales PDF point
# coordinates (72 dpi) to the same pixel space so all downstream thresholds
# (row grouping, column bands, the 42% divider) behave identically.
_OCR_DPI = 300

# Scans are read once (READ_TWICE = False): a second, enlarged reading of
# every line proved more values but made each scan 35-45% slower. Read once,
# a line is trusted when the OCR is at least this sure of it; below that, a
# value on it goes to Unsupported "Poor PDF" (see proof.py).
READ_TWICE = False
ONE_READING_CONFIDENCE = 0.90
# A printed line read with confidence from here up to ONE_READING_CONFIDENCE
# gets one enlarged second reading (proven only if both agree). Below this
# floor a line is too poor to agree - it is not re-read, to save time.
SECOND_LOOK_FLOOR = 0.50
_PDF_POINT_SCALE = _OCR_DPI / 72.0
# Only trust a page's embedded text when it is clearly born-digital, so a
# thin/garbage scanner text layer still goes through OCR.
_MIN_TEXT_WORDS = 12
_MIN_TEXT_CHARS = 60
# A custom/subset font with no real ToUnicode CMap decodes every glyph to
# the wrong Unicode codepoint - the page LOOKS born-digital (plenty of
# "words", well past the thresholds above) but the text is pure gibberish
# (e.g. "ueE  EgdE eE EaYuDgYEa"-shaped runs of Latin-Extended/IPA
# characters, never a real English word). A normal English-language
# business invoice is overwhelmingly plain ASCII letters; falling well
# short of that on a page that otherwise passed the word/char-count check
# is the signal to distrust the text layer and OCR the page instead.
_MIN_ASCII_LETTER_RATIO = 0.5

# A sneakier variant of the same broken/custom-font problem
# (_MIN_ASCII_LETTER_RATIO's own case): some PDF generators embed the
# invoice's own VARIABLE fields (Invoice No., Dated, Buyer's Order No.) in
# a separate font/subset from the static template text (labels, seller
# address, GSTIN) - when THAT subset's CMap is the one that's broken, the
# page reads as perfectly good English everywhere else (so the ratio check
# above never fires), but the one piece of data this pipeline actually
# needs - the invoice's own number and dates - comes out as pure symbol
# noise ("! \"" instead of a real invoice number). A label this pipeline
# relies on being followed by real digits (every one of these always is,
# on a genuine invoice) whose very next line has NONE, while the page
# elsewhere clearly still has working digits (so this isn't just a blank
# field, or the whole page being unreadable another way), is the signal.
_CORRUPTED_FIELD_LABELS = ("invoice no", "dated", "buyer's order no", "buyers order no")


def _has_corrupted_numeric_fields(page):
    """True when the FIRST occurrence of a label in _CORRUPTED_FIELD_LABELS
    is followed by non-empty text with no digit in it at all, while the
    page as a whole does have real, readable digits elsewhere. "Followed
    by" skips over any intervening CAPTION line (anchor_extract._is_label -
    the exact same check the real field-anchoring logic already relies on)
    rather than naively trusting the very next line - a grid layout
    routinely prints another label before the real value ("Invoice No." /
    "e-Way Bill No." / "253/26-27"), and mistaking that second label for a
    corrupted value would wrongly send an already-working file through OCR
    instead.

    Only the FIRST occurrence of each label is ever checked - a label like
    "Dated" is often printed a second/third time for an unrelated sub-field
    (the Buyer's Order's own date, Delivery Note Date, ...) that's
    routinely left genuinely blank on a real invoice, with nothing
    recognizable as a label following it either; checking those secondary
    occurrences too would mistake an ordinary blank field for corruption.
    The PRIMARY, first occurrence is what this pipeline's own extraction
    actually depends on, and corruption (a broken font) would show up there
    regardless, since it isn't selective about which specific field it
    breaks."""
    text = page.get_text() or ""
    if not re.search(r"\d", text):
        return False  # no working digits anywhere - a different problem, not this one
    lines = [ln.strip() for ln in text.splitlines()]
    seen = set()
    for i, line in enumerate(lines):
        low = line.lower().rstrip(" .:")
        if low not in _CORRUPTED_FIELD_LABELS or low in seen:
            continue
        seen.add(low)
        for nxt in lines[i + 1:]:
            if not nxt or anchor_extract._is_label(nxt):
                continue
            if re.fullmatch(r"[\s:.,\-|/]+", nxt):
                continue              # a lone separator, not a value
            if not re.search(r"\d", nxt) and _looks_like_symbol_noise(nxt):
                return True
            break
    return False


def _looks_like_symbol_noise(value):
    """True for text no reader could make sense of - control/private-use
    characters, or symbols with no word in them ('! "', '!(\\x1f\\x05'). Real
    words ("TIRUPATI COURIER" in the next cell, "External doc. No.") only
    mean the field's own value is printed elsewhere or left blank."""
    if any((ord(c) < 32 and c not in "\t\r\n") or 0xE000 <= ord(c) < 0xF900
           or c == "\ufffd" for c in value):
        return True
    return not re.search(r"[A-Za-z]{2,}", value)


# ---- Photographed-page detection ------------------------------------------
# A flatbed/app scan is a clean, evenly-lit rectangle of paper: the border is
# bright and uniform, and illumination barely varies across the page. A
# handheld phone photo of a document usually shows some of the surrounding
# scene (desk, hand, shadow) at the edges and has a visible lighting gradient
# (one side/corner darker than the rest). Paper aspect ratios also cluster
# tightly around A4/Letter/Legal; a raw camera photo generally doesn't.
_PAPER_RATIOS = (210 / 297, 8.5 / 11, 8.5 / 14)   # A4, Letter, Legal (portrait)
_PAPER_RATIO_TOL = 0.06


def _looks_like_photo_page(image):
    """True when a rasterised page looks like a handheld photo rather than a
    clean scan/digital render: non-paper aspect ratio, a dark/non-uniform
    border (scene visible around the document), and/or an uneven lighting
    gradient across the page. Any 2 of the 3 signals trigger the flag, to
    keep genuine scans (which can trip a single signal, e.g. a slight skew)
    from being rejected."""
    if image is None or image.size == 0:
        return False

    h, w = image.shape[:2]
    if h == 0 or w == 0:
        return False

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    signals = 0

    # 1) Aspect ratio far from any standard paper size.
    ratio = min(h, w) / max(h, w)
    if not any(abs(ratio - r) <= _PAPER_RATIO_TOL for r in _PAPER_RATIOS):
        signals += 1

    # 2) Border region (outer 4%) is dark and/or highly varied — real page
    #    background is bright, near-uniform paper; a photo often shows desk/
    #    hand/shadow right up to the image edge.
    m = max(4, int(round(min(h, w) * 0.04)))
    border_pixels = np.concatenate([
        gray[:m, :].ravel(), gray[-m:, :].ravel(),
        gray[:, :m].ravel(), gray[:, -m:].ravel(),
    ])
    if border_pixels.mean() < 170 or border_pixels.std() > 45:
        signals += 1

    # 3) Uneven lighting: split into a 3x3 grid of cell means (on a heavily
    #    down-scaled copy, so text/graphics average out and only the broad
    #    illumination gradient remains) and check the spread between cells.
    small = cv2.resize(gray, (30, 30), interpolation=cv2.INTER_AREA)
    cell_means = [
        small[r * 10:(r + 1) * 10, c * 10:(c + 1) * 10].mean()
        for r in range(3) for c in range(3)
    ]
    if (max(cell_means) - min(cell_means)) > 60:
        signals += 1

    return signals >= 2


# A properly-focused scan of a text document has sharp glyph edges, which
# show up as a high-variance response to a Laplacian (edge-detection)
# filter; a shaky/blurry/out-of-focus capture smears those edges, dropping
# the variance sharply. Calibrated empirically against every already-
# working scanned page in the trained-format corpus (lowest observed:
# ~56, a short, sparse invoice with little text to produce edges from even
# in perfect focus) - set well below that with a safety margin, so this
# only catches a scan meaningfully worse than anything already processed
# successfully, not a merely sparse or simple one.
_BLUR_VARIANCE_MIN = 25.0


def _looks_like_blurry_page(image):
    """True when a rasterised page is too blurry/shaky to trust for
    extraction - see _BLUR_VARIANCE_MIN's calibration note above."""
    if image is None or image.size == 0:
        return False
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.Laplacian(gray, cv2.CV_64F).var() < _BLUR_VARIANCE_MIN


# Share of a scan's text boxes read below 0.80 confidence. Clean scans of
# the sample set stay at 0-5% (51 scans measured 2026-12-15); the poor ones,
# where a letter of the invoice number or whole address lines were misread,
# were at 8-31%.
_UNCLEAR_LOW_CONFIDENCE_SHARE = 0.06


# Words that make a digit-free row part of an item table's own heading.
_CAPTION_WORDS = {
    "description", "particulars", "goods", "services", "service", "item", "items",
    "product", "hsn", "sac", "qty", "quantity", "rate", "price", "unit", "uom",
    "amount", "amt", "value", "taxable", "tax", "gst", "cgst", "sgst", "igst",
    "total", "disc", "discount", "per", "sl", "sr", "no", "code",
}


def _join_wrapped_hsn(items, rows):
    """An HSN/SAC code has 4, 6 or 8 digits. One of 5 or 7 digits whose
    missing digit sits alone right below it was wrapped inside a narrow
    column ("9617001" / "2" -> "96170012")."""
    for item in items:
        hsn = str(item.get("HSN") or "")
        if not re.fullmatch(r"\d{5}|\d{7}", hsn):
            continue
        for row, below in zip(rows, rows[1:]):
            top = next((w for w in row if w["text"].strip() == hsn), None)
            if top is None:
                continue
            tail = [w for w in below if re.fullmatch(r"\d", w["text"].strip())
                    and abs(w["x"] - top["x"]) <= 60]
            if len(tail) == 1:
                item["HSN"] = hsn + tail[0]["text"].strip()
            break


def _repair_short_hsn(items, tax_summary):
    """A 5 or 7 digit HSN/SAC lost one digit to the scan ("98525"). Restored
    only when exactly one complete code printed elsewhere on the same invoice
    is that code plus one digit."""
    known = {str(x.get("HSN") or "").strip() for x in list(items) + list(tax_summary or [])}
    known = {h for h in known if re.fullmatch(r"\d{6}|\d{8}", h)}
    for item in items:
        hsn = str(item.get("HSN") or "")
        if re.fullmatch(r"\d{5}|\d{7}", hsn):
            full = [k for k in known if len(k) == len(hsn) + 1
                    and any(k[:i] + k[i + 1:] == hsn for i in range(len(k)))]
            if len(full) == 1:
                item["HSN"] = full[0]


# "SAC Code : 9985", "HSN/SAC Code: 998739": one code for the whole invoice.
_INVOICE_HSN_RE = re.compile(
    r"\b(?:HSN\s*/\s*SAC|SAC\s*/\s*HSN|HSN|SAC)\s*(?:Code|No)\b\.?\s*[:\-]+\s*"
    r"(\d{8}|\d{6}|\d{4})(?!\d)", re.IGNORECASE)


def _apply_invoice_hsn(items, text):
    """Give every line the HSN/SAC code the invoice prints once for itself,
    when no line has a code of its own and only one such code is printed."""
    codes = set(_INVOICE_HSN_RE.findall(text or ""))
    if len(codes) == 1 and not any(str(i.get("HSN") or "").strip() for i in items):
        code = codes.pop()
        for item in items:
            if not item.get("charge"):
                item["HSN"] = code


# A handwritten G/L code beside the Amount column read as part of the amount:
# "62,013.5440401013", "31,006.772)40402003".
_AMOUNT_PLUS_CODE_RE = re.compile(r"^(\d[\d,]*\.\d{2})\s*(?:\d\s*[).]\s*)?\d{7,10}$")


def _split_handwriting_off_amounts(boxes):
    for b in boxes or []:
        m = _AMOUNT_PLUS_CODE_RE.match((b.get("text") or "").strip())
        if m:
            b["text"] = m.group(1)
            b["code_beside"] = True


_HALF_AND_FULL_GST_RATES = (2.5, 5, 6, 9, 12, 14, 18, 20, 28, 40)


def _correct_summary_rates(entry):
    """A printed rate that contradicts its own row's amounts was misread
    ("9%" read as "%6"): put back the GST rate the amounts prove. Left alone
    when they do not land on a GST rate.
    Sample: 266.95 on 2,966.1 with "%6" -> "9%"."""
    def number(text):
        found = re.search(r"\d[\d,]*(?:\.\d+)?", str(text or ""))
        return float(found.group(0).replace(",", "")) if found else 0.0

    taxable = number(entry["Taxable"])
    for tax in ("CGST", "SGST", "IGST"):
        rate, amount = number(entry[f"{tax}_Rate_%"]), number(entry[f"{tax}_Amount"])
        if not (taxable and rate and amount):
            continue
        real = amount * 100 / taxable
        if abs(real - rate) > 0.5:
            proved = next((r for r in _HALF_AND_FULL_GST_RATES if abs(r - real) < 0.02), None)
            if proved:
                entry[f"{tax}_Rate_%"] = f"{proved:g}%"


# First caption of a customer block: the seller's own block ends above it.
_PARTY_CAPTION_RE = re.compile(
    r"(?i)(?:buyer|consignee|bill(?:ed)?\s*to|ship(?:ped)?\s*to|billing|shipping|delivery\s*address|"
    r"customer|sold\s*to|party|guest|invoice\s*sent|m/s|to\b)")

# First digit(s) of the PIN codes in each state (India Post zones), by GST
# state code.
_PIN_ZONE = {
    "01": "1", "02": "1", "03": "1", "04": "1", "06": "1", "07": "1", "38": "1",
    "05": "2", "09": "2", "08": "3", "24": "3", "26": "34",
    "22": "4", "23": "4", "27": "4", "30": "4", "28": "5", "29": "5", "36": "5", "37": "5",
    "32": "6", "33": "6", "34": "6", "31": "6", "19": "7", "21": "7",
    "10": "8", "20": "8",
}


def reading_key(text):
    """What two readings of the same print must share: letters and digits,
    and the point inside a number - never spacing, case or punctuation."""
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", "", str(text or ""))
    return re.sub(r"[^A-Z0-9.]", "", text.upper())


def _fix_look_alikes(text):
    """Characters no print can have meant where they stand."""
    # "MALLIGA!": an I at the end of a word in capitals.
    text = re.sub(r"(?<=[A-Z]{3})!(?![\w!])", "I", text)
    # "Hp Ij 706": no word starts that way, the print is "lj".
    text = re.sub(r"\bIj(?=\b|\d)", "lj", text)
    # "LAPT0P": a zero inside a word of letters.
    return re.sub(r"\b[A-Z]{2,}0[A-Z]+\b",
                  lambda m: m.group().replace("0", "O") if len(m.group()) >= 6 else m.group(), text)


def _ink_colour(image, box):
    """How coloured the ink of one box is: near 0 for black print, high for a
    pen (0-255)."""
    crop = image[max(0, int(box["top"])):int(box["bottom"]), max(0, int(box["left"])):int(box["right"])]
    if not crop.size:
        return 0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_OTSU)
    ink = crop[gray < level].astype(int)
    return int(np.median(ink.max(1) - ink.min(1))) if len(ink) >= 20 else 0


def _ends_in_table_line(image, box):
    """True when the last stroke of a box is a piece of the table border, not
    the "1" it was read as: a thin plain bar (a printed 1 has its flag)
    standing further off than the characters stand from each other."""
    h = int(box["bottom"] - box["top"])
    crop = image[max(0, int(box["top"])):int(box["bottom"]),
                 max(0, int(box["right"] - 4 * h)):int(box["right"] + 0.15 * h)]
    if not crop.size or h < 12:
        return False
    gray = cv2.cvtColor(cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGR2GRAY)
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_OTSU)
    inked = (gray < level).sum(axis=0) >= 3
    edges = np.flatnonzero(np.diff(np.concatenate(([0], inked.astype(int), [0]))))
    strokes = list(zip(edges[::2], edges[1::2]))
    if len(strokes) < 4:
        return False
    gaps = [b[0] - a[1] for a, b in zip(strokes, strokes[1:])]
    width = strokes[-1][1] - strokes[-1][0]
    return width <= 0.18 * 3 * h * 0.8 and gaps[-1] >= 1.8 * max(1, sorted(gaps[:-1])[len(gaps[:-1]) // 2])


# The only handwriting that is data: a captioned G/L or NAV vendor code.
_HANDWRITTEN_DATA_RE = re.compile(r"(?i)\bnav\b|\bven[a-z0-9]|c[o0]d[eo0]|g\s*[/|\\]\s*l|\bgl\b")
# ...or an entry of the G/L code list written below its caption ("2)40301011").
_HANDWRITTEN_CODE_RE = re.compile(r"^\W*(?:\d\s*[).]\s*)?(?=(?:\D*\d){5})[0-9A-Z]{7,10}\W*$")
# Our own filing number written on the bill ("PTEXPINV-26Q7-00183").
_FILING_NO_RE = re.compile(r"(?i)^(?=.*\d)\W*[A-Z]{1,4}\s*EXP\s*[A-Z]{1,5}\s*[-\s]")


def _without_handwriting(rows):
    """Rows without the remarks someone wrote on the bill by hand. They are
    not part of the invoice and cannot be read reliably, so no field may be
    built from them."""
    kept = []
    for row in rows:
        captioned = _HANDWRITTEN_DATA_RE.search(" ".join(w["text"] for w in row))
        row = [w for w in row if not w.get("handwritten") or (
            (captioned or _HANDWRITTEN_CODE_RE.match(w["text"])) and not _FILING_NO_RE.match(w["text"]))]
        if row:
            kept.append(row)
    return kept


def _fix_bar_read_as_one(image, boxes):
    """A capital "I" inside a code is read as "1" ("HF2733I012966787"). Where
    the same code also prints real ones, the print itself tells them apart:
    the "I" is a plain upright bar, the ones are not. Changed only when every
    character of the code stands clear of the next, so each shape belongs to
    a known character. `boxes` is updated in place."""
    for b in boxes:
        text = b["text"].strip()
        if (text.count("1") < 2 or not re.fullmatch(r"[A-Z]{1,4}[A-Z0-9]{7,}", text)
                or sum(c.isdigit() for c in text) < 6):
            continue
        crop = image[max(0, int(b["top"])):int(b["bottom"]), max(0, int(b["left"])):int(b["right"])]
        if not crop.size:
            continue
        gray = cv2.cvtColor(cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC),
                            cv2.COLOR_BGR2GRAY)
        _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        shapes = sorted((tuple(s) for s in stats[1:]), key=lambda s: s[0])
        tallest = max((s[3] for s in shapes), default=0)
        shapes = [s for s in shapes if s[3] >= 0.6 * tallest]
        if len(shapes) != len(text):
            continue
        ones = [i for i, c in enumerate(text) if c == "1"]
        bars = [i for i in ones
                if shapes[i][2] <= 0.28 * shapes[i][3]
                and shapes[i][4] >= 0.7 * shapes[i][2] * shapes[i][3]]
        others = [shapes[i][2] for i in ones if i not in bars]
        if bars and others and max(shapes[i][2] for i in bars) <= 0.6 * min(others):
            fixed = "".join("I" if i in bars else c for i, c in enumerate(text))
            if b.get("proven"):
                b["second"] = fixed
            b["text"] = fixed


def _fix_letter_o_read_as_zero(image, boxes):
    """A capital "O" inside a code is read as "0" ("20261130OTH045"). The same
    code's real zeros tell it apart: they share one narrow shape and the
    letter is clearly rounder. Changed only beside a letter, with two or more
    zeros to compare, and when every character stands clear of the next.
    `boxes` is updated in place."""
    for b in boxes:
        found = re.search(r"[A-Z0-9]{8,}$", b["text"].strip())
        code = found.group() if found else ""
        if code.count("0") < 3 or not re.search(r"[A-Z]", code):
            continue
        crop = image[max(0, int(b["top"])):int(b["bottom"]), max(0, int(b["left"])):int(b["right"])]
        if not crop.size:
            continue
        gray = cv2.cvtColor(cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC),
                            cv2.COLOR_BGR2GRAY)
        _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        tallest = max((s[3] for s in stats[1:]), default=0)
        shapes = sorted((tuple(s) for s in stats[1:] if s[3] >= 0.6 * tallest), key=lambda s: s[0])
        if len(shapes) != sum(c.isalnum() for c in b["text"]):
            continue
        roundness = {i: s[2] / s[3] for i, (c, s) in enumerate(zip(code, shapes[-len(code):])) if c == "0"}
        widest = max(roundness, key=roundness.get)
        others = [r for i, r in roundness.items() if i != widest]
        beside = code[max(0, widest - 1):widest] + code[widest + 1:widest + 2]
        if (max(others) - min(others) <= 0.1 and 1.2 * max(others) <= roundness[widest] <= 1.2
                and re.search(r"[A-Z]", beside)):
            fixed = code[:widest] + "O" + code[widest + 1:]
            b["text"] = b["text"].strip()[:-len(code)] + fixed
            if b.get("proven"):
                b["second"] = b["text"]


def _scan_not_clear(result):
    """True when a scan is too poor to trust: an unusual share of its text
    was read with low confidence. What WAS read is no proof of quality - a
    poor scan gives a complete but wrong invoice number ("R/2627/07461" for
    "RJ/2627/07461"). A clear scan of an untrained layout has normal
    confidence and still goes to NEW TEMPLATE."""
    scores = [b["confidence"] for page in result["Pages"] for b in _text_boxes(page)]
    if not scores:
        return False
    return sum(sc < 0.80 for sc in scores) / len(scores) >= _UNCLEAR_LOW_CONFIDENCE_SHARE


# A signature scribble or logo mark is read as a stray 1-3 character piece
# ("O", "V", "NOW") far taller than the page's printed text. It is not
# invoice text, so it does not count for or against the scan's clarity - on
# a one-line bill those few pieces alone were over the 6% limit (RKS
# INFOTECH, 2026-12-23) while every invoice field was read cleanly.
_MARK_MAX_CHARS = 3
_MARK_MIN_HEIGHT_RATIO = 1.5


def _text_boxes(page):
    """The page's boxes that are printed text: every box with a confidence,
    except signature/logo marks (see _MARK_MAX_CHARS)."""
    boxes = [b for b in page.get("Boxes") or [] if b.get("confidence") is not None]
    heights = sorted(b.get("height") or 0 for b in boxes if b.get("height"))
    if not heights:
        return boxes
    normal = heights[len(heights) // 2]

    def is_mark(b):
        chars = re.sub(r"[^0-9A-Za-z]", "", str(b.get("text") or ""))
        return (len(chars) <= _MARK_MAX_CHARS
                and (b.get("height") or 0) >= normal * _MARK_MIN_HEIGHT_RATIO)

    return [b for b in boxes if not is_mark(b)]


# Calibrated against a real survey of ~2,900 OCR'd text boxes across the
# trained-format sample corpus: ~2.6% read below 0.80 confidence, ~1.1%
# below 0.70. A genuinely garbled line found during testing ("Service
# Desk- ion15TechncianLicns nntMangment", correct text badly corrupted)
# sat at 0.71 - this threshold sits just above that, so it catches real
# garbling without re-triggering on the vast majority of merely-imperfect
# but still-correct text. NOT a fix for a CONFIDENTLY wrong single-
# character misread ("8" read instead of "B" at 0.957 confidence,
# "SapphireIMS" read as "SapphirelMS" at 0.95) - those look fine to the
# model and need the separate _INVOICE_NO_CANON-style tolerance instead;
# this only ever helps the rarer case where the model itself flags a
# region as unclear.
_LOW_CONFIDENCE_RETRY_THRESHOLD = 0.75

# A hard cap, not just a soft expectation - even a worst-case page with
# many low-confidence boxes (e.g. a genuinely illegible scan already
# otherwise headed for UNSUPPORTED/DATA MISMATCH) only ever pays for this
# many extra small crop re-reads, never a second full-page OCR pass. The
# common case (every box already confident) costs nothing at all, same
# reasoning the "don't slow down processing" requirement asked for.
_LOW_CONFIDENCE_RETRY_MAX_BOXES = 5

# The crop is re-read only accepted when it is BOTH more confident than
# the original AND clears this absolute floor on its own - "better but
# still bad" (e.g. 0.71 -> 0.74) is not trusted just for being an
# improvement, only a genuinely clean re-read is.
_LOW_CONFIDENCE_RETRY_ACCEPT_MIN = 0.85


# "|" is a vertical-stroke glyph OCR genuinely confuses for "I" (read as
# "I" on one page's scan of the SAME invoice, correctly as "|" on
# another) - canonicalized away before comparing two pages' own "Invoice
# No." readings, so this specific noise never fragments one multi-page
# invoice into several phantom ones. NOT a general fuzzy/similarity match
# (deliberately) - two genuinely different, similarly-formatted invoice
# numbers (e.g. sequential "...541" vs "...542") must still compare as
# different, so only this exact narrow confusion is normalized, nothing
# broader (extend the translate table if/when another such pair turns up).
# "8" vs "B" is the same kind of confusion (Sureworks' own "SW26-27B04780"
# read as "SW26-27804780" on one page of the same 3-page invoice, correctly
# on the other two) - added here for the same reason.
# "1" and "l" (lowercase L, already folded to "L" by the .upper() below)
# are the same family of vertical-stroke confusion as "|"/"I" - added
# proactively, not from a confirmed real failure like the other two, so
# carries more regression risk (both are common characters) - verified
# against the full multi-page sample corpus before being trusted.
# "2"/"Z" and "6"/"G" are further well-known OCR confusion pairs, added
# the same proactive way but kept to characters uncommon enough in real
# invoice numbers to keep the collision risk low. "9"/"g" is NOT included
# despite being an equally well-known pair - the comparison below is
# case-insensitive (.upper() folds "g" to "G" first), so mapping "9" to
# "G" would also wrongly equate "6" and "9" with each other, a confusion
# that doesn't exist in the real world. "0"/"O" and "5"/"S" are also
# deliberately NOT included - both characters are far too common in real
# invoice numbers (every date, every sequence number) for a blanket merge
# to be safe without a confirmed real failure forcing the issue, the same
# bar "|"/"I" and "8"/"B" were each held to.
_INVOICE_NO_CANON = str.maketrans({
    "|": "I", "8": "B", "1": "I", "L": "I",
    "2": "Z", "6": "G", "0": "O",
})


def _plausible_invoice_no(text):
    """True when `text` has enough real alphanumeric content to trust as a
    page's own genuine "Invoice No." reading for invoice-grouping purposes -
    a badly garbled scan can collapse an entire invoice number down to a
    single stray punctuation mark (e.g. ";" captured out of "BILLNO; P012"),
    which would otherwise look like a real, differing value on the very
    next page and wrongly split one genuine multi-page invoice into
    phantom ones (see its use in read_pdf's page-grouping loop).
    Sample: _plausible_invoice_no(';') -> False
    Sample: _plausible_invoice_no('P012') -> True"""
    return len(re.sub(r"[^A-Za-z0-9]", "", text)) >= 2


def _invoice_no_differs(a, b):
    """True when two pages' own "Invoice No." readings are different
    invoices, not just a stray "|"/"I"/"1"/"l" or "8"/"B" OCR misread on
    the same one - see _INVOICE_NO_CANON's own note.
    Sample: _invoice_no_differs('26|1TN1L2501832', '26I1TN1L2501832') -> False
    Sample: _invoice_no_differs('SW26-27804780', 'SW26-27B04780') -> False
    Sample: _invoice_no_differs('D/2026-27/541', 'D/2026-27/542') -> True"""
    return a.upper().translate(_INVOICE_NO_CANON) != b.upper().translate(_INVOICE_NO_CANON)


def _resolve_consensus_value(votes):
    """Pick a single-value field's own displayed text (Invoice No., Vendor
    Code, Seller/Buyer/Consignee Name, ...) from every page's own reading
    of it, not just whichever page happened to open the group first - a
    multi-page invoice reprints these identically on every page, but a
    poor scan can OCR any one page's copy slightly differently (a single
    misread character, not necessarily one of the specific pairs
    _INVOICE_NO_CANON already tolerates for the page-GROUPING decision -
    this is a separate, more general correction of the stored VALUE
    itself). Letting whichever page merely came first win would keep a
    misread even when every other page agrees on the correct spelling.

    Votes the correct spelling CHARACTER BY CHARACTER rather than treating
    each page's whole reading as one atomic choice - two pages can each
    have their OWN single-character slip in a DIFFERENT position, in which
    case no single page's full text is "most common" on its own, but the
    correct spelling can still be reconstructed position by position.
    Only votes sharing the most common LENGTH take part (a reading with a
    genuinely different length reflects more than a one-character slip,
    not something a position-by-position vote could meaningfully align) -
    falls back to the single most common whole reading when that leaves
    nothing to vote with.
    With only 2 conflicting same-length readings (no 3rd page to break the
    tie), falls back to the first one - no worse than every field already
    defaulted to before this existed.
    Sample: _resolve_consensus_value(['SW26-27804780', 'SW26-27B04780', 'SW26-27B04780']) -> 'SW26-27B04780'"""
    votes = [v for v in votes if v]
    if not votes:
        return ""
    if len(set(votes)) == 1:
        return votes[0]
    length_counts = Counter(len(v) for v in votes)
    winning_length = length_counts.most_common(1)[0][0]
    aligned = [v for v in votes if len(v) == winning_length]
    if len(aligned) < 2:
        return Counter(votes).most_common(1)[0][0]
    return "".join(
        Counter(v[i] for v in aligned).most_common(1)[0][0]
        for i in range(winning_length)
    )


def _is_near_duplicate(value, already):
    """True when `value` (one page's own field reading, e.g. a Seller
    Address line) already appears, punctuation/whitespace aside, SOMEWHERE
    within `already` (the group's accumulated multi-line value so far) -
    a genuine multi-page invoice's own repeated letterhead is rarely
    printed byte-identically page to page (e.g. "...Chennai," on one page,
    "...Chennai" - no trailing comma - on another), so the exact-substring
    check `value not in merged_fields[key]` alone lets that trivial
    difference through and needlessly duplicates the SAME line into the
    merged result.
    Sample: _is_near_duplicate('...Chennai', '...Chennai,') -> True"""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    value_n = norm(value)
    return bool(value_n) and value_n in norm(already)


# A physical-dimension spec with no unit word of its own (e.g. `18.5"` for a
# monitor's screen size) - digits then a bare inch/feet mark, nothing else.
_SIZE_SPEC_RE = re.compile(r'^\d+(\.\d+)?["\']$')

# A model/part number with no letters at all (e.g. "# 516810-002",
# "516810-002") has no alpha character for has_text's own isalpha() check to
# catch, and it isn't a bare size spec either - but it is unmistakably a
# product code, not a stray money/tax figure that leaked onto its own row:
# a real monetary figure is only ever digits plus comma/period/currency
# symbols (is_number already strips exactly those before matching), so the
# "#" and/or the hyphen gluing two digit groups together here is never part
# of a plain number. A mandatory "#" or a hyphen/slash actually joining two
# digit groups is required - a bare digit run on its own (e.g. a leaked
# phone number or amount with no punctuation) is already handled by the
# existing number-exclusion logic and must NOT start matching here too, the
# same regression a broader "any non-numeric token" rule caused earlier
# (see has_text's own comment above). Deliberately excludes a plain
# DD-MM-YYYY/DD/MM/YYYY date (same "digit groups joined by one separator"
# shape) so a stray date sitting near the table isn't mistaken for one.
_PART_NO_RE = re.compile(r"^#\s*\d[\d\-/]*\d$|^\d+(?:[\-/]\d+)+$")
_DATE_LIKE_RE = re.compile(r"^\d{1,4}[/-]\d{1,2}[/-]\d{1,4}$")


def _norm_gstin(value):
    """Uppercase, alphanumerics only, with look-alike characters folded —
    for comparing GSTIN values only, never for storing one. The same number
    read as "...CIZP" on one line and "...C1ZP" on another must compare equal,
    or the buyer's GSTIN gets accepted as the seller's."""
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper()).translate(
        str.maketrans("IOSBZ", "10582"))


# "Serial Number:XXXX", "Serial No.: XXXX", "S/N: XXXX", "Sr. No: XXXX" - the
# value is one unspaced token (letters/digits/dashes); only stripped when it
# contains a digit, so a plain word after the label is never eaten.
_SERIAL_NO_RE = re.compile(
    r"(?i)\b(?:serial\s*(?:no\.?|number)|s\s*/\s*n|sr\.?\s*no\.?)\s*[:#\-]?\s*"
    r"(?P<val>[A-Za-z0-9][A-Za-z0-9\-]*)"
    # ...and any further serials of the same list ("S/N: A1B2C3 / D4E5F6, ..."):
    # unspaced UPPERCASE alphanumerics of 6+ chars that contain a digit.
    r"(?:[\s,/&]+(?-i:(?=[A-Z0-9\-]*\d)[A-Z0-9][A-Z0-9\-]{5,})(?![A-Za-z0-9\-]))*"
    # ...and the vendor's own stock tag in brackets right after the serial
    # ("S0N3CY4B (HDD-66284)").
    r"(?:\s*\((?-i:[A-Z]{2,6})-\d{4,}\))?"
)


# Dell hardware serial in its hyphenated form, printed with no label at all.
_DELL_TAG_RE = re.compile(r"(?i)\bCN-[0-9A-Z]{6}(?:-[0-9A-Z]{3,5}){3,}\b")

# A bare list of 2+ serial numbers with no "S/N:"/"Serial No." label at all
# (e.g. Sogo Computers' own continuation line "3ZXRTD4 / 59YRTD4 / HT2S7D4 /"
# - one serial per unit of a multi-quantity item, slash-separated). Each
# token must be ALL-CAPS/digits only (no lowercase - real description text
# never is) and contain at least one digit, so an ordinary part number or
# model code standing alone (needs 2+ slash-joined tokens here) is never
# mistaken for this.
_BARE_SERIAL_LIST_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Z0-9]*\d)[A-Z0-9]{5,12}"
    r"(?:\s*/\s*(?=[A-Z0-9]*\d)[A-Z0-9]{5,12}){1,}"
    r"\s*/?\s*(?![A-Za-z0-9])"
)


# A table row's own serial-number column bleeding into the start of the
# Description cell ("2|GSAY0128Grandstream GWN7660E...", "1|HPMN032HP..."):
# a misdetected column boundary on that one row carries the adjacent
# "Sl.No" cell's digit plus the column's vertical rule character into the
# Description text. A genuine description never starts with a bare number
# immediately followed by "|", so this is always noise, never content.
_LEADING_SL_NO_PIPE_RE = re.compile(r"^\s*\d{1,3}\s*\|\s*")

# A Unit-of-Measure + money-shaped amount cluster bleeding into the middle
# of the Description cell ("Mother Board Nos19,980.00Nos Lenovo..."; "CARD
# Nos 4,900.00 Nos 4,900.00 HP..."), splitting the item's short name from
# its own continuation/spec line - the row's Unit/Rate columns were
# re-printed inline instead of staying in their own cells. One or more
# repeated UOM+amount tokens, with an optional trailing bare UOM, are
# always this column bleed (a genuine description never contains a
# standalone UOM word glued directly to a 2-decimal money figure).
_UOM_AMOUNT_CLUSTER_RE = re.compile(
    r"(?i)\b(?:(?:nos|pcs|pc|set|sets|box|boxes|unit|units|qty)\s*[\d,]+\.\d{2}\s*)+"
    r"(?:nos|pcs|pc|set|sets|box|boxes|unit|units|qty)?\b"
)

# Unit words dropped from a line's description only when the word sits under
# the Quantity/Rate/Per/Amount/Total column ("1 set", "3,500.00 set") - the
# same word inside the Description column ("bottom cover set") is kept.
_COLUMN_UNIT_WORDS = frozenset({
    "no", "nos", "pcs", "pc", "set", "sets", "box", "boxes", "unit", "units",
    "qty", "each", "ea", "pair", "pairs", "pkt", "pkts", "pack", "roll",
    "rolls", "mtr", "mtrs", "kg", "kgs", "ltr", "ltrs", "lot", "job",
})

# A "Financial Year" marker on its own continuation/spec line ("AMC FOR
# NSDL EQUITY ISIN: INE2PP801014 FOR FY 2026-27") sometimes loses BOTH
# surrounding gaps to OCR, gluing it to the word right before it and to
# its own year range ("...INE2PP801014 FORFY2026-27"). The "after FY"
# gap (FY2026-27 -> FY 2026-27) is safe to restore unconditionally - "FY"
# is only ever immediately followed by a year-range shape (4/2-digit
# year, a dash, a 2-digit year) when it means Financial Year, never as
# part of a genuine continuous word. The "before FY" gap is narrower on
# purpose: only recognized short connector words (FOR/OF/IN/TO/FROM/
# DURING/UPTO/TILL) qualify, NOT any letter - a bare letter-before-FY
# check would also fire mid-word on real words that happen to end "...FY"
# (VERIFY, SATISFY, CERTIFY, ...), wrongly splitting them in two. Case-
# sensitive (this marker and its connector words are always printed in
# caps on these invoices) so an unrelated lowercase word is never
# touched. Each gap is fixed independently - a line that already has one
# of the two spaces right keeps it untouched.
_FY_YEAR_GLUED_RE = re.compile(
    "|".join(
        rf"(?<=\b{word})(?=FY\d{{2,4}}-\d{{2,4}}\b)"
        for word in ("FOR", "OF", "IN", "TO", "FROM", "DURING", "UPTO", "TILL")
    )
    + r"|(?<=FY)(?=\d{2,4}-\d{2,4}\b)"
)

# A rental/lease invoice's own restated billing period ("Rental Charges
# From : 22-10-2026 To : 21-11-2026") - administrative boilerplate repeated
# on every such invoice regardless of item, never part of the item's own
# name. Both dates are required so a genuine "From ... To ..." describing
# the item itself (rare, but not the label this is built around) isn't
# touched without the distinctive "Rental Charges" lead-in.
_RENTAL_CHARGES_PERIOD_RE = re.compile(
    r"(?i)Rental\s+Charges\s+From\s*:?\s*[\d./-]+\s*To\s*:?\s*[\d./-]+"
)

# A restated Purchase Order reference ("REF P.O.PO-2627-101648-", "Ref PO
# No: 12345") glued into the Description - the label makes it unambiguous
# this is a cross-reference, not the item's own name.
_REF_PO_RESTATEMENT_RE = re.compile(r"(?i)\bREF\.?\s*P\.?\s*O\.?\s*(?:No\.?)?\s*[:#]?\s*[A-Za-z0-9\-/]*")

# A restated validity/expiry date ("Validity till 21/7/2027", "P.O VALID
# TILL 22-10-2026") - same reasoning as the rental period above. An
# optional leading dash/"P.O" prefix (however that restatement happened to
# be worded on this invoice) is swallowed too, so it doesn't survive as an
# orphan fragment once the date itself is removed.
_VALIDITY_TILL_RE = re.compile(r"(?i)[-\s]*(?:P\.?O\.?\s*)?valid(?:ity)?\s+till\s*:?\s*[\d./-]+")

# A rental/lease invoice that restates the end-customer's name inline
# ("CLIENT NAME - DIMEXON DIAMONDS LTD") - verified absent from every
# other invoice ever processed, so this trio only ever fires on that
# narrow, distinctive layout. Once that label shows up: the leading
# "<DC.No>/<DC.No> <DCDate>" pair restated at the very start of the cell
# is noise (see _LEADING_REF_DATE_RE), everything from "CLIENT NAME"
# onward (the restated name plus whatever technical spec paragraph
# follows it) is noise, and the bare asset-tag code immediately preceding
# "CLIENT NAME" (e.g. "F2WS542", "1PL99V2" - no label of its own, unlike
# _SERIAL_NO_RE's cases) is noise too - what's left between them is the
# item's genuine product name.
_CLIENT_NAME_PRESENT_RE = re.compile(r"(?i)CLIENT\s+NAME")
_LEADING_REF_DATE_RE = re.compile(r"^\s*\S+/\S+\s+\d{1,2}/\d{1,2}/\d{4}\s*")
# A "Stay Date"/similar date column with no gap before its own row's
# Description text can OCR its day+month+year as one glued token with the
# leading day split off separately ("24 Nov 2026" -> "24" + "NoV2026", a
# travel/booking invoice's own check-in/stay date, e.g. TRAVEL PLUS) -
# never a genuine product/service name, so it's excluded from Description
# wherever it lands, regardless of which (if any) column it's nearest to.
# Case-insensitive and tolerant of a stray capital mid-word (OCR case
# noise, "NoV" for "Nov") since the month abbreviation is matched as a
# whole, case-folded unit.
_MONTH_YEAR_FRAGMENT_RE = re.compile(
    r"(?i)^\d{0,2}(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\d{4}$"
)
_CLIENT_NAME_ONWARD_RE = re.compile(r"(?i)CLIENT\s+NAME.*$", re.DOTALL)
_TRAILING_ASSET_TAG_RE = re.compile(r"\s+[A-Z0-9]{5,10}\s*$")


# A page that IS a government-generated E-way Bill copy in its own right -
# not an ordinary invoice page that merely prints its OWN "E-way Bill No."
# as one field among many (that alone doesn't make the page an e-way bill;
# plenty of tax invoices carry that single label/value pair in their
# footer). The dedicated e-way bill document is built entirely around the
# transport details instead - "Part-A"/"Part-B" sections, a validity
# window, approx. distance - which an ordinary tax invoice never has, so
# requiring BOTH the heading phrase and one of those layout markers avoids
# misfiring on a normal invoice's own e-way-bill-number footer line.
_EWAY_BILL_TITLE_RE = re.compile(r"\be[-\s]?way\s+bill\b", re.IGNORECASE)
_EWAY_BILL_LAYOUT_RE = re.compile(
    r"part[-\s]?a\b|part[-\s]?b\b|approx\.?\s*dist(?:ance)?|valid\s*(?:up\s*to|until|from)",
    re.IGNORECASE,
)


def _is_eway_bill_page(page_text):
    """True when a page is a standalone E-way Bill copy (see note above),
    not a real invoice page of its own."""
    if not page_text:
        return False
    return bool(_EWAY_BILL_TITLE_RE.search(page_text) and _EWAY_BILL_LAYOUT_RE.search(page_text))


# A telecom-style "postpaid monthly statement" bundle (Bharti Airtel's own
# EXPENSES template, e.g.) packages several physically different pages
# into one PDF around its one real GST tax invoice page: a cover summary
# page ("POSTPAID Wi-Fi MONTHLY STATEMENT" - Total Amount Payable/Due
# Date, with its OWN "This Month's Charges Summary" table - the real per-
# connection line item, see telecom_statement.py), a Bills & Payments
# history page (plus unrelated ad content, nothing useful at all), and a
# granular charges-in-detail page (whose OWN footer carries the Seller's
# GSTIN - "GST registration no:...", see telecom_statement.py again) -
# none of which are the invoice itself, just a wrapper/trailer around it.
# Only the "FIXEDLINE AND WI-FI SERVICES"/"Original Copy for Recipient"
# tax invoice page in between is trusted for header fields (Seller/Buyer/
# GSTIN/Bill No/Dated/Address) via the ordinary generic extraction - the
# cover/detail pages' own guesses at those would only corrupt them (e.g.
# the cover page's own running header mistaken for the Seller Name, or
# the detail page's own bare HSN-only table row - no description at all -
# overriding the cover page's richer per-connection one) - so only their
# raw TEXT is kept, for telecom_statement.py's own small dedicated
# parsers to each find their one real fact in, never their generic
# Fields/Items. The history/ad page contributes nothing at all, not even
# text. Keyed on each page's own distinctive heading, same content-based
# approach as _is_eway_bill_page, not a hardcoded page number - a future
# month's statement may not always be exactly 4 pages, nor in the same
# order.
_TEXT_ONLY_PAGE_RE = re.compile(
    # "P" misprints as "F" in this bill's own template on some pages (its
    # cover page literally renders "FOSTPAID..." - confirmed on the real
    # PDF, not an OCR artifact), and OCR commonly drops the space between
    # adjacent words entirely ("MONTHLYSTATEMENT") - `\s*` throughout
    # tolerates that without loosening anything a real space wouldn't
    # already match.
    r"[pf]ostpaid\s*wi-?fi\s*monthly\s*statement"
    r"|your\s*charges\s*in\s*detail",
    re.IGNORECASE,
)

_PURE_WRAPPER_RE = re.compile(
    r"bills\s*&\s*payments\s*summary",
    re.IGNORECASE,
)


def _is_text_only_page(page_text):
    """True when a page is a postpaid-statement bundle's own cover or
    charges-in-detail page (see note above) - its raw text is still kept
    (for telecom_statement.py's own small dedicated parsers), but never
    its Fields/Items."""
    if not page_text:
        return False
    return bool(_TEXT_ONLY_PAGE_RE.search(page_text))


def _is_pure_wrapper_page(page_text):
    """True when a page is a postpaid-statement bundle's own history/ad
    or charges-in-detail page (see note above) - contributes nothing at
    all, not even text."""
    if not page_text:
        return False
    return bool(_PURE_WRAPPER_RE.search(page_text))


def _digits_belong_to_text(words, idx, value_cols):
    """True when the leading digits of a wrapped description row are part of
    its text: printed joined to the next word ("126NW") or one normal space
    before it - not standing alone in another column ("4 |    3CQ60103NS")."""
    w = words[idx] if idx < len(words) else None
    if w is None:
        return False
    if "glue" in w or not re.fullmatch(r"\d{1,3}[.)]?", w["text"].strip()):
        return True
    nxt = words[idx + 1] if idx + 1 < len(words) else None
    return nxt is not None and 0 <= nxt["x"] - w.get("right", w["x"]) <= 30


_CODE_WORD_RE = re.compile(r"\w{6,40}")


def _handwritten_codes(text):
    """Digit codes (6-40 long) in one handwritten line, look-alike letters
    read as digits. Sample: _handwritten_codes("Gcode8-A0301012") -> {"40301012"}"""
    from backend.reading import gl_code
    out = set()
    for w in _CODE_WORD_RE.findall(str(text or "")):
        # "8A0301012": the caption's last stroke stuck on - dropped only when
        # the whole word is not a code, so a code's tail never counts alone.
        for part in (w, w[1:]):
            d = gl_code._normalize_digits(part)
            if d and 6 <= len(d) <= 40 and d.isdigit():
                out.add(d)
                break
    return out


class OCREngine:

    _ocr = None

    # PaddleOCR inference is not thread-safe; serialize it so a training
    # job and a processing job can run concurrently without corrupting the
    # shared model.
    _ocr_lock = threading.Lock()

    @classmethod
    def initialize(cls):

        if cls._ocr is not None:
            return

        # Imported here, not at module level: importing PaddleOCR takes many
        # seconds, and a born-digital PDF (text layer, no OCR) never needs it -
        # so extraction workers start in ~1 s and only a run that actually
        # meets a scanned page pays for it.
        from paddleocr import PaddleOCR

        print("Loading PaddleOCR...")

        start = time.perf_counter()

        cls._ocr = PaddleOCR(
            lang="en",

            # PaddleOCR 2.7.x parameters
            # Angle classification handles rotated scans / photos.
            use_angle_cls=True,

            use_gpu=False,

            # Parallel extraction workers set PIIPS_OCR_THREADS so N processes
            # share the cores instead of each using all of them; never more
            # than 5 threads per reader.
            cpu_threads=max(1, min(5, int(os.environ.get("PIIPS_OCR_THREADS") or 5))),

            enable_mkldnn=True,

            show_log=False
        )

        print(
            f"PaddleOCR Loaded in {time.perf_counter()-start:.2f} sec"
        )
    def __init__(self):
        # PaddleOCR itself is loaded lazily, on the first page that needs OCR
        # (see initialize / process_page) - constructing the engine is cheap.
        pass

    # Standalone image formats accepted in addition to PDF
    IMAGE_EXTS = (
        ".png", ".jpg", ".jpeg",
        ".tif", ".tiff", ".bmp", ".webp",
    )

    # File kinds, in the order the progress bar draws them.
    KIND_ORIGINAL, KIND_SCANNED, KIND_PHOTO = 0, 1, 2

    def classify_file(self, path):
        """Which kind of document `path` is, WITHOUT extracting it: 0 = an
        original born-digital PDF (every page has a text layer), 1 = a scan /
        photocopy (some page needs OCR), 2 = a photographed/blurry page or an
        unreadable file. Mirrors the checks read_pdf itself makes.
        Sample: OCREngine().classify_file('a.pdf') -> 0"""
        try:
            ext = os.path.splitext(path)[1].lower()
            image = None
            if ext == ".pdf" and fitz is not None:
                doc = fitz.open(path)
                try:
                    for page in doc:
                        if not page.get_text("text").strip():
                            # A thumbnail is plenty to tell a flat scan from a
                            # photographed page (this only decides the ORDER
                            # of the progress pieces; read_pdf does the real,
                            # full-resolution checks) and is ~50x cheaper
                            # than the 300 DPI OCR render.
                            pix = page.get_pixmap(dpi=60)
                            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                                pix.height, pix.width, pix.n)
                            image = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2BGR)
                            break
                finally:
                    doc.close()
                if image is None:
                    return self.KIND_ORIGINAL
            else:
                image = cv2.imread(path)
                if image is None:
                    return self.KIND_PHOTO
                image = cv2.resize(image, None, fx=0.25, fy=0.25) if max(image.shape[:2]) > 1600 else image
            if _looks_like_photo_page(image):
                return self.KIND_PHOTO
            return self.KIND_SCANNED
        except Exception:  # noqa: BLE001 - unreadable: last in line
            return self.KIND_PHOTO

    def file_to_images(self, path):
        """
        Load a document as a list of BGR page images.

        Accepts any of:
          * born-digital PDF (with a text layer)
          * scanned PDF
          * photo PDF
          * a standalone image file (photo / scan export)

        Every input is rasterised to an image and OCR'd, so the presence
        or absence of an embedded text layer does not matter.
        """

        ext = os.path.splitext(path)[1].lower()

        # ---- PDF (digital, scanned or photo) ----
        if ext == ".pdf":

            pages = convert_from_path(path, dpi=300)

            images = []
            for page in pages:
                images.append(
                    cv2.cvtColor(np.array(page), cv2.COLOR_RGB2BGR)
                )
            return images

        # ---- Standalone image file ----
        if ext in self.IMAGE_EXTS:

            # np.fromfile keeps non-ASCII / Windows paths working,
            # which cv2.imread does not handle reliably.
            data = np.fromfile(path, dtype=np.uint8)

            img = cv2.imdecode(data, cv2.IMREAD_COLOR)

            if img is None:
                raise ValueError(
                    f"Could not decode image file: {path}"
                )

            return [img]

        raise ValueError(
            f"Unsupported file type '{ext}'. "
            f"Accepted: .pdf or {', '.join(self.IMAGE_EXTS)}"
        )
        
    def _pdf_text_boxes(self, page):
        """(boxes, is_broken_font) for a born-digital PDF page, boxes in the
        SAME schema as normalize_result, scaled to the 300-dpi pixel space
        the pipeline expects. boxes is [] when the page has no usable text
        layer (so it falls back to OCR); is_broken_font is True only when
        that's because of a bad ASCII ratio (plenty of real text, just a
        broken font encoding) - a genuinely scanned/photographed page with
        no text layer at all is never "broken font", since there's no text
        there to have a bad encoding in the first place. The distinction
        matters to read_pdf: a broken-font page is still an original,
        born-digital PDF (OCR reads the same crisp rendered page a normal
        viewer would see) - never a scan/photocopy, so it must never be
        rejected or gated by the allow_scanned_pdfs_* toggle the way an
        actually-scanned page is."""
        if fitz is None:
            return [], False
        words = page.get_text("words") or []   # (x0,y0,x1,y1,word,block,line,n)
        text_len = sum(len((w[4] or "").strip()) for w in words)
        if len(words) < _MIN_TEXT_WORDS or text_len < _MIN_TEXT_CHARS:
            return [], False

        # See _MIN_ASCII_LETTER_RATIO's own comment: a broken/custom font
        # can pass the checks above with plenty of "words" that are pure
        # gibberish. Caught here (treated the same as "no usable text
        # layer") so the page falls back to OCR instead of extracting
        # confident nonsense.
        letters = [c for w in words for c in (w[4] or "") if c.isalpha()]
        if letters:
            ascii_ratio = sum(1 for c in letters if c.isascii()) / len(letters)
            if ascii_ratio < _MIN_ASCII_LETTER_RATIO:
                return [], True

        # See _has_corrupted_numeric_fields's own comment: a narrower,
        # sneakier variant of the same broken-font problem, where only the
        # invoice's own variable fields (never the static template text
        # around them) are corrupted - the ratio check above has nothing to
        # catch here, since the surrounding letters are all genuine.
        if _has_corrupted_numeric_fields(page):
            return [], True

        # Merge words into line segments (by block+line), splitting where the
        # horizontal gap between consecutive words is large — this reproduces
        # PaddleOCR's phrase-level detection boxes (a label and its value stay
        # separate), which the anchor/column extractor is tuned for. Word-level
        # boxes shifted values into the wrong columns.
        s = _PDF_POINT_SCALE
        groups = {}
        for x0, y0, x1, y1, word, block, line, *_ in words:
            if (word or "").strip():
                groups.setdefault((block, line), []).append((x0, y0, x1, y1, word.strip()))

        boxes = []
        for _key, ws in groups.items():
            ws.sort(key=lambda w: w[0])
            seg = []
            for w in ws:
                if seg:
                    prev = seg[-1]
                    gap = w[0] - prev[2]                 # x0(cur) - x1(prev), points
                    height = max(prev[3] - prev[1], 1)
                    if gap > 1.5 * height:               # big gap -> new segment/cell
                        boxes.append(self._seg_box(seg, s))
                        seg = []
                seg.append(w)
            if seg:
                boxes.append(self._seg_box(seg, s))
        return boxes, False

    @staticmethod
    def _seg_box(seg, s):
        """Build a normalize_result-shaped box from a run of words (scaled)."""
        left = min(w[0] for w in seg) * s
        top = min(w[1] for w in seg) * s
        right = max(w[2] for w in seg) * s
        bottom = max(w[3] for w in seg) * s
        text = " ".join(w[4] for w in seg)
        return {
            "text": text, "confidence": 1.0,
            "box": [[left, top], [right, top], [right, bottom], [left, bottom]],
            "x": left, "y": top, "left": left, "top": top,
            "right": right, "bottom": bottom,
            "width": right - left, "height": bottom - top,
            "center_x": left + (right - left) / 2,
            "center_y": top + (bottom - top) / 2,
        }

    @staticmethod
    def _detect_skew_angle(gray):
        """The small rotation (degrees, positive = counter-clockwise) that
        straightens a tilted scan/photo - found by the standard
        projection-profile method: at the TRUE angle, rotating makes the
        text lines fall into clean horizontal bands, which peaks the
        variance of each row's ink-pixel count (a still-crooked page
        instead smears every row's sum toward the same flat average).
        Run on a small downscaled copy (the angle doesn't depend on
        resolution) in a coarse-then-fine search so it stays well under a
        second even at full page size. Returns 0.0 for a page with too
        little text to measure reliably.
        Sample: OCREngine._detect_skew_angle(gray_page) -> -2.3"""
        h, w = gray.shape[:2]
        scale = 800 / max(h, w) if max(h, w) > 800 else 1.0
        small = cv2.resize(gray, None, fx=scale, fy=scale) if scale != 1.0 else gray
        thresh = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
        if cv2.countNonZero(thresh) < 200:
            return 0.0
        sh, sw = thresh.shape[:2]
        center = (sw / 2, sh / 2)

        def score(angle):
            mat = cv2.getRotationMatrix2D(center, angle, 1.0)
            rotated = cv2.warpAffine(thresh, mat, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
            row_sums = rotated.sum(axis=1).astype(np.float64)
            return float(np.var(row_sums))

        best_angle, best_score = 0.0, score(0.0)
        for angle in np.arange(-10.0, 10.01, 1.0):
            s = score(angle)
            if s > best_score:
                best_score, best_angle = s, angle
        for angle in np.arange(best_angle - 1.0, best_angle + 1.01, 0.1):
            s = score(angle)
            if s > best_score:
                best_score, best_angle = s, angle
        return round(best_angle, 1)

    @staticmethod
    def _deskew_image(image):
        """Straighten a tilted scan/photo (see _detect_skew_angle),
        expanding the canvas so a rotated corner is never cropped off and
        filling the new border with white (matches a scanned page's own
        background - a black corner would otherwise confuse table/row
        detection downstream). A near-zero angle (< 0.3 deg) is left
        untouched entirely - rotating an already-straight page only costs
        interpolation quality for no real benefit.
        Sample: OCREngine._deskew_image(tilted_page) -> straightened_page"""
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        angle = OCREngine._detect_skew_angle(gray)
        if abs(angle) < 0.3:
            return image
        h, w = image.shape[:2]
        center = (w / 2, h / 2)
        mat = cv2.getRotationMatrix2D(center, angle, 1.0)
        cos, sin = abs(mat[0, 0]), abs(mat[0, 1])
        new_w = int(h * sin + w * cos)
        new_h = int(h * cos + w * sin)
        mat[0, 2] += (new_w - w) / 2
        mat[1, 2] += (new_h - h) / 2
        return cv2.warpAffine(
            image, mat, (new_w, new_h), flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255),
        )

    @staticmethod
    def _render_pdf_page(pdf_path, page_no):
        """Rasterise a single PDF page at the OCR DPI for a page that must
        be OCR'd (no usable text layer of its own).

        PyMuPDF (fitz) first, not poppler - a real, measured quality
        difference, not a style preference: the SAME PDF/page/DPI rendered
        via poppler (pdf2image's convert_from_path) then fed to PaddleOCR
        read a clearly-legible line as "ZAAAA P NAAA TAAAAAAAH IAAAAA
        NAAAAAAAA AAAAA AR" at confidence 0.55; the identical page
        rendered via fitz instead and fed to the exact same PaddleOCR call
        read it correctly ("22 SENAI THALAIVAR MALLIGAI HABIBULLAH ROAD T
        NAGAR") at confidence 0.99. fitz is already required for this
        method to be reached at all (see _page_inputs's own `fitz is not
        None` guard), so no extra fallback is needed here."""
        with fitz.open(pdf_path) as doc:
            if not (1 <= page_no <= doc.page_count):
                return None
            pix = doc[page_no - 1].get_pixmap(dpi=_OCR_DPI, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            image = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            return OCREngine._deskew_image(image)

    def _header_image_boxes(self, page, text_boxes):
        """Extra word boxes OCR'd from a logo/letterhead picture embedded at
        the very TOP of an otherwise born-digital page - some vendors paste
        their printed letterhead in as an image (scanned paper, or just a
        logo graphic) above an invoice body that's typed digitally below
        it, so the real text layer starts only below that picture and never
        carries the seller's name/address at all.

        Scoped tightly to avoid ever touching a page that already works:
        only looks within the page's own top ~22% (where a letterhead
        banner sits), only at an image wide enough to be a banner (not a
        small corner logo/stamp), and - critically - only when the real
        text layer has NOTHING of its own already up there. An ordinary
        letterhead with a small logo sitting ALONGSIDE real text in that
        same spot (the common case, already handled by the ordinary
        text-based Seller Name detection) never reaches this at all. OCRs
        ONLY that one cropped region, never the rest of the page - the page
        is still a genuine born-digital PDF, not a scanned one, and must
        never be gated by the allow_scanned_pdfs_* toggle.
        Returns [] when there's no such image, or the text layer already
        covers that area."""
        s = _PDF_POINT_SCALE
        page_h = page.rect.height
        page_w = page.rect.width
        top_limit = page_h * 0.22

        best = None
        for img in page.get_images(full=True):
            try:
                rects = page.get_image_rects(img[0])
            except Exception:  # noqa: BLE001 - a malformed image ref is just skipped
                continue
            for rect in rects:
                if (rect.y0 < top_limit and rect.width >= page_w * 0.4
                        and rect.height >= 10):
                    if best is None or rect.y0 < best.y0:
                        best = rect
        if best is None:
            return []

        # Real text that overlaps the IMAGE'S OWN band specifically (not
        # just "somewhere in the page's top region" - the real invoice
        # body's very first line can easily start a little further down the
        # page than that, well short of the image's own bottom edge, and
        # must never be mistaken for "this image already has text on top of
        # it"). Only skip the OCR when something genuinely shares the
        # image's own space.
        if any(best.y0 <= (b["top"] / s) <= best.y1 for b in text_boxes):
            return []

        # Rendered well above the pipeline's usual 300 dpi: this is one
        # small, isolated crop (not a whole page), so the extra cost is
        # negligible, and a decorative/stylised logo wordmark (unlike plain
        # printed text) measurably reads more reliably at a higher
        # resolution - confirmed directly against this exact kind of image
        # ("WIN TECHNOLOGIES" misread as "WIN TEGHNOLOGIEE" at 300 dpi,
        # read correctly at 450).
        crop_dpi = 450
        crop_scale = crop_dpi / 72.0
        try:
            pix = page.get_pixmap(clip=best, dpi=crop_dpi, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            image = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        except Exception:  # noqa: BLE001 - best-effort; fall back to no header text
            return []

        with OCREngine._ocr_lock:
            OCREngine.initialize()
            result = OCREngine._ocr.ocr(image, det=True, rec=True, cls=True)
        boxes = self.normalize_result(result)
        if not boxes:
            return []

        # A round logo badge sitting to one side of the wordmark often just
        # repeats the company name's own first word on its own ("WIN", next
        # to "WIN TECHNOLOGIES") - a short standalone box whose entire text
        # is already the leading word of a longer box nearby, roughly level
        # with it, is that badge, not independent content; dropped so the
        # two don't glue into a duplicated "WIN WIN TECHNOLOGIES" once
        # merged into one row below. Scoped tightly (exact first-word match,
        # same rough height) so it can't drop a genuinely distinct word.
        drop = set()
        for i, a in enumerate(boxes):
            a_word = a["text"].strip().lower()
            if not a_word or " " in a_word:
                continue
            for j, b in enumerate(boxes):
                if i == j:
                    continue
                b_first = b["text"].strip().split(" ", 1)[0].lower() if b["text"].strip() else ""
                if (a_word == b_first and len(b["text"].split()) > 1
                        and abs(a["center_y"] - b["center_y"]) < 0.6 * max(a["height"], b["height"])):
                    drop.add(i)
                    break
        if drop:
            boxes = [b for i, b in enumerate(boxes) if i not in drop]

        # The crop's own OCR coordinates start at (0, 0), in the crop_dpi
        # pixel space - rescale to the pipeline's standard 300-dpi space
        # first (coord / crop_scale * s), THEN shift by where the crop
        # itself sits on the full page, so these boxes land exactly where
        # a real text box at that same spot already would.
        off_x, off_y = best.x0 * s, best.y0 * s
        rescale = s / crop_scale
        for b in boxes:
            for k in ("x", "left", "right", "center_x"):
                b[k] = b[k] * rescale + off_x
            for k in ("y", "top", "bottom", "center_y"):
                b[k] = b[k] * rescale + off_y
            b["box"] = [[p[0] * rescale + off_x, p[1] * rescale + off_y] for p in b["box"]]
        return boxes

    # Optional per-file progress reporting (see read_pdf's `progress`): a
    # callable taking a 0..1 fraction of the WHOLE document, and the slice of
    # that range the page currently being processed covers.
    _progress_cb = None
    _page_span = (0.0, 1.0)
    # (page being read, pages in the file) while read_pdf runs, for the
    # "page 2 of 22" on the progress label. None before the pages are known.
    page_pos = None

    def _report(self, fraction):
        """Report progress within the current page (0..1), mapped into the
        document-wide fraction the caller asked for. Never raises.
        Sample: self._report(0.55)"""
        cb = self._progress_cb
        if cb is None:
            return
        lo, hi = self._page_span
        try:
            cb(lo + (hi - lo) * max(0.0, min(1.0, fraction)))
        except Exception:  # noqa: BLE001 - progress must never break extraction
            pass

    def _zoom_crop_reread(self, image, box):
        """Crop one box's own region out of the full-resolution page image,
        upscale it, and re-OCR only that small crop - the shared mechanics
        both _retry_low_confidence_boxes (triggered by low confidence) and
        _zoom_retry_single_value_fields (triggered by field identity,
        regardless of confidence) build on. Returns the single resulting
        box dict ({"text", "confidence"}), or None when the crop's own
        padding picked up more than one token (ambiguous to use safely) or
        nothing at all - never raises."""
        h, w = image.shape[:2]
        pad = max(4, int(round(box.get("height", 20) * 0.3)))
        top = max(0, int(box["top"]) - pad)
        bottom = min(h, int(box["bottom"]) + pad)
        left = max(0, int(box["left"]) - pad)
        right = min(w, int(box["right"]) + pad)
        if bottom <= top or right <= left:
            return None
        crop = image[top:bottom, left:right]
        scale = 3
        crop = cv2.resize(
            crop, (crop.shape[1] * scale, crop.shape[0] * scale),
            interpolation=cv2.INTER_CUBIC,
        )
        try:
            with OCREngine._ocr_lock:
                OCREngine.initialize()
                # cls=False - measured at ~85% of this call's own cost
                # (0.294s -> 0.045s) and needless here: the crop comes
                # from a page already oriented correctly by the main OCR
                # pass above, not a fresh, possibly-rotated photo.
                retry_result = OCREngine._ocr.ocr(crop, det=True, rec=True, cls=False)
        except Exception:  # noqa: BLE001 - the retry is a nice-to-have, never fatal
            return None
        retry_boxes = self.normalize_result(retry_result)
        return retry_boxes[0] if len(retry_boxes) == 1 else None

    def _reread_skipped_hsn(self, image, items, table_rows, boxes):
        """On a scan, OCR can skip one line's printed HSN/SAC cell entirely.
        When other lines have theirs, the cell's place is known - the same
        column, on this line's own row - so just that cell is read again,
        enlarged. Accepted only as a clean, complete code."""
        def find(test):
            return next(((row, w) for row in table_rows for w in row if test(w)), (None, None))

        for item in items:
            desc = re.sub(r"\W", "", str(item.get("Description") or "")).lower()
            if item.get("HSN") or item.get("charge") or len(desc) < 4:
                continue
            ref = None
            for other in items:
                hsn = str(other.get("HSN") or "")
                if re.fullmatch(r"\d{4}|\d{6}|\d{8}", hsn):
                    ref = find(lambda w: w["text"].strip() == hsn)[1]
                    if ref:
                        break
            if not ref:
                return
            row, _ = find(lambda w: len(re.sub(r"\W", "", w["text"])) >= 4 and
                          desc.startswith(re.sub(r"\W", "", w["text"]).lower()))
            # Something is already printed in that column: nothing was skipped.
            if not row or any(w["x"] < ref["right"] and w["right"] > ref["x"] for w in row):
                continue
            top, bottom = min(w["top"] for w in row), max(w["bottom"] for w in row)
            got = self._zoom_crop_reread(
                image, dict(ref, top=top, bottom=bottom, y=top, text="", confidence=0))
            code = re.sub(r"\s", "", got["text"]) if got else ""
            if (re.fullmatch(r"\d{4}|\d{6}|\d{8}", code)
                    and got["confidence"] >= _LOW_CONFIDENCE_RETRY_ACCEPT_MIN):
                item["HSN"] = code
                again = re.sub(r"\s", "", self._ocr_crop(
                    image, ref["left"] - 5, top - 3, ref["right"] + 5, bottom + 3, 2, det=False)[0])
                boxes.append(dict(ref, top=top, bottom=bottom, y=top, text=code, second=again,
                                  proven=again == code, handwritten=False))

    def _retry_low_confidence_boxes(self, image, boxes):
        """A second, closer look at the few boxes PaddleOCR itself flagged
        as unclear (confidence below _LOW_CONFIDENCE_RETRY_THRESHOLD) - see
        _zoom_crop_reread for the shared crop/upscale/re-OCR mechanics, and
        the threshold/cap/accept constants' own calibration notes above for
        why this stays cheap (capped, rare) and conservative (never
        accepts a merely-less-bad re-read). Returns `boxes` with any
        accepted re-reads applied in place; always safe to call with an
        empty or all-confident list (returns immediately, no OCR cost)."""
        if not boxes:
            return boxes
        candidates = [
            b for b in boxes
            if b.get("confidence") is not None
            and b["confidence"] < _LOW_CONFIDENCE_RETRY_THRESHOLD
        ]
        if not candidates:
            return boxes
        candidates.sort(key=lambda b: b["confidence"])
        for b in candidates[:_LOW_CONFIDENCE_RETRY_MAX_BOXES]:
            retry_box = self._zoom_crop_reread(image, b)
            # A merely-less-bad re-read is never trusted, only a genuinely
            # clean, more confident one - see the retry's own docstring.
            if (
                retry_box is not None
                and retry_box["confidence"] > b["confidence"]
                and retry_box["confidence"] >= _LOW_CONFIDENCE_RETRY_ACCEPT_MIN
            ):
                b["text"] = retry_box["text"]
                b["confidence"] = retry_box["confidence"]
        return boxes

    def _ocr_crop(self, image, left, top, right, bottom, scale, det=True):
        """Read one region enlarged. det=True: its boxes, in page coordinates.
        det=False: (text, confidence) of the region taken as one line."""
        h, w = image.shape[:2]
        left, top = max(0, int(left)), max(0, int(top))
        crop = image[top:min(h, int(bottom)), left:min(w, int(right))]
        if not crop.size:
            return [] if det else ("", 0.0)
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        try:
            with OCREngine._ocr_lock:
                OCREngine.initialize()
                result = OCREngine._ocr.ocr(crop, det=det, rec=True, cls=False)
            if not det:
                return result[0][0][0], float(result[0][0][1])
            found = self.normalize_result(result)
        except Exception:  # noqa: BLE001 - a second look is never fatal
            return [] if det else ("", 0.0)
        for b in found:
            for k in ("x", "left", "right", "center_x"):
                b[k] = b[k] / scale + left
            for k in ("y", "top", "bottom", "center_y"):
                b[k] = b[k] / scale + top
            for k in ("width", "height"):
                if k in b:
                    b[k] = b[k] / scale
            b["box"] = [[p[0] / scale + left, p[1] / scale + top] for p in b["box"]]
        return found

    def _second_look(self, image, boxes):
        """Read every line of a scan once more, enlarged and on its own. Two
        readings that agree prove the text; a disagreement means the print is
        not clear enough to trust ("second" / "proven" on each box, used by
        proof.py). The same look tells handwriting from print by its ink and
        restores a space lost on the full page ("SENAITHALAIVAR").

        With READ_TWICE off (the default - re-reading every line made scans
        too slow) each line is read only once: a line counts as proven when
        the OCR read it with confidence >= ONE_READING_CONFIDENCE. Its ink
        is still measured, so handwriting is still told from print."""
        for b in boxes:
            if not READ_TWICE:
                b["text"] = _fix_look_alikes(b["text"])
                b["second"] = b["text"] if b["confidence"] >= ONE_READING_CONFIDENCE else ""
                b["second_confidence"] = b["confidence"]
                b["proven"] = bool(reading_key(b["second"]))
                b["ink"] = _ink_colour(image, b)
                if re.search(r"\d[1Il|]$", b["text"].strip()) and _ends_in_table_line(image, b):
                    b["proven"], b["table_line"] = False, True
                continue
            edges = (b["left"] - 5, b["top"] - 3, b["right"] + 5, b["bottom"] + 3)
            second, conf = self._ocr_crop(image, *edges, 2, det=False)
            second = second.strip()
            code_beside = _AMOUNT_PLUS_CODE_RE.match(second)
            if code_beside:
                second, b["code_beside"] = code_beside.group(1), True
            b["second"], b["second_confidence"] = second, conf
            if conf < 0.85 and reading_key(second) != reading_key(b["text"]):
                # Enlarging blurred this line instead: one more look decides.
                third, third_conf = self._ocr_crop(image, *edges, 3, det=False)
                if third_conf >= 0.85 and reading_key(third) == reading_key(b["text"]):
                    second, conf = third.strip(), third_conf
                    b["second"], b["second_confidence"] = second, conf
            b["proven"] = bool(reading_key(second)) and reading_key(second) == reading_key(b["text"])
            b["ink"] = _ink_colour(image, b)
            if (b["proven"] and conf >= 0.9 and second.count(" ") > b["text"].strip().count(" ")
                    and re.sub(r"\s", "", second) == re.sub(r"\s", "", b["text"])
                    and self._ocr_crop(image, *edges, 1, det=False)[0].strip().count(" ")
                    > b["text"].strip().count(" ")):
                b["text"] = second
            # "|998713": the column line read along with the text.
            if b["proven"] and "|" in (b["text"].strip()[0], b["text"].strip()[-1]) and not (
                    "|" in (second[0], second[-1])):
                b["text"] = b["text"].strip().strip("|").strip()
            # A table line beside the text read as its last "1" ("0104 |").
            if re.search(r"\d[1Il|]$", b["text"].strip()) and _ends_in_table_line(image, b):
                b["proven"], b["table_line"] = False, True
            b["text"], b["second"] = _fix_look_alikes(b["text"]), _fix_look_alikes(b["second"])
        print_ink = sorted(b["ink"] for b in boxes if b["confidence"] >= 0.95)
        usual = print_ink[len(print_ink) // 2] if print_ink else 0
        heights = sorted(b["height"] for b in boxes)
        tall = 1.4 * heights[len(heights) // 2] if heights else 0
        letterhead = min([b["top"] for b in boxes if _PARTY_CAPTION_RE.match(b["text"].strip())]
                         + [image.shape[0] * 0.35])
        for b in boxes:
            pen = b["ink"] >= max(45, usual + 25) and (not b["proven"] or b["confidence"] < 0.93)
            # Black pen: much taller than the print around it and less surely
            # read. The letterhead's own large titles are left out of this.
            scrawl = len(reading_key(b["text"])) >= 4 and b["top"] > letterhead and (
                (not b["proven"] and b["confidence"] < 0.86 and b["height"] > tall)
                or (b["confidence"] < 0.96 and b["height"] > 1.4 * tall))
            # A printed amount with a code written right beside it is print.
            b["handwritten"] = bool(pen or scrawl) and not b.get("code_beside")
        # A printed line not surely read on its own (confidence between
        # SECOND_LOOK_FLOOR and ONE_READING_CONFIDENCE): read once more,
        # enlarged and on its own. Proven only when both readings agree
        # exactly ("2" of a two-line HSN, an invoice No. line at 86%). Lines
        # read surely are never re-read, so this costs time only where the
        # print is doubtful. Done after handwriting is told apart above, so
        # that is not changed.
        if not READ_TWICE:
            for b in boxes:
                if (b["handwritten"] or b.get("proven") or b.get("table_line")
                        or not (SECOND_LOOK_FLOOR <= b["confidence"] < ONE_READING_CONFIDENCE)
                        or not reading_key(b["text"])):
                    continue
                edges = (b["left"] - 5, b["top"] - 3, b["right"] + 5, b["bottom"] + 3)
                first_again = ""
                for scale in (2, 3):
                    again = _fix_look_alikes(self._ocr_crop(image, *edges, scale, det=False)[0].strip())
                    first_again = first_again or again
                    if reading_key(again) == reading_key(b["text"]):
                        b["second"], b["proven"] = again, True
                        break
                else:
                    # The lines differ (a faint caption beside the value):
                    # the enlarged reading is kept, so a value that shows
                    # identically in both readings is still proven by
                    # proof.py ("L402261142845463" in both), the rest not.
                    b["second"] = first_again
        # A handwritten code (G/L Code, vendor code) read only once, its line
        # not surely read as a whole (a scrawled caption beside the digits):
        # read that line again, enlarged and on its own. The code counts as
        # read twice only when both readings give the very same digits.
        for b in boxes:
            if not b["handwritten"] or reading_key(b.get("second")):
                continue
            first = _handwritten_codes(b["text"])
            if not first:
                continue
            edges = (b["left"] - 5, b["top"] - 3, b["right"] + 5, b["bottom"] + 3)
            for scale in (2, 3):
                again = self._ocr_crop(image, *edges, scale, det=False)[0].strip()
                if first & _handwritten_codes(again):
                    b["second"] = again
                    break

    def _reread_letterhead(self, image, boxes):
        """A second, enlarged look at the seller's printed block of a scan
        (everything above the first Bill To / Ship To caption). On the whole
        page its small print is shrunk so far that a line can be skipped
        outright (the GSTIN line of a letterhead, one line of an address) or
        lose a comma ("C-179, 10th" -> "C-17910th"). `boxes` is updated in
        place; only a clearly read line is ever added."""
        captions = [b["top"] for b in boxes if _PARTY_CAPTION_RE.match(b["text"].strip())]
        limit = min(captions + [image.shape[0] * 0.35])
        block = sorted((b for b in boxes if b["bottom"] <= limit + b["height"] * 0.5),
                       key=lambda b: b["center_y"])

        def overlap(a, b):
            return min(a["right"], b["right"]) - max(a["left"], b["left"])

        def seller_zone(lines):
            """First PIN digits possible in the state of the seller's GSTIN."""
            for b in lines:
                code = anchor_extract._gstin_from_text(b["text"])
                if len(code) == 15 and anchor_extract._gstin_checksum_ok(code):
                    return _PIN_ZONE.get(code[:2])
            return None

        added = []
        looked = 0
        for i, a in enumerate(block):
            below = next((b for b in block[i + 1:]
                          if b["center_y"] - a["center_y"] > a["height"] * 0.5
                          and overlap(a, b) > 0.5 * min(a["width"], b["width"])), None)
            if below is None or looked >= 8:
                continue
            gap = below["center_y"] - a["center_y"]
            # Room for a whole skipped line, but not a genuinely empty area.
            if not 1.35 * min(a["height"], below["height"]) <= gap <= 4.5 * a["height"]:
                continue
            looked += 1
            left, right = min(a["left"], below["left"]), max(a["right"], below["right"])
            width = right - left

            def skipped(side, scale):
                """(lines not read before, True when one runs out of the region)"""
                lo, hi = max(0, left - side), min(image.shape[1], right + side)
                lines, cut = [], False
                faint.append({})
                for b in self._ocr_crop(image, lo, a["top"] - 4, hi, below["bottom"] + 4, scale):
                    if (b["confidence"] < 0.75 or len(re.sub(r"\W", "", b["text"])) < 6
                            or not a["center_y"] < b["center_y"] < below["center_y"]
                            or b["height"] > 1.6 * max(a["height"], below["height"])):
                        continue
                    # Already read: another box on this very line.
                    if any(overlap(b, o) > 0 and abs(b["center_y"] - o["center_y"])
                           < 0.35 * max(o["height"], b["height"]) for o in boxes + added):
                        continue
                    if b["confidence"] < 0.93:
                        # Faint "CITY - 641045": kept aside, see below.
                        m = re.fullmatch(r"([A-Za-z0][A-Za-z0 .]+?)[\s,-]+([1-9]\d{5})\.?",
                                         b["text"].strip())
                        if m:
                            city = m.group(1).upper().replace("0", "O")
                            faint[-1][(city, m.group(2))] = b
                        continue
                    lines.append(b)
                    cut = cut or (lo > 0 and b["left"] - lo < 12) or (
                        hi < image.shape[1] and hi - b["right"] < 12)
                return lines, cut

            faint = []
            for scale in (2, 4):
                lines, cut = skipped(0.25 * width, scale)
                if cut:
                    lines, cut = skipped(1.5 * width, scale)
                if lines and not cut:
                    added.extend(lines)
                    break
            else:
                # A faint city line counts only when every look that saw one
                # read the very same city and PIN, at least twice, and the PIN
                # lies in the state of the seller's own GSTIN.
                seen = [f for f in faint if f]
                zone = seller_zone(block)
                if (len(seen) >= 2 and zone and all(f.keys() == seen[0].keys() for f in seen)
                        and len(seen[0]) == 1):
                    (city, pin), b = next(iter(seen[-1].items()))
                    if pin[0] in zone:
                        added.append(dict(b, text=f"{city} - {pin}"))
        boxes.extend(added)

        block += added
        zone = seller_zone(block)
        for b in block:
            # "17910th": a house number run into the street's ordinal.
            if re.search(r"(?i)\d{3,}(?:st|nd|rd|th)\b", b["text"]):
                text, conf = self._ocr_crop(image, b["left"] - 6, b["top"] - 6,
                                            b["right"] + 6, b["bottom"] + 6, 2, det=False)
                plain = [re.sub(r"\W", "", t).lower() for t in (text, b["text"])]
                if conf >= 0.85 and plain[0] == plain[1]:
                    b["text"] = text.strip()
            # A PIN code outside the seller's own state (by its GSTIN).
            pin = re.search(r"(?<!\d)[1-9]\d{5}(?!\d)", b["text"])
            if zone and pin and pin.group()[0] not in zone:
                again = self._zoom_crop_reread(image, b)
                new = again and re.search(r"(?<!\d)[1-9]\d{5}(?!\d)", again["text"])
                if new and new.group()[0] in zone and new.group()[1:] == pin.group()[1:]:
                    b["text"] = b["text"].replace(pin.group(), new.group())

    # Single-value fields reprinted identically across a multi-page
    # invoice already get a correction chance from _resolve_consensus_value
    # (another page's own reading outvotes a misread one) - but a
    # SINGLE-page invoice has no second reading to vote against at all, so
    # a confidently-WRONG character swap (e.g. "8" read in place of "B" at
    # 0.957 confidence - well above the low-confidence retry's own 0.75
    # floor, so that mechanism never even looks at it) sails through
    # unexamined. These fields matter enough (they identify the invoice
    # itself, or the vendor) to warrant a zoom-in second look UNCONDITIONALLY,
    # not just when the model already doubts itself - confirmed effective
    # directly: a forced zoom-in re-read of that exact Sureworks box, bypassing
    # the confidence gate entirely, read "SW26-27B04780" at 0.9636 confidence,
    # higher than the original misread's own 0.957.
    _ZOOM_RETRY_FIELD_NAMES = (
        "Invoice No.", "Seller Name", "Buyer Name", "Consignee Name",
    )

    # A GST No.: state code, PAN (5 letters, 4 digits, 1 letter), entity
    # number, "Z", check character.
    _GSTIN_RE = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]")
    # What each look-alike really is where the GST No. layout wants a digit
    # or a letter (checked by the GST check character before use).
    _AS_DIGIT = str.maketrans("OQDILSBZG", "001115826")
    _AS_LETTER = str.maketrans("01582", "OISBZ")

    @classmethod
    def _gstins_in(cls, text, fix_look_alikes=False):
        """Valid GST Nos. (check character right) in `text`. With
        fix_look_alikes, a look-alike in a digit place is read as the digit
        and in a letter place as the letter ("33AABFl4973R1ZT")."""
        raw = re.sub(r"[^A-Z0-9]", "", str(text or "").upper()).replace("GSTIN", "").replace("UIN", "")
        found = set()
        for i in range(0, max(0, len(raw) - 14)):
            piece = raw[i:i + 15]
            if fix_look_alikes:
                chars = list(piece)
                for j in (0, 1, 7, 8, 9, 10):
                    chars[j] = chars[j].translate(cls._AS_DIGIT)
                for j in (2, 3, 4, 5, 6, 11):
                    chars[j] = chars[j].translate(cls._AS_LETTER)
                if chars[13] == "2":
                    chars[13] = "Z"
                piece = "".join(chars)
            if cls._GSTIN_RE.fullmatch(piece) and anchor_extract._gstin_checksum_ok(piece):
                found.add(piece)
        return found

    def _reread_vendor_gstin(self, image, boxes, fields):
        """Scanned page whose vendor GST No. was not read, or read wrong (its
        check character fails): re-read the vendor's address block - the
        vendor name and the lines under it - enlarged. A faint GST line can
        be missed entirely by the page read (Ideal Systems 253: the line
        between "COIMBATORE - 641045." and "State Name" was never found).
        Taken only when exactly one GST No. with a right check character
        turns up there that is not one printed elsewhere on the page (our
        own, in the Ship-to / Bill-to blocks). Otherwise the field is left
        as it was, and the bill goes to Unsupported (see proof.unproven).
        Never copies a value from anywhere else."""
        if image is None or not boxes:
            return fields
        current = re.sub(r"[^A-Z0-9]", "", str(fields.get("Seller GSTIN/UIN") or "").upper())
        if current and anchor_extract._gstin_checksum_ok(current):
            return fields
        name = str(fields.get("Seller Name") or "").strip()
        anchor = next((b for b in boxes if b["text"].strip() == name), None) if name else None
        if anchor is None:
            return fields
        line_h = max(10.0, anchor["bottom"] - anchor["top"])
        block, last = [anchor], anchor
        for b in sorted(boxes, key=lambda b: b["top"]):
            if b["top"] <= last["top"] or abs(b["left"] - anchor["left"]) > 2 * line_h:
                continue
            if b["top"] - last["bottom"] > 2.5 * line_h:
                break
            block.append(b)
            last = b
        left = anchor["left"] - line_h
        right = max(b["right"] for b in block) + 4 * line_h
        top = anchor["top"] - 0.3 * line_h
        bottom = last["bottom"] + 2 * line_h
        inside = lambda b: left <= b["left"] and b["right"] <= right and top <= b["top"] and b["bottom"] <= bottom  # noqa: E731
        elsewhere = set()
        for b in boxes:
            if not inside(b):
                elsewhere |= self._gstins_in(b["text"])
        # Several looks at the same block: enlarged 2x and 3x, as printed and
        # with the ink thickened (a faint loop of a 9 read as 0 - Ideal
        # Systems 480). A GST No. is taken only when every look that yields
        # one with a right check character yields the same one.
        dark = cv2.erode(image, np.ones((2, 2), np.uint8))
        found = set()
        for picture, scale in ((image, 2), (image, 3), (dark, 2), (dark, 3)):
            reread = " ".join(b["text"] for b in self._ocr_crop(picture, left, top, right, bottom, scale, det=True) or [])
            found |= (self._gstins_in(reread) or self._gstins_in(reread, fix_look_alikes=True)) - elsewhere
            if len(found) > 1:
                return fields
        if len(found) == 1:
            fields["Seller GSTIN/UIN"] = found.pop()
        return fields

    # Mandatory header fields and the printed caption each is found by
    # (None: found by its place on the page - the letterhead - not a caption).
    # The vendor GST has its own zoomed look (_reread_vendor_gstin).
    _MANDATORY_CAPTIONS = (
        (("Invoice No.",), re.compile(r"(?i)\b(invoice|inv|bill|tax\s*invoice)\s*\.?\s*(no|num|number|#)")),
        (("Dated",), re.compile(r"(?i)\bdate")),
        (("Seller Name",), None),
        (("Seller Address",), None),
        (("Consignee Name", "Buyer Name"),
         re.compile(r"(?i)consignee|ship\s*to|shipped\s*to|deliver|buyer|bill\s*to|billed\s*to")),
    )

    @classmethod
    def _blank_mandatory(cls, fields, header_rows=()):
        """Mandatory header fields left blank because their line was never
        read: the caption is missing from the page read (or, for the
        letterhead, the value itself is). A caption that WAS read with a
        blank or misread value is left to the other checks (vendor rules,
        checksum, PIN completion, Poor PDF) - re-reading would not help.
        Sample: {"Invoice No.": ""} with no "Invoice No." caption read -> ["Invoice No."]"""
        text = " ".join(str(b.get("text") or "") for row in header_rows for b in row)
        blank = []
        for names, caption in cls._MANDATORY_CAPTIONS:
            if any(str(fields.get(n) or "").strip() for n in names):
                continue
            if caption is None or not caption.search(text):
                blank.append(names[0])
        return blank

    def _missed_header_boxes(self, image, boxes, header_bottom):
        """Text in the header area (page top down to `header_bottom`) that
        the page read missed: the area is read again enlarged, in two
        overlapping halves, and only text where the page read found nothing
        is kept. A box counts as proven only when read with high confidence,
        the same rule as every other box of a single reading."""
        h, w = image.shape[:2]
        bottom = min(h, header_bottom + 20)
        found = []
        for left, right in ((0, int(w * 0.58)), (int(w * 0.42), w)):
            found += self._ocr_crop(image, left, 0, right, bottom, 1.6, det=True) or []

        def overlaps(a, b):
            ix = min(a["right"], b["right"]) - max(a["left"], b["left"])
            iy = min(a["bottom"], b["bottom"]) - max(a["top"], b["top"])
            if ix <= 0 or iy <= 0:
                return False
            return ix * iy > 0.3 * min((a["right"] - a["left"]) * (a["bottom"] - a["top"]),
                                       (b["right"] - b["left"]) * (b["bottom"] - b["top"]))

        print_ink = sorted(o["ink"] for o in boxes if o.get("ink") is not None and o.get("confidence", 0) >= 0.95)
        usual = print_ink[len(print_ink) // 2] if print_ink else 0
        missed = []
        for b in found:
            if not str(b.get("text") or "").strip():
                continue
            if any(overlaps(b, o) for o in boxes) or any(overlaps(b, m) for m in missed):
                continue
            b["text"] = _fix_look_alikes(b["text"])
            b["second"] = b["text"] if float(b.get("confidence") or 0) >= ONE_READING_CONFIDENCE else ""
            b["second_confidence"] = b.get("confidence")
            b["proven"] = bool(reading_key(b["second"]))
            # Pen ink, by the same rule as the page read (see _second_look):
            # a handwritten note found now is never taken as print.
            b["ink"] = _ink_colour(image, b)
            b["handwritten"] = b["ink"] >= max(45, usual + 25) and (
                not b["proven"] or float(b.get("confidence") or 0) < 0.93)
            missed.append(b)
        return missed

    def _zoom_retry_single_value_fields(self, image, boxes, fields):
        """For each of _ZOOM_RETRY_FIELD_NAMES present in `fields`, find the
        ONE page box whose own text exactly equals that field's extracted
        value (multi-word fields spread across several boxes are skipped -
        safely ambiguous to recombine, not worth the risk) and re-read it
        unconditionally (see this class's own comment above for why
        confidence alone isn't a reliable enough gate for these specific
        fields). When the zoomed re-read disagrees with the original, the
        SAME character-by-character consensus _resolve_consensus_value
        already uses for cross-page votes decides the field's final value
        between the two readings. Returns `fields` with any corrections
        applied in place; a field with no exact single-box match, or whose
        zoomed re-read doesn't actually differ, costs nothing beyond that
        one lookup. A born-digital page has no `image` to crop from (its
        text comes straight off the PDF's own text layer, not a rasterised
        page) - and no reason to need this anyway, since that text is
        already exact - so this is a no-op there."""
        if image is None or not boxes:
            return fields
        by_text = {}
        for b in boxes:
            by_text.setdefault(b["text"], []).append(b)
        for name in self._ZOOM_RETRY_FIELD_NAMES:
            value = (fields.get(name) or "").strip()
            if not value:
                continue
            matches = by_text.get(value)
            if not matches or len(matches) != 1:
                continue
            original_box = matches[0]
            retry_box = self._zoom_crop_reread(image, original_box)
            # A straight confidence comparison, not _resolve_consensus_value's
            # character-vote - that one only makes sense across several
            # independent readings with no confidence to compare (the
            # cross-page case), and would otherwise keep the ORIGINAL
            # reading on an exact tie (e.g. one differing character, 1
            # vote each) purely because it happened to be listed first -
            # exactly backwards here, where the zoomed-in re-read (a
            # deliberately closer look, not just another equal vote) is
            # the one actually worth trusting when it disagrees.
            #
            # Length-preserving only: the real failure mode this guards
            # against is a single CHARACTER SWAP (e.g. "8" misread for
            # "B"), where a closer look at the same glyph is trustworthy.
            # A re-read that instead drops or adds a character is a
            # different, segmentation-level mistake a 3x-upscaled crop is
            # prone to - and accepting one cost a real multi-page file its
            # correct grouping (a dropped character broke the cross-page
            # invoice-number match despite scoring higher confidence).
            if (
                retry_box is not None
                and retry_box["text"] != value
                and len(retry_box["text"]) == len(value)
                and retry_box["confidence"] > original_box.get("confidence", 0)
            ):
                fields[name] = retry_box["text"]
        return fields

    def process_page(
        self,
        page_no,
        image,
        boxes=None
    ):

        start = time.perf_counter()

        try:

            # -----------------------------------------
            # OCR (skipped when caller supplies boxes from the PDF text
            # layer — the born-digital fast path). Everything downstream is
            # identical, so a text-layer page and an OCR'd page are processed
            # the exact same way.
            # -----------------------------------------

            if boxes is None:
                # The OCR call blocks for seconds with no way to see inside
                # it - creep this page's progress forward while it runs (an
                # ease-out curve that never reaches the next milestone) so
                # the file's bar keeps moving instead of freezing.
                creeping = threading.Event()

                def _creep():
                    began = time.perf_counter()
                    while not creeping.wait(0.4):
                        self._report(
                            0.05 + 0.45 * (1 - 2.718281828 ** (-(time.perf_counter() - began) / 8.0))
                        )

                if self._progress_cb is not None:
                    threading.Thread(target=_creep, daemon=True).start()
                try:
                    with OCREngine._ocr_lock:
                        OCREngine.initialize()
                        result = OCREngine._ocr.ocr(
                            image,
                            det=True,
                            rec=True,
                            cls=True
                        )
                finally:
                    creeping.set()

                boxes = self.normalize_result(
                    result
                )

                boxes = self._retry_low_confidence_boxes(image, boxes)
                _split_handwriting_off_amounts(boxes)
                if image is not None:
                    self._reread_letterhead(image, boxes)
                    self._second_look(image, boxes)
                    _fix_bar_read_as_one(image, boxes)
                    _fix_letter_o_read_as_zero(image, boxes)

            self._report(0.55)      # text/OCR boxes in hand


            # -----------------------------------------
            # No OCR Found
            # -----------------------------------------

            if not boxes:

                elapsed = round(
                    time.perf_counter() - start,
                    2
                )

                return {

                    "PageNo": page_no,

                    "Text": "",

                    "Boxes": [],

                    "Rows": [],

                    "Header": {
                        "Rows": [],
                        "Fields": {}
                    },

                    "Table": {
                        "Rows": [],
                        "Columns": {},
                        "Items": []
                    },

                    "Footer": {
                        "Rows": []
                    },

                    "Statistics": {

                        "TotalLines": 0,

                        "TotalWords": 0,

                        "Elapsed": elapsed
                    }
                }



            # -----------------------------------------
            # Sort Boxes
            # -----------------------------------------

            boxes.sort(

                key=lambda b: (

                    round(
                        b["center_y"] / 15
                    ),

                    b["x"]

                )

            )


            # -----------------------------------------
            # Group Rows
            # -----------------------------------------

            rows = self.group_rows(
                boxes
            )
            rows = self.merge_table_header_rows(rows)
            rows = _without_handwriting(rows)
            self._report(0.7)       # rows grouped

            # -----------------------------------------
            # Detect Table
            # -----------------------------------------

            table_start, table_end = self.find_table(
                rows
            )


            if table_start == -1:


                header_rows = rows

                table_rows = []

                footer_rows = []


            else:


                header_rows = rows[
                    :table_start
                ]

                # Only the item-table body can contain a serial number
                # glued straight onto its description ("1Adaptor") - a
                # header/footer metadata row that merely happens to look
                # like "<digits> <Capitalized word>" (e.g. "1424 Dated:",
                # an invoice no. immediately followed by the next label)
                # would otherwise be mis-split too, landing a fake
                # description box at the table's hardcoded DESCRIPTION_START
                # x - which then gets misread as a LEFT-column word and can
                # wrongly claim/consume the whole header row it came from.
                table_rows = self.split_serial_description(
                    rows[table_start:table_end]
                )


                footer_rows = rows[
                    table_end:
                ]



            # -----------------------------------------
            # Detect Table Columns
            # -----------------------------------------

            columns = {}


            if table_rows:


                columns = self.detect_table_columns(
                    table_rows
                )



            # -----------------------------------------
            # Dynamic Header Extraction
            # -----------------------------------------

            page_width = max(
                (b["right"] for b in boxes),
                default=0
            )

            # Anchor-based extraction: reads each layout by its labels
            # (right-of / below the anchor), so it handles both the
            # colon/right-value and the value-below grid formats.
            header_fields = anchor_extract.extract(
                header_rows,
                footer_rows,
                page_width
            )
            header_fields = self._zoom_retry_single_value_fields(
                image, boxes, header_fields
            )
            header_fields = self._reread_vendor_gstin(image, boxes, header_fields)

            # A mandatory header field blank because its caption was never
            # read: the page read missed that line altogether (a faint line
            # squeezed between two others). Re-read the header area enlarged,
            # add only what the first read missed, and read the fields again.
            if image is not None and header_rows and self._blank_mandatory(header_fields, header_rows):
                header_bottom = max(b["bottom"] for row in header_rows for b in row)
                missed = self._missed_header_boxes(image, boxes, header_bottom)
                if missed:
                    boxes = boxes + missed
                    boxes.sort(key=lambda b: (round(b["center_y"] / 15), b["x"]))
                    rows = self.group_rows(boxes)
                    rows = self.merge_table_header_rows(rows)
                    rows = _without_handwriting(rows)
                    table_start, table_end = self.find_table(rows)
                    if table_start == -1:
                        header_rows, table_rows, footer_rows = rows, [], []
                    else:
                        header_rows = rows[:table_start]
                        table_rows = self.split_serial_description(rows[table_start:table_end])
                        footer_rows = rows[table_end:]
                    columns = self.detect_table_columns(table_rows) if table_rows else {}
                    page_width = max((b["right"] for b in boxes), default=0)
                    header_fields = anchor_extract.extract(header_rows, footer_rows, page_width)
                    header_fields = self._zoom_retry_single_value_fields(image, boxes, header_fields)
                    header_fields = self._reread_vendor_gstin(image, boxes, header_fields)
            self._report(0.85)      # header fields read



            # -----------------------------------------
            # Items
            # -----------------------------------------

            items = []


            if table_rows:

                print("\n========== TABLE ROWS ==========")

                for r in table_rows:

                    print(
                        " | ".join(
                            w["text"]
                            for w in r
                        )
                    )

                print("==============================")
                # Clean OCR table rows first

                raw_table_rows = table_rows

                table_rows = self.clean_table_rows(
                    table_rows
                )


                items = self.extract_items(

                    table_rows,

                    columns,

                    raw_table_rows=raw_table_rows

                )
                _join_wrapped_hsn(items, table_rows)
                if image is not None:
                    self._reread_skipped_hsn(image, items, table_rows, boxes)

            if not items:

                fallback_items = self._extract_repeated_total_item(rows)

                if fallback_items:

                    items = fallback_items


            # -----------------------------------------
            # Tax / HSN Summary
            # -----------------------------------------

            tax_summary = self.extract_tax_summary(
                footer_rows,
                page_width
            )
            self._report(0.95)      # items + tax summary read


            # -----------------------------------------
            # Visual Text
            # -----------------------------------------

            page_text = self.create_ordered_text(
                rows
            )



            # -----------------------------------------
            # Statistics
            # -----------------------------------------

            elapsed = round(

                time.perf_counter() - start,

                2

            )


            print()

            print("=" * 70)

            print(f"PAGE : {page_no}")

            print("=" * 70)

            print(f"OCR Time     : {elapsed} sec")

            print(f"Words        : {len(boxes)}")

            print(f"Rows         : {len(rows)}")

            print(f"Header Rows  : {len(header_rows)}")

            print(f"Table Rows   : {len(table_rows)}")

            print(f"Footer Rows  : {len(footer_rows)}")

            print(f"Items        : {len(items)}")

            print("=" * 70)



            # -----------------------------------------
            # Return
            # -----------------------------------------

            return {

                "PageNo": page_no,

                "Text": page_text,

                "Boxes": boxes,

                "Rows": rows,


                "Header": {

                    "Rows": header_rows,

                    "Fields": header_fields

                },


                "Table": {

                    "Rows": table_rows,

                    "Columns": columns,

                    "Items": items

                },


                "TaxSummary": tax_summary,


                "Footer": {

                    "Rows": footer_rows

                },


                "Statistics": {

                    "TotalLines": len(rows),

                    "TotalWords": len(boxes),

                    "Elapsed": elapsed

                }

            }


        except Exception:


            traceback.print_exc()


            elapsed = round(

                time.perf_counter() - start,

                2

            )


            return {

                "PageNo": page_no,

                "Error": traceback.format_exc(),

                "Text": "",

                "Boxes": [],

                "Rows": [],

                "Header": {

                    "Rows": [],

                    "Fields": {}

                },

                "Table": {

                    "Rows": [],

                    "Columns": {},

                    "Items": []

                },

                "Footer": {

                    "Rows": []

                },

                "Statistics": {

                    "TotalLines": 0,

                    "TotalWords": 0,

                    "Elapsed": elapsed

                }

            }
    def group_rows(
        self,
        boxes
    ):

        if not boxes:
            return []

        # -----------------------------------------
        # Calculate Dynamic Line Height
        # -----------------------------------------

        avg_height = sum(
            box["height"]
            for box in boxes
        ) / len(boxes)

        line_threshold = max(
            10,
            avg_height * 0.70
        )

        # -----------------------------------------
        # Sort Top -> Bottom
        # -----------------------------------------

        boxes.sort(

            key=lambda x: (

                x["center_y"],

                x["x"]

            )

        )

        rows = []

        current_row = []

        current_y = None

        # -----------------------------------------
        # Group Words
        # -----------------------------------------

        for box in boxes:

            if current_y is None:

                current_y = box["center_y"]

                current_row.append(
                    box
                )

                continue

            # Two boxes on the same physical line occupy distinct
            # (non-overlapping) x-ranges - that's what "side by side"
            # means. If the incoming box's x-range substantially overlaps
            # a box already in this row, they can't really be neighbours
            # on one line; they're stacked lines (e.g. a tightly-leaded
            # company-name/address letterhead) whose centers happened to
            # land within line_threshold of each other. Split them into
            # separate rows instead of concatenating unrelated lines.
            stacked = any(
                min(box["right"], other["right"]) - max(box["x"], other["x"])
                > 0.5 * min(box["width"], other["width"])
                for other in current_row
            )

            if (not stacked) and abs(

                box["center_y"]

                -

                current_y

            ) <= line_threshold:

                current_row.append(
                    box
                )

            else:

                current_row.sort(

                    key=lambda x: x["x"]

                )

                rows.append(
                    current_row
                )

                current_row = [
                    box
                ]

                current_y = box["center_y"]

        # -----------------------------------------
        # Last Row
        # -----------------------------------------

        if current_row:

            current_row.sort(

                key=lambda x: x["x"]

            )

            rows.append(
                current_row
            )

        return rows
            
    def create_ordered_text(self, rows):
        """
        Create readable OCR text with better invoice table alignment.
        """

        if not rows:
            return ""

        all_words = [w for row in rows for w in row]

        if not all_words:
            return ""

        page_width = max(w["right"] for w in all_words)

        TOTAL_CHARS = 170
        scale = TOTAL_CHARS / page_width

        output = []

        for row in rows:

            row.sort(key=lambda x: x["x"])

            chars = [" "] * TOTAL_CHARS

            last_position = 0

            for word in row:

                text = word["text"].strip()

                if not text:
                    continue

                # -------------------------
                # Place every word at its true horizontal
                # position so columns line up with the actual
                # invoice layout (headers and values alike).
                # -------------------------

                pos = int(word["x"] * scale)

                pos = max(0, min(pos, TOTAL_CHARS - 1))

                # Avoid overlap only by one character
                if pos <= last_position:
                    pos = last_position + 1

                for i, ch in enumerate(text):

                    index = pos + i

                    if index >= TOTAL_CHARS:
                        break

                    chars[index] = ch

                last_position = pos + len(text)

            line = "".join(chars).rstrip()

            if line.strip():
                output.append(line)

        return "\n".join(output)
    def _page_inputs(self, pdf_path):
        """Per-page (boxes, image, is_broken_font) inputs. For a born-digital
        PDF page the text layer supplies boxes (image=None, no OCR);
        scanned pages and image files return (None, image, False) and are
        OCR'd as before. A page whose text layer exists but is undecodable
        gibberish (see _pdf_text_boxes) also returns (None, image, True) -
        still OCR'd, but flagged so read_pdf never mistakes it for an
        actual scan/photocopy."""
        ext = os.path.splitext(pdf_path)[1].lower()

        if ext == ".pdf" and fitz is not None:
            inputs = []
            try:
                doc = fitz.open(pdf_path)
            except Exception:  # noqa: BLE001 - unreadable -> OCR everything
                doc = None
            if doc is not None:
                try:
                    for page in doc:
                        boxes, is_broken_font = self._pdf_text_boxes(page)
                        if boxes:
                            # A genuinely born-digital page can still have
                            # its own letterhead pasted in as a picture (see
                            # _header_image_boxes) rather than real text -
                            # merge in whatever that crop's own OCR finds,
                            # ahead of the real text rows, so it flows into
                            # Seller Name/Address detection exactly like an
                            # ordinary letterhead's first lines would.
                            header = self._header_image_boxes(page, boxes)
                            self._letterhead_image = self._letterhead_image or bool(header)
                            boxes = header + boxes
                            inputs.append((boxes, None, False))   # fast path
                        elif not is_broken_font and not page.get_images(full=True):
                            # A scan/photocopy always carries its content as
                            # a pasted raster image - a page with no
                            # embedded image at all can never be one, no
                            # matter how little text it has (e.g. a
                            # near-blank trailing/signature page below
                            # _pdf_text_boxes's word/char floor). Treat it
                            # as the empty-but-genuine born-digital page it
                            # is, rather than rasterising/OCR'ing a page
                            # with nothing to OCR and misflagging the WHOLE
                            # document as scanned (see read_pdf's
                            # IsScanned), which can wrongly reject every
                            # page under a template that disallows scans.
                            inputs.append(([], None, False))
                        else:
                            inputs.append((
                                None, self._render_pdf_page(pdf_path, page.number + 1),
                                is_broken_font,
                            ))
                finally:
                    doc.close()
                return inputs

        # Non-PDF image files (or fitz unavailable): OCR every rasterised page.
        return [(None, img, False) for img in self.file_to_images(pdf_path)]

    def read_pdf(
        self,
        pdf_path,
        allow_scanned=False,
        progress=None,
    ):
        """Extract every invoice in a document. `progress`, when given, is
        called with a 0..1 fraction as the work advances (loading, each page's
        OCR/parse stages, merging) so a caller can show a live per-file bar.
        Sample: OCREngine().read_pdf('a.pdf', progress=lambda f: print(f))"""

        self._progress_cb = progress
        self._page_span = (0.0, 1.0)
        self.page_pos = None
        if progress:
            progress(0.02)

        self._letterhead_image = False
        page_inputs = self._page_inputs(pdf_path)
        self.page_pos = (0, len(page_inputs))
        if progress:
            progress(0.15)

        # By default this only processes born-digital PDFs (a real embedded
        # text layer). A page with no text layer (image is not None) had to
        # be rasterised for OCR, which means the source is a scan or a
        # photocopy (or a handheld photo) rather than an original digital
        # document — reject the whole file rather than OCR-extracting from
        # it, so it gets moved to UNSUPPORTED upstream instead of silently
        # producing lower-confidence data.
        #
        # `allow_scanned=True` (config_store's per-type "allow_scanned_pdfs_
        # part"/"_service" toggles - see processor.py) skips that rejection:
        # `boxes` stays None for a rasterised page, so
        # process_page's own OCR path below runs PaddleOCR on it exactly
        # the way an image file (.png/.jpg) already always has. A genuine
        # handheld photo is still rejected either way - OCR quality on an
        # actual photo (as opposed to a flat scan/photocopy) is unreliable
        # regardless of this setting.
        #
        # A broken-font page (real text layer, undecodable encoding - see
        # _pdf_text_boxes) is excluded from every check below: it's an
        # original born-digital PDF, never a scan/photocopy/photo, so none
        # of these rejections (or the allow_scanned toggle) ever apply to
        # it - it always falls through to OCR on its own rendered page.
        rasterised = [image for _boxes, image, is_broken_font in page_inputs
                      if image is not None and not is_broken_font]
        if rasterised:
            if not allow_scanned:
                raise ValueError(
                    "Scanned PDF not allowed - upload the original PDF."
                )
            photo_count = sum(1 for image in rasterised if _looks_like_photo_page(image))
            if photo_count * 2 > len(rasterised):
                raise ValueError(
                    "Document looks like a handheld photo, not a clean scan "
                    "(uneven lighting/background or non-paper aspect ratio) — "
                    "unsupported."
                )
            blurry_count = sum(1 for image in rasterised if _looks_like_blurry_page(image))
            if blurry_count * 2 > len(rasterised):
                raise ValueError(
                    "Scan is not clear. Please scan the invoice again and "
                    "upload it."
                )

        if progress:
            progress(0.25)          # loaded + validated; pages next

        result = {

            "FileName": pdf_path,

            "TotalPages": len(page_inputs),

            "Pages": [],

            "Text": "",

            "Fields": {},

            "Items": [],

            "TaxSummary": [],

            # True when at least one page had no embedded text layer and
            # had to be OCR'd (allow_scanned let it through instead of
            # being rejected above) - processor.py uses this to avoid
            # treating a missing PDF-sourced field as "the template needs
            # training" the way it would for a born-digital page: a
            # scanned page's OCR misreading one document's own numbers is
            # image-quality noise on that document, not a template gap
            # retraining could ever fix.
            "IsScanned": bool(rasterised),

        }


        # -----------------------------------------
        # Process Pages, grouped by invoice identity
        # -----------------------------------------
        # Most PDFs contain exactly one invoice, across one or more pages
        # (duplicate copies are skipped below; genuine continuation pages
        # have no header of their own and stay in the current group). Some
        # PDFs concatenate two or more DISTINCT invoices as consecutive
        # pages instead (e.g. a batch of service call reports saved as one
        # file). A new group starts whenever a page declares its OWN
        # "Invoice No." and it CLEARLY differs from the current group's — a
        # page with no Invoice No. of its own never triggers a split, so
        # ordinary multi-page single invoices are unaffected. "Clearly"
        # (see _invoice_no_differs) rather than a bare string inequality:
        # the same physical invoice number can OCR slightly differently
        # page to page on a poor scan (e.g. "26|1TN1L2501832" on page 1,
        # "26I1TN1L2501832" on page 2 - one stray "|"/"I" swap), which
        # would otherwise fragment one genuine multi-page invoice into
        # several phantom ones.
        groups = []

        def _new_group():
            # "pages": pages whose content this invoice uses; "attach": every
            # page that belongs in this invoice's own PDF (its pages plus its
            # duplicate copies, e-Way Bill and wrapper pages) - used only
            # when a file holds more than one invoice (processor.py splits
            # it into one PDF per invoice).
            return {"text": [], "fields": [], "items": [], "tax": [], "invoice_no": "",
                     "invoice_no_votes": [], "page_start": None, "page_end": None,
                     "pages": [], "attach": []}

        for page_no, (boxes, image, _is_broken_font) in enumerate(
            page_inputs,
            start=1
        ):


            self.page_pos = (page_no, len(page_inputs))
            # This page's slice of the 0.25 .. 0.97 stretch of the bar.
            self._page_span = (
                0.25 + 0.72 * (page_no - 1) / len(page_inputs),
                0.25 + 0.72 * page_no / len(page_inputs),
            )

            page = self.process_page(
                page_no,
                image,
                boxes=boxes
            )


            result["Pages"].append(
                page
            )


            # -------------------------------------
            # Skip duplicate copy pages
            # -------------------------------------
            # Many invoices print the SAME invoice several times — "ORIGINAL
            # FOR RECIPIENT", "DUPLICATE FOR TRANSPORTER", "TRIPLICATE FOR
            # SUPPLIER" — each its OWN separate page. Only the first
            # (original) copy should contribute its fields / items / tax;
            # otherwise the line items are duplicated.
            #
            # Some vendor templates (e.g. Sogo Computers) instead print all
            # three markers together as column headers on a single page
            # meant to be cut into 3 physical copies - there is no separate
            # "original" page elsewhere to prefer here. Without the
            # "original" exclusion below, that one real page gets skipped
            # as if it were a duplicate, leaving the whole invoice with no
            # fields/items/text at all (format detection then fails with no
            # seller GSTIN to key off).
            #
            # Same gap when only a "DUPLICATE FOR TRANSPORTER"-style copy
            # was ever actually uploaded at all (the accounts team only
            # received that one page, not the vendor's own "Original for
            # Recipient" page) - `bool(groups)` guards this exactly like
            # the e-way bill fold-in just below: only skipped once an
            # earlier page has ALREADY opened a group (so this one really
            # is a redundant extra copy of data already captured); with
            # nothing preceding it, it's processed as an ordinary page
            # instead; same reasoning either way - never discard the only
            # real data this file has.
            page_text = page.get("Text", "") or ""
            if (
                bool(groups)
                and re.search(
                    r"(duplicate|triplicate|quadruplicate)\s+(for|copy)"
                    r"|transporter'?s?\s+copy|extra\s+copy",
                    page_text,
                    re.IGNORECASE,
                )
                and not re.search(r"original\s+(for|copy)", page_text, re.IGNORECASE)
            ):
                # Still no data from it - but it belongs in its own
                # invoice's PDF: the group with the same invoice no.,
                # else the current one.
                copy_no = ((page.get("Header") or {}).get("Fields", {}) or {}).get("Invoice No.") or ""
                copy_no = copy_no.strip()
                owner = next((g for g in groups if copy_no and g["invoice_no"]
                              and not _invoice_no_differs(copy_no, g["invoice_no"])), groups[-1])
                owner["attach"].append(page_no)
                continue

            page_fields = (page.get("Header") or {}).get("Fields", {}) or {}
            page_invoice_no = (page_fields.get("Invoice No.") or "").strip()

            # A standalone E-way Bill copy (see _is_eway_bill_page) is a
            # transport document for whichever invoice precedes it, never a
            # second invoice of its own - fold it into the current group
            # (page_end below, so PDF view/download still spans it) instead
            # of letting its own differing "Invoice No." (or lack of one)
            # start a phantom new group, and contribute none of its own
            # text/fields/items/tax to that group's extracted data. Only
            # applies once a real invoice has actually opened a group; an
            # e-way bill page with nothing preceding it has nothing to
            # attach to, so it's processed as an ordinary page instead.
            is_eway_bill_page = bool(groups) and _is_eway_bill_page(page_text)

            # A postpaid-statement bundle's own cover/history/detail pages
            # (see _is_text_only_page/_is_pure_wrapper_page) - never the
            # real invoice, just a wrapper/trailer around it. Folded into
            # the SAME group as the e-way bill page is (page_end still
            # spans it, so the PDF viewer/download still shows the WHOLE
            # uploaded file, not just its one real invoice page) - only
            # its own fields/items are skipped below (and the pure-
            # wrapper page's text too). A file uploaded with ONLY the real
            # invoice page (or that page plus one wrapper page) has no
            # page matching either of these at all, so it's unaffected -
            # content-keyed, not a hardcoded page position.
            is_text_only_page = _is_text_only_page(page_text)
            is_pure_wrapper_page = _is_pure_wrapper_page(page_text)
            is_any_wrapper_page = is_text_only_page or is_pure_wrapper_page

            if not groups:
                groups.append(_new_group())
            elif (not is_eway_bill_page and not is_any_wrapper_page and page_invoice_no
                    and groups[-1]["invoice_no"]
                    and _invoice_no_differs(page_invoice_no, groups[-1]["invoice_no"])):
                groups.append(_new_group())

            group = groups[-1]
            if group["page_start"] is None:
                group["page_start"] = page_no
            group["page_end"] = page_no
            group["attach"].append(page_no)

            if is_eway_bill_page or is_pure_wrapper_page:
                continue
            group["pages"].append(page_no)

            if is_text_only_page:
                # Its own Fields/Items are never trustworthy (see note
                # above) - but its raw text still goes into the group (the
                # ONLY path below it reaches), for telecom_statement.py to
                # later find its own one real fact in.
                if page.get("Text"):
                    group["text"].append(page["Text"])
                continue

            if page_invoice_no and _plausible_invoice_no(page_invoice_no):
                # Kept immediately for the SYNCHRONOUS "does this NEXT page
                # open a new group" comparison just above, which needs
                # some representative value before every page is even
                # seen yet - the group's own FINAL invoice_no is resolved
                # from every page's vote (see _resolve_consensus_value)
                # once the whole file has been read, below. A reading with
                # no real alphanumeric content (see _plausible_invoice_no)
                # is never trusted here at all - letting it seed the
                # group's invoice_no would wrongly flag the NEXT page's
                # genuine reading as "differs" and split one real invoice
                # into phantom ones.
                if not group["invoice_no"]:
                    group["invoice_no"] = page_invoice_no
                group["invoice_no_votes"].append(page_invoice_no)


            # -------------------------------------
            # Collect OCR Text
            # -------------------------------------

            if page.get("Text"):

                group["text"].append(
                    page["Text"]
                )



            # -------------------------------------
            # Collect Header Fields
            # -------------------------------------

            if page_fields:

                group["fields"].append(
                    page_fields
                )



            # -------------------------------------
            # Collect Items
            # -------------------------------------

            if page.get("Table"):


                items = page["Table"].get(
                    "Items",
                    []
                )


                if items:

                    group["items"].extend(
                        items
                    )



            # -------------------------------------
            # Collect Tax Summary
            # -------------------------------------

            if page.get("TaxSummary"):

                group["tax"].extend(
                    page["TaxSummary"]
                )


        if not groups:
            groups.append(_new_group())

        for g in groups:
            g["invoice_no"] = _resolve_consensus_value(g["invoice_no_votes"])

        # Several invoices in one file only: the same invoice printed twice
        # (a second original further on) is kept once - the first copy's
        # data, with the later copy's pages added to its own PDF.
        if len(groups) > 1:
            kept = []
            for g in groups:
                same = next((k for k in kept if g["invoice_no"] and k["invoice_no"]
                             and not _invoice_no_differs(g["invoice_no"], k["invoice_no"])), None)
                if same is None:
                    kept.append(g)
                else:
                    same["attach"].extend(g["attach"])
            groups = kept

        if progress:
            progress(0.97)

        result["Invoices"] = [self._merge_group(g) for g in groups]
        if len(groups) > 1:
            # Each invoice of a multi-invoice file is judged on its own pages
            # (processor.py); a single-invoice file keeps the file-level
            # ScanNotClear below.
            for g, inv in zip(groups, result["Invoices"]):
                own = [result["Pages"][n - 1] for n in g["pages"] if 0 < n <= len(result["Pages"])]
                inv["PageList"] = list(g["pages"])
                inv["AttachPages"] = sorted(set(g["attach"]))
                inv["ScanNotClear"] = bool(rasterised) and bool(own) and _scan_not_clear({"Pages": own})
        # True when nothing was read from a picture: every character is the
        # PDF's own text, so it can be kept exactly as printed.
        text_layer = bool(page_inputs) and all(
            image is None for _boxes, image, _bad in page_inputs)
        for inv in result["Invoices"]:
            inv["TextLayer"] = text_layer
            inv["LetterheadImage"] = self._letterhead_image
            # A digital page whose font cannot be read is rendered sharp, so
            # its address lines are as reliable as printed text.
            inv["PrintedAddress"] = bool(page_inputs) and all(
                image is None or bad for _boxes, image, bad in page_inputs)

        # Acted on by processor.py for uploads only - training still needs
        # to read such a file to learn its layout.
        result["ScanNotClear"] = bool(rasterised) and _scan_not_clear(result)

        # Back-compat top-level aliases: single-invoice consumers (format
        # training/matching, anything reading Fields/Items/Text/TaxSummary
        # directly) keep working unchanged off the first invoice.
        first = result["Invoices"][0]
        result["Text"] = first["Text"]
        result["Fields"] = first["Fields"]
        result["Items"] = first["Items"]
        result["TaxSummary"] = first["TaxSummary"]

        return result

    def _merge_group(self, group):
        """Merge one invoice group's per-page text/fields/items/tax into the
        single-invoice shape the rest of the pipeline expects (same logic
        read_pdf used to apply once across the whole file)."""

        text = "\n\n".join(group["text"])

        # A party's own Name is always fully printed on the single page
        # that introduces it - never legitimately split/continued onto a
        # later page the way an address or terms block might be (see the
        # "Append multiline values" rule below, which exists for exactly
        # that legitimate case). Without this exception, an unrelated
        # later-page label that happens to read as a bare name - e.g. a
        # "Bank Details" footer's "Name : Indusand bank" line, picked up
        # by that page's own independent anchor-extraction pass via its
        # "first unclaimed line = party name" fallback (a fresh page
        # starts that pass with nothing claimed yet) - gets silently
        # concatenated onto the correct first-page value instead of being
        # ignored, corrupting the real Seller/Buyer/Consignee Name.
        #
        # "Invoice No." and "Vendor Code" are the same category of problem
        # for a different reason: a single fixed identifier, reprinted
        # identically on every page of one multi-page invoice, but OCR'd
        # SLIGHTLY differently page to page on a poor scan (the exact
        # "|"/"I" noise _invoice_no_differs already tolerates for the
        # page-grouping decision itself) - "value not in merged_fields[key]"
        # below only catches an EXACT non-match, so two such near-identical
        # readings still get wrongly concatenated into one garbled value
        # ("26|1TN1L2501832\n26I1TN1L2501832") instead of keeping just the
        # first page's own reading.
        _SINGLE_VALUE_FIELDS = {
            "Seller Name", "Buyer Name", "Consignee Name",
            "Invoice No.", "Vendor Code",
        }

        _repair_short_hsn(group["items"], group["tax"])
        _apply_invoice_hsn(group["items"], text)

        merged_fields = {}
        # Every page's own reading of a single-value field is kept as a
        # vote, not just the first page's - see _resolve_consensus_value's
        # own note (the same character-by-character reconstruction
        # _invoice_no_votes above already relies on, just applied to these
        # fields too).
        single_value_votes = {}
        for fields in group["fields"]:
            for key, value in fields.items():
                if not value:
                    continue
                if key in _SINGLE_VALUE_FIELDS:
                    single_value_votes.setdefault(key, []).append(value)
                    continue
                if key not in merged_fields:
                    merged_fields[key] = value
                elif key in ("Seller Address", "Buyer Address", "Consignee Address"):
                    # Later pages only reprint the letterhead or carry
                    # unrelated text (bank details, terms) in its place.
                    continue
                elif value not in merged_fields[key] and not _is_near_duplicate(
                    value, merged_fields[key]
                ):
                    # Append multiline values
                    merged_fields[key] += "\n" + value

        for key, votes in single_value_votes.items():
            merged_fields[key] = _resolve_consensus_value(votes)

        # "TOPRECISION TECHSERVE ...": a "TO" salutation glued to the name.
        # Only removed when the document also prints the name without it.
        buyer = re.sub(r"[\s,(]+$", "", merged_fields.get("Buyer Name") or "")
        if buyer:
            merged_fields["Buyer Name"] = buyer
            if (re.match(r"TO[A-Z]{3}", buyer)
                    and re.search(r"(?<![A-Za-z])" + re.escape(buyer[2:]), text)):
                merged_fields["Buyer Name"] = buyer[2:]

        # A multi-page invoice's own per-page party pass can misfire on ONE
        # page only (e.g. a short continuation/summary page with no textual
        # section marker, where the forced-switch retry fallback ends up
        # misclassifying the whole page as the wrong party) - that page's
        # own GSTIN reading is then a totally different, unrelated value,
        # not just an OCR-noise variant of the SAME one (unlike Invoice No./
        # Name, where _SINGLE_VALUE_FIELDS' consensus vote is the right
        # tool) - so it gets wrongly concatenated by the generic "append
        # multiline values" rule above instead. A GSTIN is never legitimately
        # shared between two different parties on one real invoice, so any
        # concatenated candidate that matches another party's own GSTIN is
        # from that misfiring page, not a second value to keep - drop it.
        # Mirrors the Seller-GSTIN-equals-Buyer's check just below, applied
        # generally to every GSTIN field instead of only Seller's.
        _GSTIN_FIELDS = ("Seller GSTIN/UIN", "Buyer GSTIN/UIN", "Consignee GSTIN/UIN")
        # "PARTY GST NO" names the customer's own number. Pages can read it
        # differently; the reading its check digit proves is the right one.
        party = {
            v for v in (anchor_extract._labelled_gstin(ln[m.start():])
                        for ln in text.splitlines()
                        for m in [re.search(r"(?i)party\W*gst", ln)] if m)
            if v and anchor_extract._gstin_checksum_ok(v)
        }
        if len(party) == 1:
            party = party.pop()
            for key in _GSTIN_FIELDS[1:]:
                value = merged_fields.get(key) or ""
                if key == "Buyer GSTIN/UIN" or (value and party not in value):
                    merged_fields[key] = party
            if party in (merged_fields.get("Seller GSTIN/UIN") or ""):
                merged_fields["Seller GSTIN/UIN"] = ""
        _raw_gstins = {k: merged_fields.get(k, "") for k in _GSTIN_FIELDS}
        for key in _GSTIN_FIELDS:
            value = _raw_gstins[key]
            if "\n" not in value:
                continue
            others = {
                _norm_gstin(v.splitlines()[0]) for k, v in _raw_gstins.items() if k != key and v
            }
            kept = [p for p in value.splitlines() if _norm_gstin(p) not in others]
            merged_fields[key] = kept[0] if kept else ""

        # Seller GSTIN fallback: the per-page anchor pass only sees the
        # header/footer bands, so a seller GSTIN printed inside the item-table
        # band (or one the party pass mislabeled) can be missed. Scan this
        # group's merged text top-down for every GSTIN and take the first
        # that isn't the buyer's / consignee's. If the seller GSTIN is
        # unreadable (the only GSTINs are the buyer's/consignee's), leave
        # Seller GSTIN/UIN EMPTY — never fall back to a buyer GSTIN, which
        # would mislabel the vendor and split/collapse the trained format.
        # Keying by seller name is handled downstream (format_model).
        already = {
            _norm_gstin(merged_fields.get("Buyer GSTIN/UIN")),
            _norm_gstin(merged_fields.get("Consignee GSTIN/UIN")),
        }
        already.discard("")
        cur_seller = _norm_gstin(merged_fields.get("Seller GSTIN/UIN"))
        if cur_seller and cur_seller in already:
            merged_fields["Seller GSTIN/UIN"] = ""
        if not merged_fields.get("Seller GSTIN/UIN"):
            found = []
            for line in (text or "").splitlines():
                low = line.lower()
                if ("gstin" not in low and "uin" not in low
                        and not anchor_extract.GSTIN_RE.search(line.replace(" ", ""))):
                    continue
                val = anchor_extract._gstin_from_text(line)
                if val and val not in found:
                    found.append(val)
            # "GSTNO29AMCPD3454D2ZE": labelled "GST NO", glued to its value.
            # "PARTY GST NO" is the customer's own number, never the seller's.
            for m in re.finditer(
                    r"(PARTY\W*)?GST\W*NO\W*(\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9])[Z2]([A-Z0-9])\b",
                    (text or "").upper()):
                if not m.group(1):
                    found.append(f"{m.group(2)}Z{m.group(3)}")
            seller = next((g for g in found if _norm_gstin(g) not in already), None)
            if seller:
                merged_fields["Seller GSTIN/UIN"] = seller

        # Re-number "SI" sequentially across the WHOLE merged invoice, not
        # per source page - extract_items() (per-page) already stamps each
        # item's SI/Line_No in that page's own row order starting at 1,
        # which is correct for a single-page invoice but collides on a
        # multi-page one: page 2's first item restamps SI=1 too, so
        # invoice_schema.build_invoice_json (which trusts SI over its own
        # loop index specifically to survive items being reordered/
        # re-grouped after extraction) ends up minting the SAME Line No.
        # (SI * 10000) for two genuinely different lines - e.g. a 10-line,
        # 2-page invoice's page-1 item #1 and page-2 item #10 both landing
        # on Line No. 10000, which Navision then can't accept as two
        # distinct lines. Re-stamping here, once the whole invoice's items
        # are finally in one list in true row order, is the one place that
        # covers every invoice regardless of how many pages it spans.
        for _idx, _item in enumerate(group["items"], start=1):
            _item["SI"] = _idx

        return {
            "Text": text,
            "Fields": merged_fields,
            "Items": group["items"],
            "TaxSummary": group["tax"],
            # 1-based, inclusive - which of the source PDF's own physical
            # pages this invoice's content actually came from. Downstream
            # (invoice_schema/database/app.py's PDF endpoint) uses this so
            # the PDF viewer/download shows this invoice's WHOLE span, not
            # just its first page, for a genuine multi-page invoice sharing
            # a file with other invoices (see PageStart/PageEnd's own use).
            "PageStart": group["page_start"],
            "PageEnd": group["page_end"],
        }

    def extract_tax_summary(
        self,
        footer_rows,
        page_width
    ):
        """
        Extract the HSN / tax summary sub-table from the footer:

            HSN/SAC | Taxable Value | Rate | Tax Amount | Total

        Values are bucketed into columns by their horizontal position
        (as a fraction of page_width). Handles the IGST layout; the
        CGST/SGST columns are left blank when not present.
        """

        summary = []

        if not footer_rows or page_width <= 0:
            return summary

        # Locate the tax-summary header row
        start = None

        for i, row in enumerate(footer_rows):

            text = " ".join(
                w["text"].lower()
                for w in row
            )

            if "hsn" in text and "taxable" in text:
                start = i
                break

        if start is None:
            return summary

        # Set once a row below is decoded as a genuine two-rate (Central
        # Tax + State Tax, i.e. CGST+SGST) breakdown - lets this table's own
        # trailing "Total" row (which restates summed amounts only, with no
        # rate cell of its own to anchor on - see below) be decoded the
        # same way, instead of falling through to the single-IGST ratio
        # scheme that was never built for this layout.
        saw_two_group = False

        for row in footer_rows[start + 1:]:

            words = sorted(
                (w for w in row if w["text"].strip()),
                key=lambda w: w["x"]
            )

            if not words:
                continue

            texts = [w["text"].strip() for w in words]

            low = " ".join(texts).lower()

            has_number = any(
                re.search(r"\d", t)
                for t in texts
            )

            # Stop once we reach the "in words" / declaration lines
            if "in words" in low or "declaration" in low:
                break

            # Skip the secondary header line (Value / Rate / Amount ...)
            if not has_number:
                continue

            entry = {
                "HSN": texts[0],
                "Taxable": "",
                "IGST_Rate_%": "",
                "CGST_Rate_%": "",
                "SGST_Rate_%": "",
                "IGST_Amount": "",
                "CGST_Amount": "",
                "SGST_Amount": "",
                "Total": "",
            }

            rest_texts = [w["text"].strip() for w in words[1:]]

            # A genuine Central Tax + State Tax summary table (e.g. VSM
            # Enterprises) prints TWO separate rate% cells per HSN row -
            # "Taxable | 9% Amt | 9% Amt | Total" - not the single IGST-
            # style column this function was originally built for. The
            # ratio-bucket scheme below has only one slot for a rate/amount
            # pair, so both groups' numbers collide into that one
            # IGST_Rate_%/IGST_Amount pair, inventing a nonsense combined
            # "rate" (e.g. a State-Tax AMOUNT like "10.80" getting read back
            # as if it were a plausible 10.8% rate) - decode positionally
            # by the two "%" cells' own position instead, which generalises
            # to any vendor using this two-column GST layout.
            pct_idx = [i for i, t in enumerate(rest_texts) if "%" in t]
            if len(pct_idx) == 2:
                i1, i2 = pct_idx
                if i1 > 0:
                    entry["Taxable"] = rest_texts[0]
                entry["CGST_Rate_%"] = rest_texts[i1]
                if i1 + 1 < i2:
                    entry["CGST_Amount"] = rest_texts[i1 + 1]
                entry["SGST_Rate_%"] = rest_texts[i2]
                if i2 + 1 < len(rest_texts):
                    entry["SGST_Amount"] = rest_texts[i2 + 1]
                if len(rest_texts) > i2 + 2:
                    entry["Total"] = rest_texts[-1]
                saw_two_group = True
                summary.append(entry)
                continue

            # This same table's own "Total" row sums the two groups' amounts
            # without restating a rate (no "%" cell at all) - "Taxable |
            # CGST Amount | SGST Amount | Total", exactly 4 cells - decoded
            # the same way once this table is already known to be the
            # two-group style above (never fires for an ordinary single-
            # IGST table's own Total row, which only ever has 3 cells:
            # Taxable, Amount, Total).
            if saw_two_group and len(rest_texts) == 4:
                (entry["Taxable"], entry["CGST_Amount"],
                 entry["SGST_Amount"], entry["Total"]) = rest_texts
                summary.append(entry)
                continue

            for w in words[1:]:

                t = w["text"].strip()

                ratio = w["x"] / page_width

                if "%" in t:
                    entry["IGST_Rate_%"] = t

                elif 0.55 <= ratio < 0.72:
                    entry["Taxable"] = t

                elif 0.72 <= ratio < 0.80:
                    entry["IGST_Rate_%"] = t

                elif 0.80 <= ratio < 0.93:
                    entry["IGST_Amount"] = t

                elif ratio >= 0.93:
                    entry["Total"] = t

            summary.append(entry)

        for entry in summary:
            _correct_summary_rates(entry)
        return summary

    def normalize_result(
        self,
        result
    ):
        boxes = []

        if not result:
            return boxes

        try:

            # PaddleOCR 2.x format
            if isinstance(result, list):

                if not result[0]:
                    return boxes

                for item in result[0]:

                    try:

                        polygon = item[0]

                        text = item[1][0].strip()

                        confidence = float(
                            item[1][1]
                        )

                        if not text:
                            continue


                        xs = [
                            p[0]
                            for p in polygon
                        ]

                        ys = [
                            p[1]
                            for p in polygon
                        ]


                        left = min(xs)
                        right = max(xs)

                        top = min(ys)
                        bottom = max(ys)


                        width = right - left
                        height = bottom - top


                        center_x = left + (
                            width / 2
                        )

                        center_y = top + (
                            height / 2
                        )


                        boxes.append({

                            "text": text,

                            "confidence": confidence,

                            "box": polygon,


                            # Coordinates
                            "x": left,
                            "y": top,

                            "left": left,
                            "top": top,

                            "right": right,
                            "bottom": bottom,


                            # Size
                            "width": width,
                            "height": height,


                            # Center
                            "center_x": center_x,
                            "center_y": center_y

                        })


                    except Exception as ex:

                        print(
                            "Normalize item error:",
                            ex
                        )


            # PaddleOCR 3.x format
            else:

                data = result


                texts = data["rec_texts"]

                scores = data["rec_scores"]

                polys = data["rec_polys"]


                for polygon, text, confidence in zip(
                    polys,
                    texts,
                    scores
                ):


                    text = text.strip()


                    if not text:
                        continue


                    xs = [
                        p[0]
                        for p in polygon
                    ]

                    ys = [
                        p[1]
                        for p in polygon
                    ]


                    left = min(xs)
                    right = max(xs)

                    top = min(ys)
                    bottom = max(ys)


                    width = right - left
                    height = bottom - top


                    center_x = left + (
                        width / 2
                    )

                    center_y = top + (
                        height / 2
                    )


                    boxes.append({

                        "text": text,

                        "confidence": float(
                            confidence
                        ),

                        "box": polygon,


                        "x": left,
                        "y": top,

                        "left": left,
                        "top": top,

                        "right": right,
                        "bottom": bottom,


                        "width": width,
                        "height": height,


                        "center_x": center_x,
                        "center_y": center_y

                    })


        except Exception:

            traceback.print_exc()


        return boxes

    def find_table(
        self,
        rows
    ):

        TABLE_WORDS = {

            "description",

            "goods",

            "hsn",

            "sac",

            "qty",

            "quantity",

            "rate",

            "amount",

            "taxable",

            "igst",

            "cgst",

            "sgst",

            "disc",

            # Some layouts' item-table header reads e.g. "...Total Courier
            # CGST @9% SGST @9% Total" (THE PROFESSIONAL COURIERS) - "total"
            # alongside the tax-breakdown words already above is still an
            # unambiguous item-table header, just like any other word here;
            # on its own it's far too common (every invoice's footer has a
            # "Total"/"Grand Total" line) to add any signal, so it only ever
            # matters combined with >=2 of the other, already-specific words.
            "total"

        }

        table_start = -1

        table_end = -1

        # -------------------------------
        # Find Table Start
        # -------------------------------

        for index, row in enumerate(rows):

            text = " ".join(

                word["text"].lower()

                for word in row

            )

            matched = {
                keyword for keyword in TABLE_WORDS if keyword in text
            }

            if len(matched) >= 3:

                table_start = index

                break

            # A genuinely simple, non-GST invoice table (e.g. a generic
            # small-business template billing a flat "DESCRIPTION |
            # AMOUNT" per line, no HSN/Qty/Rate/tax breakdown at all -
            # SHWETMANI ENTERPRISES's own layout) never reaches the 3-
            # keyword threshold above no matter how its header is split
            # across rows, since there's no third table-related word
            # anywhere on the page to find. "description" + "amount"
            # together, even alone, is still an unambiguous item-table
            # header - virtually no other part of a real invoice pairs
            # those two words on one row.
            if {"description", "amount"} <= matched:

                table_start = index

                break

            # Same reasoning as the description+amount pair above, but for
            # layouts that caption the item column "Particulars" instead of
            # "Description" (e.g. MAYANITA, My Travel Hub's own rent/travel
            # invoices: "S.No | Particulars | Amount") - "particular" isn't
            # in TABLE_WORDS (too generic/common in disclaimer prose to
            # safely count toward the >=3 threshold on its own), so it's
            # checked directly against the row text rather than `matched`.
            if "particular" in text and "amount" in matched:

                table_start = index

                break

            # A travel/booking-style invoice (e.g. TRAVEL PLUS) captions its
            # billing section "Billing details" as its own standalone row
            # directly above the item table - useful precisely because its
            # own header row can be too badly OCR-garbled to keyword-match
            # at all ("SNc.Fortculurs SAC/HSH StoyDote S.lRute..." for "Sl
            # No. Particulars SAC/HSN Stay Date S/I Rate..."). The table
            # itself starts at the NEXT row (the garbled header), not this
            # caption row.
            if "billing details" in text and index + 1 < len(rows):

                table_start = index + 1

                break

            # Some layouts wrap the header onto two stacked lines (e.g.
            # "Unit" above "Price", "Net" above "Amount") - neither line
            # alone reaches the keyword threshold, but together they
            # clearly are the table header (the same multi-row header
            # detect_table_columns already merges further down). Only
            # tried once this row has already matched something, so two
            # unrelated lines elsewhere can't coincidentally combine -
            # and only when the NEXT row doesn't already qualify on its
            # own, so a genuine single-row header (e.g. a "SN | CGST |
            # SGST" sub-heading sitting just above the real, already-
            # sufficient header row) isn't backdated a row early, pulling
            # that extra line into the table and throwing off column
            # detection.
            if matched and index + 1 < len(rows):

                next_text = " ".join(
                    word["text"].lower() for word in rows[index + 1]
                )

                next_matched = {
                    keyword for keyword in TABLE_WORDS if keyword in next_text
                }

                if len(next_matched) < 3 and len(matched | next_matched) >= 3:

                    table_start = index

                    break

        # -------------------------------
        # Find Table End
        # -------------------------------

        if table_start == -1:

            return -1, -1

        FOOTER_WORDS = [

            "amount chargeable",

            "tax amount",

            "declaration",

            "bank details",

            # Some layouts label this section just "Bank:" rather than
            # "Bank Details" (e.g. "Bank: Kotak Mahindra Bank" as its own
            # row) - without this, "bank details" never matches and the
            # whole Bank/IFSC/A/C block gets scanned as more item rows.
            "bank:",

            "terms",

            "e.& o.e",

            "authorised",

            "authorized",

            # Generic amount-summary section headings used by layouts whose
            # own footer markers above never appear until much further down
            # (e.g. "Bank Details") - without these, everything between the
            # item table and that later marker (the amount-in-words line,
            # the Sub Total/Tax/Received/Balance block, a separate tax-rate
            # table) gets scanned as more table rows, and label fragments
            # from it end up glued onto the last real item's description.
            "invoice amount in words",

            "amount in words",

            # Sogo Computers' own abbreviated phrasing ("Amt in Words :
            # Rs.Forty-Five Thousand..." instead of "Amount in Words") -
            # "amount in words" above doesn't substring-match "amt in
            # words", so without this entry table_end never stops here.
            "amt in words",

            "sub total",

            # A separate CGST/SGST/IGST rate-breakdown table some layouts
            # print below the item table's own Total row (its own "Taxable
            # Value | CGST | SGST | IGST" column header - distinct from the
            # single bare "taxable" keyword TABLE_WORDS uses to help find
            # the table's START, which a genuine item-table header can
            # legitimately contain too). Without this, that whole
            # rate-breakdown block (and everything after it, up until
            # whichever FOOTER_WORDS entry eventually matches much later)
            # gets scanned as more table rows - e.g. Sogo Computers' "30
            # DAYS | 38300.00 | 0 | 0.00 | 0 | 0.00 | 18 | 6894.00" rate row
            # became a fully bogus extra line item.
            "taxable value",

            # Some layouts caption this line "Total In Words" rather than
            # "Amount in Words" (e.g. Synaesthesia's invoice template) -
            # without this entry, that whole amount-in-words/summary block
            # never ends the table at all (no other FOOTER_WORDS entry
            # happens to appear anywhere below it either), so the table
            # swallows every remaining row on the page - including the
            # payment/bank-details block - as bogus extra item rows.
            "total in words",

            # Bare "In words:..." with no "Amount"/"Total" prefix at all
            # (e.g. THE PROFESSIONAL COURIERS: "In words:Two Thousand Two
            # Hundred One Rupees And Six Paise Only") - none of the three
            # prefixed variants above match it, so without this the table
            # swallows the courier's entire bank-details/signature footer
            # as bogus item rows, losing the real item's own Amount
            # (overwritten by whatever numberless row ends up last) in the
            # process. Strictly more general than the three entries above,
            # so it never changes where an already-correct file's table
            # ends, only recovers the layouts that were never ending
            # anywhere at all.
            "in words",

            # Some layouts caption it "Amount Words:-..." - "amount" and
            # "words" with no "in" between them at all (e.g. MAYANITA) -
            # neither "amount in words" nor the bare "in words" entry just
            # above matches this phrasing, so without this the table still
            # swallows that invoice's signature block into the last item's
            # Description.
            "amount words",

        ]

        # OCR sometimes drops the space inside a multi-word footer marker
        # ("SubTotal" for "Sub Total", "AmountinWords" for "Amount in
        # Words") - a plain substring check against the keyword (which
        # always has its normal spacing) then never matches, and the table
        # boundary is missed entirely, same failure as a keyword that's
        # simply absent. Comparing both sides with all whitespace removed
        # makes the match tolerant of however OCR happened to (not) space
        # this particular row, without weakening it any other way - still
        # an exact phrase match, just whitespace-insensitive.
        def _squash(s):
            return re.sub(r"\s+", "", s)

        FOOTER_WORDS_SQUASHED = [_squash(kw) for kw in FOOTER_WORDS]

        for index in range(

            table_start + 1,

            len(rows)

        ):

            text = " ".join(

                word["text"].lower()

                for word in rows[index]

            )

            text_squashed = _squash(text)

            found = False

            for keyword, keyword_squashed in zip(FOOTER_WORDS, FOOTER_WORDS_SQUASHED):

                if keyword in text or keyword_squashed in text_squashed:

                    table_end = index

                    found = True

                    break

            # A row's own FIRST word being exactly "total" (e.g. TRAVEL
            # PLUS: "Total 5185.44 0.00 0.00 5185.44 129.64 129.64 5444.72"
            # right after the real item row) is the invoice's own grand-
            # total summary line - a plain substring check (FOOTER_WORDS
            # above) is deliberately NOT used for bare "total" anywhere in
            # this function: it's too common inside a genuine item's own
            # column header/description to safely end the table on sight
            # wherever it appears. Requiring it to be the row's own
            # leading word is far narrower - no genuine item description
            # starts with the bare word "Total".
            if not found and rows[index]:

                first_word = rows[index][0]["text"].strip().lower()

                if first_word == "total":

                    table_end = index

                    found = True

            if found:

                break

        if table_end == -1:

            table_end = len(rows)

        return (

            table_start,

            table_end

        )
            
    def extract_items(
            self,
            table_rows,
            columns=None,
            raw_table_rows=None
    ):

        items = []

        current_item = None

        # Some layouts wrap a long description onto the line BEFORE the row
        # carrying the serial number/qty/amount, instead of after it - most
        # visibly before the very FIRST item (no item has started yet, so
        # that lead-in text has nowhere to attach and would otherwise be
        # silently dropped) - buffered here and prepended to the next
        # item's Description once it actually starts. Also reused (see
        # last_peelable_addition below) for the exact same layout
        # recurring between LATER items, where the lead-in line gets
        # wrongly appended onto the PREVIOUS item first before anyone
        # notices it was actually the next item's own opening line.
        pending_lead_in = ""

        orphan_amount = None

        # A vendor whose numeric columns (HSN/Qty/Rate/Amount) sit
        # vertically CENTERED against a multi-line wrapped description
        # cell (common in HTML-table-rendered invoices) prints that row's
        # serial+values on a physical OCR row in the MIDDLE of the cell,
        # not its top line - e.g. a 3-line cell "DELL ADAPTER 65W C TYPE" /
        # "(Latitude 5420 Adaptor)+values" / "Serial No.: ...". The top
        # line ("DELL ADAPTER 65W C TYPE") has no serial of its own, so it
        # falls through as a plain continuation of the item running before
        # it started - by the time the row WITH the serial/values is seen,
        # that opening line has already been wrongly glued onto the
        # PREVIOUS item's Description. Tracks the single most recent
        # continuation line appended this way (None once anything else
        # happens to current_item, so only a line DIRECTLY, immediately
        # before a new item's own row is ever a candidate) so it can be
        # peeled back off the previous item and re-attached as the new
        # item's own lead-in instead, right when that new item starts (see
        # its own use below). Only a non-parenthetical line qualifies - a
        # "(...)" line is a clarifying suffix of whatever precedes it
        # (e.g. "(Epson M3170 Maintenance Box)" genuinely belongs to the
        # item before it, not the one after), never a new item's own
        # opening phrase.
        last_peelable_addition = None

        # Freight / courier etc. printed in the item table become their OWN
        # line — captured, but flagged as a charge so the SF part /
        # Navision-item checks skip them. Hoisted to function scope: also
        # needed by the "no leading serial" item-start fallback below, so a
        # charge line with a full HSN/SAC code (e.g. "996812") isn't
        # mistaken for a regular table item before it ever reaches the
        # dedicated charge-line handling further down.
        CHARGE_KW = ("freight", "frieght", "courier", "forwarding",
                     "shipping", "packing", "handling", "cartage",
                     "loading", "insurance", "round off", "rounding off",
                     # "deliver charge" (not bare "deliver"/"delivery") so
                     # this only catches an actual "Deliver(y) Charges" line
                     # item - a bare "deliver" also matched an unrelated
                     # invoice terms line ("Delivery Ex-Premises.") and
                     # wrongly promoted it into its own phantom charge item
                     # with no values at all. "deliver charge" is a prefix
                     # of both "Deliver Charges" and "Delivery Charges", so
                     # one entry still covers both spellings.
                     "deliver charge",
                     "transport charge", "transportation charge")

        # "continued"/"contd" is a multi-page invoice's own page-footer
        # marker ("continued ...", printed below the table on every page
        # but the last), and "this is a computer generated invoice" is the
        # standalone footer line every page of this layout prints at the
        # very bottom - both have no leading serial and real letters, so
        # without excluding them they silently glue onto whichever item
        # happened to be last on that page's table (e.g. "Hinges ... Part
        # No : 5H50S29037 continued" / "... This is a Computer Generated
        # Invoice"). "Rounded Off" (past tense) is the actual wording
        # several vendors print ("Dell Mouse MS116 Rounded Off", "...Less :
        # Rounded Off (-)0.40") - "round off"/"round-off"/"roundoff" above
        # don't substring-match it (the "ed" breaks it), so it slipped
        # through and glued onto the previous item exactly like
        # "continued" did.
        # Hoisted to function scope (not just the continuation-line branch
        # below that originally needed it): also needed by the "no leading
        # serial" item-start fallback further down, so a genuine tax-
        # summary/footer row with a real Amount on it (e.g. "Taxable
        # Amount  ₹56,888.00") isn't mistaken for a whole new phantom line
        # item just because it has real words and a number that parses as
        # an amount.
        EXCLUDE_KW = ("output", "igst", "cgst", "sgst", "tax amount",
                      "total", "round off", "round-off", "roundoff",
                      "rounded off",
                      "rupees", "inr ", "grand total", "tax rate",
                      "taxable", "amount chargeable", "amount payable", "in words",
                      "declaration", "continued", "contd",
                      "computer generated invoice",
                      # A vendor that has no separate HSN/SAC table
                      # column instead prints "HSN/SAC-84733099" as
                      # its own line within the description cell
                      # itself (e.g. Shupla IT) - real printed text,
                      # but Service First's own catalog description
                      # for the part never includes this restatement,
                      # so keeping it in Description only prevents an
                      # otherwise-clean match. The digits themselves are
                      # still recovered separately - see the HSN-caption
                      # capture just above the charge-line handling below.
                      "hsn/sac",
                      # A vendor that repeats the invoice's own Buyer's
                      # Order No. as an extra line inside the item's
                      # description cell (e.g. "PO # : SPRPUR/2026/09/04 -
                      # 86476" printed right under the part name) - real
                      # printed text, but Service First's own catalog
                      # description for the part never includes it, so
                      # keeping it glued onto Description only prevents an
                      # otherwise-clean SF match (same rationale as
                      # "hsn/sac" above - the PO No. itself is already
                      # captured separately as Buyer's Order No.).
                      "po #",
                      # A bank-details footer block (account for payment,
                      # not part of the invoice's own line items) sitting
                      # directly below the table's "Total" row (e.g.
                      # Printer World's "Bank Name / Beneficiary / Account
                      # No / IFSC Code / Branch: SECUNDERABAD / Way Bill No
                      # | Net Amount 1,711.00") - without these, "Branch:
                      # SECUNDERABAD" glues onto the last real item's
                      # Description, and "Way Bill No | Net Amount
                      # 1,711.00" (real words + the invoice's own real
                      # Amount, no leading serial) is indistinguishable from
                      # a genuine item and becomes a phantom line with a
                      # blank HSN/Quantity - the same failure shape as the
                      # "Taxable Amount"/"Total" case above.
                      "way bill", "net amount", "bank name", "beneficiary",
                      "account no", "ifsc code", "branch",
                      # R Logic's own footer/summary lines: "TCS | 0.00" (Tax
                      # Collected at Source, a real GST line item on the
                      # invoice's own tax-summary block, not a purchased
                      # part) has no leading serial and a genuine trailing
                      # amount, so without this it's indistinguishable from
                      # a real item and becomes a phantom 5th line with
                      # blank HSN - the same failure shape as "Taxable
                      # Amount"/"Total" above. "Important Note :" and
                      # "Remarks : Based On Sales Orders ..." are boilerplate
                      # invoice notes printed right after the last charge
                      # line (Packing and Forwarding Expenses) with no
                      # amount of their own, so they'd otherwise fold into
                      # that charge's own Description via the "bare
                      # charge-keyword row wraps onto the next line" rule
                      # just above.
                      "tcs", "important note", "remarks",
                      # A GST invoice's own pre-tax summary line - "Gross
                      # Value" / "Gross Amount" - printed alongside "Total
                      # Tax"/"Total Invoice value" below the table's own
                      # Total row (e.g. eMudhra Limited's own layout). Same
                      # failure shape as "Taxable Amount"/"Total" above: no
                      # leading serial, real words, a trailing amount, so
                      # without this it folds "Gross Value" onto the last
                      # item's Description instead of being recognized as
                      # page furniture.
                      "gross value", "gross amount",
                      # A simple small-business invoice's own summary/
                      # signature block below the item list (SHWETMANI
                      # ENTERPRISES: "Advance 0/-" / "Make all cheque
                      # payable to..." / "Customer Approval Signature:") -
                      # same failure shape as "Taxable Amount"/"Total"
                      # above: no leading serial, real words, sometimes a
                      # trailing amount, so without these it folds into the
                      # last genuine item's own Description instead of
                      # being recognized as page furniture. "Subtotal" and
                      # "Tax" alone aren't included here - both are already
                      # too generic/risky to blanket-exclude (a real item
                      # description could legitimately contain either).
                      "advance", "make all cheque", "customer approval signature",
                      "total due",
                      # A freelancer/service-call invoice's own case-detail
                      # block below the (single) real billed line - "Name",
                      # "Call Status-...", "Pan Card-...", "Aadhar Card-...",
                      "bank-", "a/c no", "ifsc-", "call slip enclosed",
                      # A small-business invoice's own payment/terms footer
                      # (BABA INFOTECH: "PAYMENT MODE / By Bank Ac. ... /
                      # Ifsc Code :- ... / AMOUNT IN WORD:- ... / NOTE:-
                      # ... / If you have any questions about this
                      # invoice") - all page furniture below the one real
                      # billed line, same failure shape as the bank block
                      # above, just worded differently.
                      "payment mode", "bank ac", "ifsc", "in word:",
                      "note:-", "if you have any questions",
                      "verified by", "seal and signature",
                      "system generated invoice", "pan card", "aadhar card",
                      "call status", "subject to", "jurisdiction",
                      "upi id",
                      # Supreme Computers' own standard terms-and-conditions
                      # footer ("Received the products in good condition ...
                      # Goods once sold cannot be taken back or exchanged.
                      # Invoice once made cannot be Modified or cancelled.")
                      # sits directly below the table's own "Total" row with
                      # no leading serial, so without these it glues onto
                      # the LAST real item's Description instead of being
                      # recognized as page furniture - same failure shape
                      # as every other vendor's own footer block above.
                      "received the products", "goods once sold",
                      "cannot be modified or cancelled", "penal interest")


        def _strip_currency(value):
            # A Rate/Amount token glued to its currency symbol ("₹ 14000.00",
            # "Rs. 250", "INR250") reads as text, not a number, unless the
            # symbol/prefix is stripped first. A trailing "/-" (or "/=") is
            # the same idea in reverse - a common Indian-invoice shorthand
            # for "only" ("8400/-" = "Rs. 8,400 only", e.g. SHWETMANI
            # ENTERPRISES's own simple per-line amounts) - without this,
            # is_number()/clean_number() reject the whole token as text,
            # so the row never registers as a genuine item start at all.
            value = re.sub(r"[/=]-?\s*$", "", value.strip())
            return re.sub(
                r"^\s*(₹|\$|€|£|rs\.?|inr)\s*",
                "",
                value,
                flags=re.IGNORECASE,
            )



        def clean_number(value):

            try:
                return float(
                    _strip_currency(value).replace(",", "")
                )
            except (ValueError, AttributeError):
                return None



        def is_number(value):

            value = _strip_currency(value).replace(",", "").strip()

            return re.match(
                r"^\d+(\.\d+)?$",
                value
            ) is not None



        def is_glued_money_cluster(value):
            """True for 2+ decimal money figures glued with no gap at all,
            optionally followed by a glued whole-percent ("4,800.00864.0018%"
            = Rate 4,800.00 + GST Amount 864.00 + GST% 18, all one OCR
            token with no separating space). A genuine description never
            contains back-to-back 2-decimal money figures, so this is
            always a column-value leak - most often seen when the row's
            real Rate/Price column has no anchor at all (its header
            caption OCR'd into something no keyword recognizes), leaving
            the token unclaimed by every column-specific check and falling
            through to the generic "free text becomes description" case."""
            return re.match(
                r"^\d[\d,]*\.\d{2}(?:\d[\d,]*\.\d{2})+(?:\d{1,2}%)?$",
                value.strip()
            ) is not None



        def is_hsn(value):
            # GST HSN codes are validly 4, 6 or 8 digits depending on the
            # supplier's turnover slab — not always the full 6-8 digit form.
            return re.match(
                r"^\d{4,10}$",
                value.strip()
            ) is not None

        def is_hsn_or_sac(value):
            # Like is_hsn, but also accepts the short 4-digit SAC "heading"
            # form GST uses for services — always prefixed "99"
            # (e.g. "9968" = courier services). Used only where a row has
            # already been identified as a charge line (freight/courier/
            # etc.), not for deciding whether a row starts a new table item
            # — a stray "99xx" token elsewhere in a row is far more likely
            # to be a coincidental number than a real SAC code, so the
            # broader row-classification checks intentionally stay strict.
            v = value.strip()
            return is_hsn(v) or re.match(r"^99\d{2}$", v) is not None

        def _hsn_token_value(value):
            """The normalized (plain-digit) HSN/SAC value a table-cell
            token represents, or None if it isn't HSN-shaped at all. Some
            vendors (e.g. R Logic) print the code split by its own real
            chapter.heading.sub-heading structure - "84.73.3020" for what's
            really HSN 84733020 - rather than as one plain digit run;
            without this, is_hsn's own plain \\d{4,10} check never matches
            it, the HSN column stays blank, and the whole invoice fails the
            mandatory-field gate for it despite the PDF genuinely stating a
            code. Accepts a bare optional trailing letter the same as the
            plain form does (see is_hsn's own docstring)."""
            v = value.strip()
            m = re.match(r"^\d{4,10}[A-Za-z]?$", v)
            if m:
                return v
            # A single "<digits>.<exactly 2 digits>" group (e.g. "500.00")
            # is indistinguishable from this same dotted-chapter shape, but
            # is overwhelmingly a plain money/quantity figure (a rupee
            # amount, or a Qty cell like "500.00") rather than a genuine
            # HSN - a real chapter.heading.sub-heading code is virtually
            # never written with just one 2-digit group after a single
            # dot (R Logic's own example has three groups: "84.73.3020").
            # Without this exclusion, a Quantity/Amount cell OCR'd onto a
            # row whose nearest column happens to be HSN (a garbled/
            # missing column anchor elsewhere on the row) gets misread as
            # a valid HSN code instead of being left for its own column.
            if re.fullmatch(r"\d+\.\d{2}", v):
                return None
            if re.fullmatch(r"\d{2,4}(?:\.\d{1,4}){1,3}[A-Za-z]?", v):
                digits = re.sub(r"\.", "", v)
                letter = digits[-1] if digits[-1].isalpha() else ""
                num_part = digits[:-1] if letter else digits
                if 4 <= len(num_part) <= 10:
                    return num_part + letter
            return None

        def _split_glued_hsn_suffix(wlist, cols):
            """A charge/freight row's Description text and its own HSN/SAC
            code can be OCR-recognised as ONE fused box with no gap at all
            ("Freight Charges9968" for "Freight Charges" + SAC "9968") -
            typically when that row's Quantity/Rate cells are blank (a
            flat charge, not a quantity-rated item), leaving nothing else
            to visually separate the row's two populated cells and no
            whitespace for the OCR engine's own word-boundary detection to
            latch onto. Nearest-column matching can only ever place the
            WHOLE fused token under one column (its left edge sits nearer
            Description), discarding the HSN value entirely and leaving it
            stuck on the end of the Description text instead.
            Detected structurally: a word ending in a valid HSN/SAC-shaped
            digit run (_hsn_token_value) glued directly onto 3+ characters
            of preceding alpha text with no space - and only when no OTHER
            word on this same row already resolves to the HSN column, so a
            row that genuinely prints its HSN/SAC value as its own separate
            token (the normal case) is left untouched. Splits the one word
            into two: the alpha prefix keeps its original position (stays
            Description, same as before), the digit suffix is given the
            HSN column's own x so the existing nearest-column match places
            it there deterministically - recovering the value instead of
            merely erasing it from Description."""
            if not cols or cols.get("HSN") is None:
                return wlist
            if any(
                min(cols, key=lambda c: abs(w["x"] - cols[c])) == "HSN"
                for w in wlist
            ):
                return wlist
            out = []
            for w in wlist:
                m = re.match(r"^(.*[A-Za-z])(\d{4,10}[A-Za-z]?)$", w.get("text", ""))
                suffix_hsn = _hsn_token_value(m.group(2)) if m else None
                if m and len(m.group(1).strip()) >= 3 and suffix_hsn is not None:
                    prefix_word = dict(w, text=m.group(1).rstrip())
                    suffix_word = dict(w, text=m.group(2), x=cols["HSN"])
                    out.append(prefix_word)
                    out.append(suffix_word)
                else:
                    out.append(w)
            return out



        def is_unit(value):

            return value.lower().strip().strip(".,)") in [
                "no",
                "nos",
                "pcs",
                "pc",
                "kg",
                "kgs",
                "unit",
                "qty",
                "nos",
                "each",
                "ea",
                # A bare "days" (the other half of a Warranty column's "90
                # days" split from its own number by OCR) with no number
                # attached is warranty-period noise, not description text -
                # a genuine product description never uses the bare word on
                # its own. The number itself ("90") is already dropped
                # elsewhere as a stray non-column figure; only the leftover
                # word needs excluding here.
                "day",
                "days",
            ]

        def _is_total_like_word(word):
            """True for a short word that's a 1-2 character OCR slip away
            from "total" (e.g. "Tota" - dropped trailing letter, "Toia" -
            a letter dropped AND another misread). Plain Levenshtein edit
            distance on word-length strings is cheap enough to compute
            directly - no need for a library. Scoped by the caller to rows
            where this is the ONLY descriptive word AND no Rate/per value
            was printed (see its call site), so a genuine single-word item
            description that happens to be a near neighbour of "total" in
            edit-distance terms (e.g. "Tool", also distance 2) still isn't
            misread as the invoice's own Total row - a real item row always
            carries its own per-unit Rate, which the Total row never does.
            """
            w = word.lower().strip(".,)")
            if not (3 <= len(w) <= 6):
                return False
            target = "total"
            prev = list(range(len(target) + 1))
            for i, wc in enumerate(w, 1):
                cur = [i]
                for j, tc in enumerate(target, 1):
                    cur.append(min(
                        prev[j] + 1,
                        cur[j - 1] + 1,
                        prev[j - 1] + (wc != tc),
                    ))
                prev = cur
            return prev[-1] <= 2

        def descriptive_text(wds):
            """Real description words from a row: unit words (No./Nos/
            Pcs/...) are always noise, a GST cell's combined amount+percent
            text (e.g. "Rs 45.00 (18%)") is always noise regardless of
            whether it happens to parse as a plain number, and a number is
            noise ONLY when it sits under the Quantity/Rate/Amount column -
            a genuine spec number that happens to be part of the
            description (e.g. "90" in "90 Days Warranty") is printed in the
            Description column's own territory and must survive, while a
            Quantity/Rate/Amount figure that leaked onto this row (already
            harvested above) should not be echoed into the text too."""
            out = []
            for w in wds:
                t = w["text"].strip()
                if is_unit(t):
                    continue
                if is_glued_money_cluster(t):
                    continue
                if _MONTH_YEAR_FRAGMENT_RE.match(t):
                    continue
                if value_cols:
                    col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                    if col in ("GST", "IGST"):
                        continue
                    # A split HSN/SAC code's continuation digit, wrapped
                    # onto its own line below the code's first chunk
                    # (e.g. "9617001" then "2" directly under it, meaning
                    # HSN 96170012) - same leaked-value shape as a
                    # Quantity/Rate/Amount figure landing on a
                    # continuation row, just under the HSN column
                    # instead. A genuine description word landing nearest
                    # HSN (rare, but possible on a garbled layout) is
                    # never a bare number, so this only ever catches the
                    # real leak.
                    if col == "HSN" and (
                        is_number(t) or _hsn_token_value(t.replace(",", "")) is not None
                    ):
                        continue
                    # Discount/Warranty are tracked only as partition
                    # anchors (see detect_table_columns/extract_items'
                    # own identical exclusion), never a real output field -
                    # a non-numeric Warranty value ("Direct", "On-site",
                    # a warranty serial number) would otherwise survive
                    # every check below and leak into the description on
                    # a wrapped continuation row, the same bleed already
                    # fixed for a row's own first/primary line.
                    # Exception: a line that starts left of the Description
                    # heading and runs on past it is description text, even
                    # when a "Warranty" heading further left is nearer to
                    # where it starts (a centred "Description of Goods"
                    # heading over left-aligned text). A real Warranty value
                    # is short and stays inside its own column.
                    desc_x = value_cols.get("Description")
                    if (col == "Warranty" and desc_x is not None
                            and w["x"] < desc_x < w.get("right", w["x"])):
                        out.append((w, t))
                        continue
                    if col in ("Discount", "Warranty"):
                        continue
                    if col == "RateIncl" and (
                        is_number(t) or number_with_unit(t) is not None
                    ):
                        continue
                    # A value that OCR glued to its own unit ("20.00 Nos",
                    # "398.31Nos") is still a leaked Quantity/Rate/Amount
                    # figure, not description text - is_number(t) alone
                    # misses it since the combined token never parses as a
                    # bare number (see the "Godown : Main Location" row
                    # duplicating its own Quantity cell onto the next line -
                    # Laptronics' own layout prints the qty twice).
                    # "Total" is the same kind of pure-money column as
                    # Quantity/Rate/Amount (see row_has_values/the Amount-
                    # recovery branch below, which already treat it as an
                    # equally valid place for a line's own Amount to live) -
                    # just missing from this particular check, so a vendor
                    # whose own layout has a separate Taxable Value/IGST %/
                    # IGST Amount/Total breakdown (e.g. Gujarat Info
                    # System's own invoices) leaked its line's own Total
                    # figure into the Description instead of dropping it.
                    if (
                        col in ("Quantity", "Rate", "Amount", "Total")
                        and (is_number(t) or number_with_unit(t) is not None)
                    ):
                        continue
                    # A unit word is_unit doesn't list ("set", "box",
                    # "pair") printed in the Quantity ("1 set") or per-unit
                    # column ("3,500.00 set") is the unit, not description
                    # text (1786.pdf: "CAN DRC 240 ROLLER KIT set set
                    # Import"). Only by position: the same word inside the
                    # Description column ("bottom cover set") is kept.
                    if (col in ("Quantity", "Rate", "Per", "Amount", "Total")
                            and t.lower().strip(".,)") in _COLUMN_UNIT_WORDS):
                        continue
                out.append((w, t))
            if not out:
                return ""
            # A number glued straight onto the next word with no space
            # (e.g. "1000Base-T") can land as two overlapping/touching OCR
            # boxes rather than one - joining every kept word with a plain
            # space would then insert a space that was never actually
            # there. Only omit it when the boxes actually touch or overlap
            # (gap <= 2); two genuinely separate words always have a real
            # gap between their boxes.
            result = out[0][1]
            for i in range(1, len(out)):
                prev_w = out[i - 1][0]
                w, t = out[i]
                gap = w["x"] - prev_w.get("right", prev_w["x"])
                # A box split off its own leading digits has an artificial
                # position; the gap as printed was recorded then.
                glue = prev_w.get("glue")
                if glue is not None:
                    result += glue + t
                    continue
                result += t if gap <= 2 else " " + t
            return result.strip()



        if not table_rows:
            return []


        # Column x-positions used to align values. HSN/Quantity/Rate/Amount/
        # Discount receive values; SI/Description/Per/IGST/Total are included
        # only as partition anchors so a token nearest one of THEM (e.g. the
        # IGST or grand-total figure) is not misfiled into the item Amount.
        value_cols = {
            key: columns[key]
            for key in ("SI", "Description", "HSN", "Quantity", "Rate",
                        "Per", "Amount", "Discount", "IGST", "GST", "Total",
                        "Warranty", "RateIncl")
            if columns and key in columns
        }

        def number_with_unit(value):
            """Parse a number that OCR glued to a trailing unit, e.g.
            "3,800.00Pcs" -> 3800.0. Returns None when there is no leading
            number."""
            m = re.match(r"^([\d,]+(?:\.\d+)?)\s*[A-Za-z%.]+$", value.strip())
            return clean_number(m.group(1)) if m else None

        def leading_number(value):
            """Leading monetary number of a token, tolerating a second number
            glued on (OCR merges the taxable value with the GST %:
            "900.0018.00" -> 900.00). Falls back to a plain integer."""
            m = re.match(r"^(\d[\d,]*\.\d{2})", value.strip())
            if m:
                return clean_number(m.group(1))
            m = re.match(r"^(\d[\d,]*)(?!\S*[A-Za-z])", value.strip())
            return clean_number(m.group(1)) if m else None

        def row_has_values(vwords):
            """True if the row (minus its serial token) carries item data —
            an HSN code under the HSN column, or a number under the
            Quantity/Rate/Amount column. A row with only descriptive text is
            a wrapped-description continuation, not a new item.
            The HSN check is column-gated (not "any 4-10 digit token
            anywhere in the row") because a wrapped description can itself
            contain a bare number that happens to be HSN-shaped - e.g. a
            part number OCR split across two lines as "1000" + "Base-T"
            (from "1000Base-T...") lands the "1000" fragment under the
            Description column, not HSN; without this gate it would be
            mistaken for a real HSN code and the continuation row wrongly
            treated as a new item."""
            for w in vwords:
                t = w["text"].strip()
                if value_cols:
                    col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                    if col == "HSN" and _hsn_token_value(t.replace(",", "")) is not None:
                        return True
                    if col in ("Quantity", "Rate", "Amount") and (
                        is_number(t) or number_with_unit(t) is not None
                    ):
                        return True
                elif _hsn_token_value(t.replace(",", "")) is not None or is_number(t):
                    return True
            return False

        def row_has_amount(vwords):
            """True if the row carries a real value under the Amount
            column - the one signal a genuine item line always has, that a
            stray continuation fragment (e.g. a quantity/unit leaking onto
            its own wrapped-description row) does not."""
            if not value_cols:
                return False
            for w in vwords:
                t = w["text"].strip()
                col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                if col == "Amount" and (is_number(t) or number_with_unit(t) is not None):
                    return True
            return False

        item_seq = 0

        # A payment/terms footer block (BABA INFOTECH: "PAYMENT MODE / By
        # Bank Ac. ... / NOTE:- ..." wrapped over several lines, then a "For
        # <company>" signature line) sits below the last real item and
        # runs to the end of the table - its wrapped continuation lines
        # carry none of the footer keywords themselves, so once its
        # opening marker is seen every later no-serial row is footer text,
        # never more description for the item above it. A genuine new item
        # still starts through its own serial/values path, unaffected.
        # "Payment Remarks" (eMudhra Limited's own label for an arbitrary
        # internal reference/transaction code printed on the row right
        # below it, e.g. "v1-260911112938-aa-W88wY8-up-a") is the same
        # shape as "Payment Mode"/"Bank Ac" above - a label whose OWN row
        # is excluded by EXCLUDE_KW ("remarks"), but whose VALUE row is
        # arbitrary free text with no keyword of its own to exclude it by,
        # so without this it keeps bleeding onto the last item's
        # Description exactly like an unrecognized bank-details value
        # would.
        FOOTER_START_KW = ("payment mode", "bank ac", "ifsc", "in word:",
                           "note:-", "if you have any questions",
                           "payment remarks")
        footer_started = False


        # Whether any later row opens with its own item serial ("1 Coconut
        # Pci Express Lan Card ... 750.00"). When one does, a numbers-only row
        # above it is a subtotal, never a values-first item (see below).
        serial_rows_exist = any(
            r and re.fullmatch(
                r"\d{1,3}[.)]?",
                sorted(r, key=lambda w: w.get("center_x", w["x"]))[0]["text"].strip(),
            )
            for r in table_rows[1:]
        )

        # Same, but a Quantity printed as the row's first figure ("01 | 1290.00 |
        # 1290.00") is not a serial.
        own_serials = any(
            r and re.fullmatch(r"\d{1,3}[.)]?", r[0]["text"].strip())
            and (not value_cols or min(
                value_cols, key=lambda c: abs(r[0]["x"] - value_cols[c])) != "Quantity")
            for r in (sorted(x, key=lambda w: w.get("center_x", w["x"])) for x in table_rows)
        )

        for row in table_rows:


            # Sort by center, not left edge: a number immediately glued to
            # the next word with no space (e.g. "1000Base-T") can get OCR'd
            # as two overlapping boxes - a wide one for the trailing text
            # whose left edge is drawn a bit early, and a narrow one for the
            # leading digits nested inside it (e.g. digits box left=203,
            # right=243 vs text box left=180, right=880). Sorting by left
            # edge alone then puts the wide box first - splicing "1000" in
            # after "DGS-" instead of before "Base-T" - while the digits'
            # box center is still safely left of the wide box's center.
            row.sort(
                key=lambda x: x.get("center_x", x["x"])
            )


            words = [
                w for w in row
                if w["text"].strip()
            ]


            if not words:
                continue



            texts = [
                w["text"].strip()
                for w in words
            ]


            row_text = " ".join(texts)

            lower = row_text.lower()

            if any(k in lower for k in FOOTER_START_KW):
                footer_started = True

            # A skewed scan/photo can print the FIRST item's amount on a row
            # above the item's own row, sharing it with nothing but the
            # header's wrapped "No." word ("No. ... 900.00", then "1 Service
            # Charges Received 998713"). Nothing has started yet, so the lone
            # figure under the Amount column is buffered and given to the
            # first item if that item ends up with no amount of its own.
            if (current_item is None and not items and orphan_amount is None
                    and value_cols.get("Amount") is not None):
                nums_here = [
                    w for w in words
                    if is_number(w["text"].strip().replace(",", ""))
                    and abs(w["x"] - value_cols["Amount"]) < 150
                ]
                others = [w for w in words if w not in nums_here]
                if (len(nums_here) == 1 and clean_number(nums_here[0]["text"]) not in (None, 0)
                        and all(re.fullmatch(r"(?i)no\.?|s\.?\s*no\.?|sl\.?", w["text"].strip())
                                for w in others)):
                    orphan_amount = clean_number(nums_here[0]["text"])
                    continue



            # Values-first item (Shupla IT): the item's own "01 | QTY | 875.00 |
            # QTY | 875.00" quantity/rate/amount row is printed ABOVE its
            # description lines, with nothing but unit words on it. Nothing
            # has started yet, so open the item from those values; the
            # description rows that follow attach to it as continuation.
            if (current_item is None and not items and not footer_started
                    and not serial_rows_exist
                    and value_cols.get("Amount") is not None):
                by_col = {}
                other_text = []
                for w in words:
                    t = w["text"].strip()
                    if is_number(t.replace(",", "")):
                        col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                        if col in ("Quantity", "Rate", "Amount") and col not in by_col:
                            by_col[col] = clean_number(t)
                        else:
                            other_text.append(t)
                    elif not is_unit(t):
                        other_text.append(t)
                if ("Amount" in by_col and len(by_col) >= 2 and not other_text
                        and by_col["Amount"] and (by_col.get("Rate") or by_col.get("Quantity"))):
                    current_item = {
                        "SI": "1",
                        "Description": pending_lead_in,
                        "HSN": None,
                        "Quantity": by_col.get("Quantity"),
                        "Rate": by_col.get("Rate"),
                        "Amount": by_col["Amount"],
                        "charge": False,
                    }
                    pending_lead_in = ""
                    item_seq = 1
                    continue

            # "HSN/SAC-84716060" printed on its own line under an item's
            # description carries that item's HSN.
            if current_item is not None and not current_item.get("HSN"):
                hsn_m = re.search(r"hsn\s*/?\s*sac\s*[-:]?\s*(\d{4,8})\b", lower)
                if hsn_m:
                    current_item["HSN"] = hsn_m.group(1)
                    # "CABLE (HSN/SAC 85044090)": the word before it still
                    # belongs to the name.
                    lead = row_text[:hsn_m.start()].rstrip(" (-")
                    if (re.fullmatch(r"[A-Za-z][A-Za-z ]{2,}", lead) and not is_unit(lead)
                            and not any(k in lead.lower() for k in EXCLUDE_KW)):
                        current_item["Description"] += " " + lead
                    continue

            # The same values-first layout further down the table: a row of
            # nothing but Quantity, Rate and Amount that multiply out, below
            # an item that already has its own, opens the next item.
            if (current_item is not None and current_item.get("Amount") is not None
                    and not current_item.get("charge") and not footer_started
                    and not own_serials and value_cols
                    and not any(re.search(r"[A-Za-z]", t) and not is_unit(t) for t in texts)):
                by_col = {}
                for w in words:
                    t = w["text"].strip()
                    if is_number(t):
                        col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                        by_col.setdefault(col, clean_number(t))
                q, r_, a_ = (by_col.get(c) for c in ("Quantity", "Rate", "Amount"))
                if (len(by_col) == 3 and q and r_ and a_ and abs(q * r_ - a_) < 0.02
                        and (q, r_, a_) != tuple(current_item.get(c) for c in ("Quantity", "Rate", "Amount"))):
                    items.append(current_item)
                    item_seq += 1
                    current_item = {
                        "SI": str(item_seq), "Description": "", "HSN": None,
                        "Quantity": q, "Rate": r_, "Amount": a_, "charge": False,
                    }
                    last_peelable_addition = None
                    continue

            # Ignore table header

            if (
                "description" in lower
                and
                "amount" in lower
            ):
                continue



            # Ignore tax rows

            if any(x in lower for x in [
                "output igst",
                "input igst",
                "cgst",
                "sgst",
                "tax amount",
                "total"
            ]):

                # A tax/total row between an item's wrapped description line
                # and the next item's own row (HP: "machinery and equip",
                # then CGST / SGST / "Total for Item:", then "000003 ...")
                # proves that wrapped line belongs to the item above, not to
                # the next one - it must not be peeled onto it as a lead-in.
                last_peelable_addition = None
                continue



            first = texts[0]



            # ----------------------------------
            # Detect item start
            #
            # A real serial is a small standalone integer ("1", "2") or an
            # integer glued to descriptive text ("1CPU"). A formatted number
            # such as "17,900.00" is an amount / subtotal, NOT an item start.
            # ----------------------------------

            serial = None
            desc = ""
            serial_from_token = False
            serial_printed = ""       # the digits as printed, with their gap

            serial_word_idx = 0

            std = re.fullmatch(r"(\d{1,3})[.)]?", first)
            if std:
                serial = std.group(1)
                serial_from_token = True
                serial_printed = first + words[0].get("glue", " ")
            else:
                glued = re.match(r"^(\d{1,3})[.)]?\s*([A-Za-z].*)$", first)
                # Same measurement/warranty-period guard as split_serial_
                # description's own two checks (a size like "8GB ..." or a
                # validity period like "45 Days ..."/"1 Years ...") - this
                # token is real description content, not a serial number
                # starting a new item. Without this, a wrapped continuation
                # line beginning this way (e.g. "45 DAYS WARRNATY", or
                # "1 YEARS WARRANTY" sitting on its own line after "1TB HDD"
                # / "SATA", the tail of a multi-line description) gets
                # misread as "item start, serial 45/1", then folded back
                # into the current item's Description anyway once
                # row_has_values() finds nothing else on the row - but by
                # then the leading number itself is already gone (only
                # GB/TB/MB/KB had their own narrow reattachment fix-up
                # below; DAYS/YEARS/MONTHS and the rest of the unit list
                # never did, and the reattachment only helps `cont`'s exact
                # prefix anyway, not text a caller further down builds).
                if glued and re.match(
                    r"^\d{1,3}[.)]?\s*(GB|TB|MB|KB|GHZ|MHZ|HZ|MAH|WH|W|V|DAYS?|YEARS?|MONTHS?)\b",
                    first,
                    re.IGNORECASE,
                ):
                    glued = None
                # General case covering any OTHER part/SKU code that
                # happens to start with a digit (e.g. "4QL27-80101", a
                # genuine part number wrapped onto its own line within a
                # multi-line item description) - same reasoning as
                # split_serial_description's own general check: a real
                # English word (a genuine "1CPU"-style serial + item name)
                # always has a lowercase letter somewhere; a part/SKU code
                # never does. Checked against just the word immediately
                # after the digit, not the whole remainder, in case a
                # longer wrapped line genuinely continues into real prose.
                if glued:
                    remainder_words = glued.group(2).split()
                    first_word = remainder_words[0] if remainder_words else ""
                    # A plain unit abbreviation ("QTY", "PCS") is legitimate
                    # glued text even though it has no lowercase letter -
                    # only reject when it ALSO isn't a recognised unit, so a
                    # bare "<qty> <UNIT>" row (e.g. the invoice's own
                    # unlabelled grand-total line "03 QTY") still parses as
                    # serial="03"/desc="QTY" and can be folded downstream by
                    # the has_desc_text/row_has_values checks, instead of
                    # silently skipping serial detection altogether and
                    # falling through to a different code path that has no
                    # such fold-back safeguard.
                    # A vendor that prints its item names in ALL CAPS (e.g.
                    # Bestech: "1 HP PRO BOOK 440 G8 LAPTOP", "3 COURIER
                    # CHARGES") has no lowercase letter anywhere either, so
                    # the lowercase check alone would wrongly reject every
                    # one of its genuine items too - the real distinguishing
                    # signal for "this is actually a bare part/SKU code, not
                    # a description" is that a code is always ONE unspaced
                    # token ("4QL27-80101"), while a genuine description -
                    # caps or not - is almost always multiple words. Only
                    # reject when the remainder is a single word AND has no
                    # lowercase letter; two or more words survives either
                    # way.
                    if (
                        first_word
                        and not is_unit(first_word)
                        and not any(c.islower() for c in first_word)
                        and len(remainder_words) < 2
                    ):
                        glued = None
                if glued:
                    serial = glued.group(1)
                    desc = glued.group(2).strip()
                    serial_from_token = True
                    serial_printed = first[:glued.start(2)]

            # Fallback: the serial sits at the table's own detected SI/Sl No.
            # column position but isn't the row's first token — some layouts
            # put the description first, e.g. "Laptop Panel Cover | pcs | 1 |
            # 8473 | 1 | 1,800.00 | pcs | 1,800.00" (serial "1" is the 3rd
            # token). Without this, only the very first such row is kept —
            # every row after it has no recognisable item start, so it gets
            # folded into the first item's Description as a "continuation"
            # instead of starting its own item, silently merging several
            # distinct products into one garbled description.
            if serial is None and value_cols.get("SI") is not None:
                si_x = value_cols["SI"]
                for idx, w in enumerate(words):
                    t = w["text"].strip()
                    m = re.fullmatch(r"(\d{1,3})[.)]?", t)
                    if m and abs(w["x"] - si_x) < 150:
                        serial = m.group(1)
                        serial_word_idx = idx
                        serial_from_token = True
                        break

            # Fallback: a data row with no leading serial (scanned invoices
            # whose SI column is missing, or a layout with no SI column at
            # all). Recognise it as a real item either by an HSN code, or
            # (some layouts print no HSN on the item's own row at all - it's
            # on a separate row further down) by a genuine Amount value
            # sitting under that column - requiring HSN alone would miss the
            # item entirely and let it fall through into the next unrelated
            # row's description.
            # Synthesise a sequential serial. A charge line (freight/courier/
            # etc.) must NOT be swept in here — it has its own dedicated
            # handling further below that correctly sets Quantity/Rate/the
            # charge flag; this fallback would otherwise treat it as a
            # generic table item and lose all of that.
            # Also require a genuine, non-unit description word among the
            # row's tokens: a real item always names the product, while a
            # GST breakdown/tax-summary row or an unlabelled running-total
            # row ("QTY | 02 | Rs.4366.00") that slipped past
            # clean_table_rows has no description text of its own - at
            # most a bare unit word ("QTY"/"Nos") - and would otherwise be
            # mistaken for a second phantom item.
            # The Amount check (rather than any one of Quantity/Rate/Amount)
            # matters too: a genuine item line always states its line total,
            # while a wrapped-description continuation that merely has a
            # stray quantity/unit bleeding onto its own row ("Godown: Main
            # Location | 2.00 Nos") does not, and must stay folded into the
            # current item's description instead of being promoted into an
            # incomplete phantom item.
            # A rounding adjustment ("Rounded Off", "Less : Rounded Off (-)")
            # has real (non-unit) label text and a genuine Amount, so it
            # would otherwise pass every check above and get misfiled as a
            # purchased item worth a few paise/rupees - exclude it by name.
            # A tax-summary/footer row with its own real Amount - "Taxable
            # Amount  ₹56,888.00", "Total  ₹66,788.00" - has exactly the
            # same shape (real words, a genuine amount, no leading serial)
            # and was otherwise indistinguishable from a real item lacking
            # only its own Quantity/Rate, becoming a phantom item that then
            # wrongly routes the whole invoice to NEW TEMPLATE for
            # "missing" fields that were never a real line item's to begin
            # with. EXCLUDE_KW is the same footer/summary-keyword list the
            # continuation-line path below already uses for this exact
            # reason.
            # The HSN check is column-gated (not "any 4-10 digit token
            # anywhere in the row") for the same reason as row_has_values
            # below: a wrapped description can itself contain a bare number
            # that happens to be HSN-shaped - e.g. a part number OCR split
            # across two lines as "1000" + "Base-T..." (from
            # "1000Base-T...") lands the "1000" fragment under the
            # Description column, not HSN, and would otherwise start a
            # phantom new item out of a genuine continuation row.
            # An unlabelled CGST/SGST/IGST amount sitting on its own row
            # (e.g. a scanned page whose "CGST"/"SGST" text OCR'd into
            # nothing recognisable) has exactly the same shape the
            # fallback below looks for - a bare Amount-column value with
            # no serial - and would otherwise become a phantom second
            # item with fabricated Quantity/Rate once nothing else marks
            # it as tax data (see EXCLUDE_KW above, which can't help here
            # since the identifying word itself never made it into the
            # OCR text at all). Caught structurally instead: India's GST
            # rates are a fixed, small set of slabs - if this row's own
            # Amount-column value is (within a few paise, for rounding)
            # the CURRENTLY OPEN item's own Amount times one of the half-
            # rates (CGST/SGST split) or full rates (IGST) EXPECT to
            # apply, it's that item's own tax line, not a new item.
            tax_subline_amt = None
            if current_item and current_item.get("Amount") and value_cols:
                # Of the numbers bucketed under the Amount column, the one
                # sitting CLOSEST to that column's own x is the row's real
                # line amount - not merely the first one found: a row that
                # also carries a tax-amount cell left of it (Anakage's
                # "... 2,27,910.00 | 18% | 41,023.80 | 2,27,910.00", the
                # 41,023.80 being exactly 18% of the previous line) used to
                # have that tax cell read as THE amount, so a genuine second
                # item with its own full set of values was dismissed as a
                # tax line and folded into the item above it.
                best_gap = None
                for w in words:
                    t = w["text"].strip()
                    col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                    if col != "Amount":
                        continue
                    v = clean_number(t)
                    if v is None:
                        v = number_with_unit(t)
                    if v is None:
                        continue
                    gap = abs(w["x"] - value_cols["Amount"])
                    if best_gap is None or gap < best_gap:
                        best_gap = gap
                        tax_subline_amt = v
            looks_like_tax_subline = tax_subline_amt is not None and any(
                abs(tax_subline_amt - current_item["Amount"] * r / 100) < 0.5
                for r in (2.5, 5, 6, 9, 12, 14, 18, 28)
            )

            # Same bare-word shape as the "tax"-alone check further below,
            # but for the invoice's own "Total" row where OCR noise is worse
            # than a single dropped letter (the existing \btota\b check
            # below only catches that one case) - e.g. "Toia 300 Nos.
            # 1,735.00" (VSM Enterprises' own Total row, "Total" misread as
            # "Toia"). True only when the near-"total" word is the row's
            # SOLE alphabetic content (unit words like "Nos" don't count,
            # same as every other continuation-vs-item gate in this
            # function; a real multi-word description survives untouched)
            # AND no Rate/per value was found anywhere in the row - a
            # genuine item in this table layout always carries its own
            # per-unit Rate, only the invoice's own Total line omits it
            # (just Quantity + Amount). That second condition is what keeps
            # a real single-word item description (e.g. "Tool", also
            # edit-distance 2 from "total") from being rejected here.
            # Skipped as a whole row (not merely blocked from opening a new
            # item) so its "Toia" text also never bleeds into the CURRENT
            # item's Description as a folded continuation line.
            looks_like_total_word_row = (
                any(_is_total_like_word(t) for t in texts)
                and not re.search(
                    r"[A-Za-z]{3,}",
                    " ".join(
                        t for t in texts
                        if not _is_total_like_word(t) and not is_unit(t)
                    ),
                )
                and not any(
                    is_number(w["text"].strip().replace(",", ""))
                    and value_cols.get("Rate") is not None
                    and min(value_cols, key=lambda c: abs(w["x"] - value_cols[c])) == "Rate"
                    for w in words
                )
            )
            if looks_like_total_word_row:
                continue

            if (
                serial is None
                and value_cols
                and not looks_like_tax_subline
                and not any(k in lower for k in CHARGE_KW)
                and not any(k in lower for k in EXCLUDE_KW)
                and not re.search(r"round(?:ed)?[\s-]*off", lower)
                # "Total" is already in EXCLUDE_KW, but a scanned/photocopied
                # page can OCR-drop its trailing letter ("Tota") - e.g. this
                # exact row, "Nos | Tota | 1 | 2,600.00", is genuinely the
                # invoice's own Total row (quantity "1 Nos", amount
                # "2,600.00"), not a second line item. Word-boundary regex
                # (not a plain EXCLUDE_KW substring) specifically so this
                # doesn't also match "tota" buried inside an unrelated real
                # word (e.g. "Toyota").
                and not re.search(r"\btota\b", lower)
                # A bare "Tax 0/-" footer row (a vendor whose own tax line
                # has no "Amount"/"Rate" word for EXCLUDE_KW's "tax amount"/
                # "tax rate" to match - just the label and a value) is the
                # same shape as this gate exists to reject: label + value,
                # no real product name. Only when "tax" is the row's own
                # sole word (nothing else alphabetic survives once it's
                # removed) - a genuine multi-word continuation that happens
                # to mention tax ("Service Tax Audit Report") must still
                # pass through untouched.
                and not (
                    re.search(r"\btax\b", lower)
                    and not re.search(r"[A-Za-z]{3,}", re.sub(r"\btax\b", "", lower))
                )
                and (
                    any(
                        _hsn_token_value(t.replace(",", "")) is not None
                        and min(value_cols, key=lambda c: abs(w["x"] - value_cols[c])) == "HSN"
                        for w, t in zip(words, texts)
                    )
                    or row_has_amount(words)
                )
                and any(
                    re.search(r"[A-Za-z]{2,}", t) and not is_unit(t)
                    for t in texts
                )
                # An item whose Qty/Rate/Amount are printed on the line
                # BELOW its description - a "Serial Number: CN00HPF3..." /
                # "S/N: ..." / "Part No: ..." detail line carrying the row's
                # own HSN and price cells (Channel Four) - hasn't had its
                # values yet, so that detail line completes it (recovered by
                # the continuation branch below) rather than starting a
                # phantom second item of its own.
                and not (
                    current_item is not None
                    and current_item.get("Amount") is None
                    and re.match(
                        r"^\W*(serial|s/?n\b|sr\.?\s*no|imei|part\s*(no|number)|model)",
                        lower.strip(),
                    )
                )
            ):
                item_seq += 1
                serial = str(item_seq)


            if serial is not None:

                # A leading integer on a row that carries no item data is not
                # a new item — it is a wrapped description line (or an OCR
                # artefact such as "8GB" split into "8" + "GB"). Fold it into
                # the current item's description instead of starting a new one.
                cont_words = (
                    words[:serial_word_idx] + words[serial_word_idx + 1:]
                    if serial_from_token else words
                )
                # A genuine new item needs BOTH a real value (row_has_values)
                # AND real descriptive text naming the product - a row with
                # values but no description at all is exactly the shape of
                # the invoice's own grand-total line (e.g. "03 QTY  ₹
                # 10,797.00", no label on that row - the total quantity and
                # total amount, structurally identical to a genuine item's
                # own leading serial + amount). Without this, that total
                # row's bare "03" reads as a real serial (row_has_values
                # sees a genuine Amount) and becomes a standalone phantom
                # item with a blank Description.
                desc_clean = desc.strip()
                has_desc_text = (
                    desc_clean and not is_unit(desc_clean) and not is_number(desc_clean)
                ) or any(
                    w["text"].strip() and not is_unit(w["text"].strip())
                    and not is_number(w["text"].strip())
                    for w in cont_words
                )
                # The NEXT sequential serial + a real multi-word product name
                # (>= 3 words), after an item that already has its values,
                # opens the next item even though this row carries no values
                # of its own: its Qty/Rate/Amount are printed on the detail
                # line BELOW it (Channel Four's "2 USB MOUSE DELL MS116" /
                # "Serial Number: ... 84716060 2 ₹254.24 ₹508.48"). A wrapped
                # description fragment that merely starts with a digit
                # ("2 GB DDR4") has too few name words to qualify.
                starts_next_item = bool(
                    serial_from_token
                    and current_item is not None
                    and current_item.get("Amount") is not None
                    and serial.isdigit()
                    and int(serial) == item_seq + 1
                    and not row_has_values(cont_words)
                    and len({
                        m.lower()
                        for m in re.findall(
                            r"[A-Za-z]{2,}",
                            (desc or "") + " " + " ".join(w["text"] for w in cont_words),
                        )
                        if not is_unit(m)
                    }) >= 3
                )
                if (
                    serial_from_token
                    and current_item is not None
                    and not starts_next_item
                    and (not row_has_values(cont_words) or not has_desc_text)
                ):
                    # A digit-led row can still be page furniture, not a
                    # genuine wrapped description - e.g. a freelancer/
                    # service-call invoice's own numbered case-detail block
                    # below the one real billed line ("2 Name Jagdish
                    # Chandra", "6 BANK-ICICI", "7 A/C NO-..."). Same
                    # EXCLUDE_KW list used for the "no leading serial" new-
                    # item gate above - it has no leading serial here only
                    # because a case/detail number happens to look like one.
                    if any(k in lower for k in EXCLUDE_KW):
                        last_peelable_addition = None
                        continue
                    # descriptive_text (not a plain is_unit/is_number
                    # filter) so a word sitting under a recognised but
                    # unwanted column - Warranty, GST, IGST - is dropped
                    # here too, the same as it already is for every OTHER
                    # continuation-line path that calls it (e.g. Supreme
                    # Computers' own "Direct"/"Warranty <code>" Warranty-
                    # column values no longer bleed into the Description).
                    extra = descriptive_text(cont_words)
                    cont = (desc + " " + extra).strip() if extra else desc
                    cont = cont.strip()
                    # OCR often splits a size like "8GB" into a stray "8"
                    # (mistaken for a serial) + "GB..."; reattach the digit
                    # when the folded text starts with a size unit.
                    if cont and serial.isdigit() and re.match(
                        r"^(GB|TB|MB|KB)\b", cont, re.IGNORECASE
                    ):
                        cont = serial + cont
                    # The digits were never a serial number here - they open
                    # the printed text itself ("126NW TAFLON SLEEVE",
                    # "80LFWH4 60LFWH4", "8th", "3M WARRANTY").
                    elif (cont and serial_printed
                            and not is_unit(cont.split()[0])
                            and _digits_belong_to_text(words, serial_word_idx, value_cols)):
                        cont = serial_printed + cont
                    if cont:
                        current_item["Description"] += " " + cont
                    last_peelable_addition = None
                    continue

                if serial_from_token and serial.isdigit():
                    item_seq = int(serial)

                # This new item's own opening line may already be sitting,
                # wrongly, at the end of the PREVIOUS item's Description -
                # see last_peelable_addition's own comment above. Peel it
                # back off before that previous item is closed out below,
                # and hand it to THIS item as its lead-in instead (same
                # mechanism pending_lead_in already uses before the very
                # first item).
                if (
                    current_item
                    and last_peelable_addition
                    and current_item["Description"].endswith(last_peelable_addition)
                ):
                    remainder = current_item["Description"][
                        : -len(last_peelable_addition)
                    ].rstrip()
                    # Some vendors print the item's HSN CATEGORY name on the
                    # row with the serial/values (e.g. "Laptop ACCESSORIES
                    # (850440)", the HSN group's generic label, not a real
                    # item name) and wrap the item's own specific
                    # description onto the line AFTER it instead of before -
                    # the mirror image of the layout this peel-back exists
                    # for. That shape is unmistakable: the remainder is
                    # nothing but "<label> (<this item's own HSN>)" - never
                    # a genuine standalone item name on its own - so the
                    # text peeling would remove is actually this item's OWN
                    # real description, not the next item's opening line.
                    # Leave it in place instead of peeling it away.
                    hsn = (current_item.get("HSN") or "").strip()
                    is_hsn_category_label = bool(hsn) and remainder.endswith(f"({hsn})")
                    if not is_hsn_category_label:
                        current_item["Description"] = remainder
                        pending_lead_in = (
                            last_peelable_addition + " " + pending_lead_in
                        ).strip() if pending_lead_in else last_peelable_addition
                last_peelable_addition = None

                # Values printed in the MIDDLE of each description cell (Care
                # IT): the lines above this row belong partly to the item
                # before and partly to this one. The blank strip between the
                # two cells - wider than the line spacing inside a cell -
                # is where this item's text begins.
                if current_item and current_item.get("_lead") and not pending_lead_in:
                    lines = current_item.get("_cont") or []
                    gaps = [b[0] - a[0] for a, b in zip(lines, lines[1:])]
                    if gaps and max(gaps) > 1.5 * max(min(gaps), 1):
                        cut = gaps.index(max(gaps)) + 1
                        tail = " ".join(t for _y, t in lines[cut:])
                        if current_item["Description"].endswith(" " + tail):
                            current_item["Description"] = (
                                current_item["Description"][: -len(tail)].rstrip())
                            pending_lead_in = tail

                if current_item:

                    items.append(
                        current_item
                    )



                current_item = {

                    "SI": serial,

                    "Description": (pending_lead_in + " " + desc).strip() if pending_lead_in else desc,

                    "_lead": bool(pending_lead_in),
                    # "02KV9G": digits printed joined to the text, given back
                    # if this turns out to be a wrapped line, not an item.
                    "_digits": serial_printed if serial_printed[-1:].isalnum() else "",
                    "_cont": [],
                    # Where the description starts and which line it is on.
                    "_at": next(((w["x"], w["y"]) for w in words
                                 if re.search(r"[A-Za-z]{2}", w["text"])), None),

                    "HSN": None,

                    "Quantity": None,

                    "Rate": None,

                    "Amount": None,

                    # A freight/courier/shipping line printed WITH its own
                    # explicit serial number (e.g. "2 | Freight Charges |
                    # ... | 500.00") reaches here via the genuine-serial
                    # path above, bypassing the CHARGE_KW check further up
                    # that only guards the no-serial fallback - without
                    # tagging it here too, it's saved as a normal "Item"
                    # (Service First tries to match it as a real part, and
                    # it wrongly shows up as a selectable description on
                    # the Part Description Mapping screen).
                    "charge": (
                        any(k in lower for k in CHARGE_KW)
                        and not any(k in lower for k in ("total", "tax", "output"))
                    ),

                }
                pending_lead_in = ""

                if orphan_amount is not None and not items:
                    # The amount buffered above the first item's own row
                    # (see orphan_amount). Quantity/Rate are not printed on
                    # such a page, so it is one unit at that amount, like a
                    # flat charge line; anything the row itself carries
                    # overwrites these below.
                    current_item["Amount"] = orphan_amount
                    current_item["Quantity"] = 1
                    current_item["Rate"] = orphan_amount
                    orphan_amount = None


                numbers = []


                # When no serial token was consumed, the first token is real
                # data (e.g. the description), so include it.
                value_words = (
                    words[:serial_word_idx] + words[serial_word_idx + 1:]
                    if serial_from_token else words
                )
                # A Description+HSN/SAC pair OCR'd as one fused token with
                # no gap (see _split_glued_hsn_suffix) - split before the
                # column-assignment loop below so the normal per-token
                # logic places each half correctly.
                value_words = _split_glued_hsn_suffix(value_words, value_cols)

                # A grouped CGST/SGST/IGST tax breakdown (SAP Business One's
                # own GST-invoice shape - e.g. R-Logic) packs 3 Rate+Amount
                # sub-column pairs, plus a final Line Total, all past the
                # "IGST" partition anchor (see detect_table_columns) - 7
                # numeric tokens the nearest-column scheme can only ever
                # bucket as one indistinct "IGST" slot. Detected here (once
                # per row, not per token) by that exact token count, rather
                # than merely "an IGST column exists" - a simple format with
                # ONE bare IGST amount column (no CGST/SGST breakdown at
                # all) also sets that same "IGST" key, and must NOT go
                # through this positional remapping.
                gst3_tokens = []
                if value_cols.get("IGST") is not None:
                    gst3_tokens = sorted(
                        (w for w in value_words
                         if w["x"] >= value_cols["IGST"] - 40
                         and is_number(w["text"].strip())),
                        key=lambda w: w["x"],
                    )
                is_gst3_breakdown = len(gst3_tokens) == 7

                # A simpler, 2-way-only Central-Tax/State-Tax (CGST+SGST)
                # breakdown - no third IGST group at all, e.g. "HSN | CGST
                # % Amt | SGST % Amt | Amount" (Synaesthesia) - also packs
                # both groups past the same merged "IGST" partition anchor
                # (detect_table_columns has no separate slot for CGST vs
                # SGST), but unlike gst3_tokens above its own rate cells
                # print the "%" glued onto the digit ("9%"), which
                # is_number() rejects outright, so is_number()'s AMOUNT-only
                # filter above only ever finds 2 of this row's 4 real
                # tokens. Collected separately here (rate-or-amount shaped)
                # so a row with its OWN distinct "Amount" header (unlike
                # the gst3 case, where no such header exists) still has a
                # real Amount column to read - nothing below remaps Amount/
                # Total the way is_gst3_breakdown does.
                gst2_tokens = []
                if value_cols.get("IGST") is not None:
                    amount_x = value_cols.get("Amount")
                    gst2_tokens = sorted(
                        (w for w in value_words
                         if w["x"] >= value_cols["IGST"] - 40
                         # Unlike the gst3 case, this row's real Amount
                         # column sits further right as its OWN distinct
                         # anchor (a genuine "Amount" header word, not
                         # collapsed onto IGST - see the comment above) -
                         # exclude only that one value (the token sitting
                         # right under the Amount anchor itself), not
                         # anything merely nearer to Amount than to IGST -
                         # the SGST group's own rate/amount cells can
                         # easily sit past the midpoint between the two
                         # anchors while still genuinely belonging here.
                         and (amount_x is None or abs(w["x"] - amount_x) > 40)
                         and (is_number(w["text"].strip())
                              or re.fullmatch(r"\d{1,2}(?:\.\d+)?%",
                                               w["text"].strip()))),
                        key=lambda w: w["x"],
                    )
                # Both rate slots must be the two equal halves - "18% | 450.00 |
                # 1 | 450.00" is a price and a quantity, not a breakdown.
                is_gst2_breakdown = len(gst2_tokens) == 4 and (
                    gst2_tokens[0]["text"].strip().rstrip("%").strip()
                    == gst2_tokens[2]["text"].strip().rstrip("%").strip()
                )

                for word in value_words:


                    txt = word["text"].strip()


                    if is_unit(txt):

                        continue


                    # ------------------------------------------
                    # Column-aware assignment (preferred):
                    # place each token under its nearest column.
                    # ------------------------------------------

                    if value_cols:

                        col = min(
                            value_cols,
                            key=lambda c: abs(word["x"] - value_cols[c])
                        )

                        # A tightly-kerned PDF text layer can glue an ENTIRE
                        # row's worth of numeric cell values into ONE OCR/
                        # PDF-text token, space-separated but with no
                        # distinguishable per-value x-position at all (e.g.
                        # an Amazon invoice: "3,117.77 1 3,117.77 18% IGST
                        # 561.20 3,678.97" as a single word) - nearest-
                        # column matching can only ever place the WHOLE
                        # blob under one column, discarding the rest.
                        # Detected here by sub-part count (more space-
                        # separated parts than this row has known value
                        # columns to receive) AND the first few parts each
                        # individually looking number-shaped - a genuine
                        # Description that merely starts with a numeric
                        # magnitude (e.g. "1.5 MTR HDMI CABLE BLACK") has
                        # only ONE leading number followed by ordinary
                        # words, not several - and gated on landing nearest
                        # a genuine VALUE column (never Description/SI/HSN),
                        # so real description text is never reachable here
                        # regardless of its own wording. Split positionally:
                        # the known value columns (sorted left-to-right -
                        # e.g. Rate/UnitPrice, Quantity, Amount) take the
                        # first that-many parts in the same order; any
                        # leftover middle parts (typically a GST rate + tax
                        # type + tax amount, ahead of a final Line Total
                        # this schema has no field for) are scanned for a
                        # percentage-shaped token to recover the item's own
                        # tax rate, the same way ChargeRatePercent does for
                        # a charge line's own rate cell.
                        if col in ("Rate", "Quantity", "Amount", "Total"):
                            blob_parts = txt.split()
                            ordered = sorted(
                                (c for c in ("Rate", "Quantity", "Amount") if c in value_cols),
                                key=lambda c: value_cols[c],
                            )
                            if (
                                len(blob_parts) >= 5
                                and len(blob_parts) > len(ordered)
                                and sum(1 for p in blob_parts[:3] if is_number(p)) >= 2
                            ):
                                # A header whose Quantity column wasn't
                                # detected (only Rate/Amount known) leaves
                                # the blob's own "price qty net" triple
                                # mis-bucketed (qty landing in Amount).
                                # When the first three parts are numbers
                                # with price x qty = net, they ARE that
                                # triple - use them as such.
                                triple = [
                                    clean_number(p) if is_number(p) else None
                                    for p in blob_parts[:3]
                                ]
                                if (
                                    "Quantity" not in ordered
                                    and all(v is not None for v in triple)
                                    and abs(triple[0] * triple[1] - triple[2]) <= 0.02 * max(triple[2], 1)
                                ):
                                    for c, v in zip(("Rate", "Quantity", "Amount"), triple):
                                        if current_item.get(c) is None:
                                            current_item[c] = v
                                    ordered = []
                                for i, c in enumerate(ordered):
                                    if current_item.get(c) is None and is_number(blob_parts[i]):
                                        current_item[c] = clean_number(blob_parts[i])
                                for p in blob_parts[len(ordered):-1]:
                                    m = re.fullmatch(r"(\d{1,2}(?:\.\d+)?)\s*%", p)
                                    if m:
                                        current_item["TaxRatePercent"] = float(m.group(1))
                                        break
                                continue

                        # In a confirmed 3-way CGST/SGST/IGST breakdown (see
                        # is_gst3_breakdown above), the generic "Amount"
                        # anchor actually landed on the breakdown's own
                        # CGST-Amount sub-label (nothing on the header row
                        # said "Taxable" to lock the real Amount column
                        # there instead - see detect_table_columns), so a
                        # token nearest it is really a CGST/SGST/IGST
                        # sub-value, not the item's Amount - decoded
                        # positionally below instead, so discard it the same
                        # as a genuine IGST-zone token here. The item's real
                        # (pre-tax) Amount is the "Total" column instead.
                        if is_gst3_breakdown:
                            if col == "Total":
                                col = "Amount"
                            elif col == "Amount":
                                col = "IGST"

                        # A 4+ digit token whose nearest column is Quantity
                        # is almost never a genuine quantity (real order
                        # quantities run 1-3 digits) - it's an HSN/SAC code
                        # that landed a few pixels closer to the Quantity
                        # header than its own, likely because the data row's
                        # column boundary drifted slightly from the header
                        # row's. Reroute it before the distance tie-break
                        # locks it into the wrong column.
                        if (
                            col == "Quantity"
                            and "HSN" in value_cols
                            and _hsn_token_value(txt) is not None
                        ):
                            col = "HSN"


                        # A narrow Quantity column's own values (typically a
                        # bare 1-3 digit integer, sometimes "N.00") are often
                        # right-aligned within that column while the header
                        # LABEL text ("Quantity") is wide and left-anchored -
                        # so the value itself can land physically closer to
                        # the NEXT column's anchor (Rate/Amount) by just a
                        # handful of pixels (e.g. Viyona's own "1" quantity:
                        # 128px from its true Quantity anchor vs 123px from
                        # Rate - Rate wins the naive nearest-distance check
                        # by 5px, so the quantity is misfiled as Rate, then
                        # silently overwritten once the row's real Rate
                        # value arrives right after it, leaving Quantity
                        # blank). Reroute a near-tie back to Quantity when
                        # it's still unclaimed and the token itself is
                        # quantity-shaped (a plain integer or simple
                        # decimal, not a currency-formatted Rate/Amount).
                        if (
                            col in ("Rate", "Amount")
                            and "Quantity" in value_cols
                            and current_item.get("Quantity") is None
                            and re.fullmatch(r"\d{1,3}(\.\d{1,2})?", txt)
                            and abs(word["x"] - value_cols["Quantity"])
                            <= abs(word["x"] - value_cols[col]) + 40
                        ):
                            col = "Quantity"


                        # HSN / SAC code (4, 6 or 8 digits, optional letter -
                        # or the same digits printed with dot separators
                        # following the code's own chapter.heading.sub-
                        # heading structure, e.g. "84.73.3020" for what's
                        # really HSN 84733020 - _hsn_token_value strips the
                        # dots so the saved value always matches the plain
                        # digit form used everywhere else (SF lookup, other
                        # vendors' own printed HSN, etc.)).
                        hsn_val = _hsn_token_value(txt) if col == "HSN" else None
                        if hsn_val is not None:
                            current_item["HSN"] = hsn_val
                            continue


                        # A bare percentage ("18%") sitting nearest one of
                        # these columns is the line's GST RATE cell, not a
                        # quantity/price/amount - left to be parsed as a
                        # number below it overwrote the real Rate with 18
                        # (Anakage: Rate 18.0 against a 227,910 amount)
                        # whenever the table has no dedicated GST column to
                        # claim it.
                        if col in ("Quantity", "Rate", "Amount"):
                            pm = re.fullmatch(r"(\d{1,2}(?:\.\d+)?)\s*%", txt)
                            if pm:
                                pv = clean_number(pm.group(1))
                                if (pv is not None and 0 < pv <= 40
                                        and "TaxRatePercent" not in current_item):
                                    current_item["TaxRatePercent"] = pv
                                continue

                        if col in ("Quantity", "Rate", "Amount") and is_number(txt):
                            current_item[col] = clean_number(txt)
                            continue


                        # "600.00PCS" under "per": the Rate cell read together
                        # with its unit.
                        if col == "Per" and re.fullmatch(r"[\d,]+\.\d{2}\s*[A-Za-z]{2,5}\.?", txt):
                            current_item["Rate"] = number_with_unit(txt)
                            continue

                        # A number OCR glued to its unit ("3,800.00Pcs") under
                        # a value column: recover the number, drop the unit.
                        if col in ("Quantity", "Rate", "Amount"):
                            nwu = number_with_unit(txt)
                            if nwu is not None:
                                current_item[col] = nwu
                                continue
                            # Two numbers glued (taxable value + GST %):
                            # "900.0018.00" -> 900.00.
                            ldn = leading_number(txt)
                            if ldn is not None:
                                current_item[col] = ldn
                                continue


                        # A GST cell's combined amount+percent text (e.g.
                        # "₹ 684.00 (18%)") never parses as a plain number
                        # as a whole, so without this it fell straight
                        # through to the generic "free text becomes
                        # description" fallback below - corrupting the
                        # item's real Description with leaked price/tax
                        # text (sometimes landing mid-description, ahead of
                        # a wrapped second line, since this token is
                        # processed on the row's first physical line).
                        # Discarded outright, same as a stray Quantity/
                        # Rate/Amount number under another column. Same
                        # treatment for a full CGST/SGST/IGST breakdown
                        # (its own repeated Rate/Amount sub-columns, e.g.
                        # Bestech's "0.00% - 0.00% - 18.00% 892.37") - those
                        # land nearest the IGST partition anchor (see
                        # detect_table_columns), never a real description.
                        if col in ("GST", "IGST"):
                            # Some layouts print a CLEAN rate alone in this
                            # column (e.g. Sureworks' own "18.0%", no
                            # amount glued in) rather than the combined
                            # amount+percent blob this column usually
                            # holds - captured only when it parses as a
                            # plain, plausible GST percentage on its own,
                            # so the messy combined case above still falls
                            # through to being discarded exactly as before.
                            gm = re.fullmatch(r"(\d{1,2}(?:\.\d+)?)\s*%", txt)
                            if gm and "TaxRatePercent" not in current_item:
                                v = clean_number(gm.group(1))
                                if v is not None and 0 < v <= 40:
                                    current_item["TaxRatePercent"] = v
                            continue

                        # "Total" (a line's own incl-tax grand total, e.g. a
                        # vendor's own "Taxable Value | IGST % | IGST Amount
                        # | Total" breakdown) is never tracked separately
                        # from the pre-tax Amount this schema already saves -
                        # discarded the same unconditional way a GST/IGST
                        # cell is, rather than falling through to "free text
                        # becomes description" below purely because its own
                        # value doesn't even parse as a clean number (a
                        # comma OCR'd as a stray period glues two decimal
                        # points together, e.g. "2.360.00"). The
                        # is_gst3_breakdown remap above already turns a
                        # genuine Total-as-Amount case into "Amount" before
                        # reaching here, so this never discards that one.
                        if col == "Total":
                            continue

                        # Discount/Warranty are tracked only as partition
                        # anchors (see detect_table_columns), never read
                        # back as a field of their own - discarded
                        # unconditionally, not just when numeric. A
                        # Discount cell's own "0 %" never parses as a
                        # plain number (the "%" and the space both defeat
                        # is_number()), so without this it fell through
                        # to the generic "free text becomes description"
                        # case below anyway; Warranty's own value
                        # ("Direct", "On-site", ...) is never numeric at
                        # all, so it ALWAYS fell through there before this
                        # column even existed - e.g. Supreme Computers'
                        # own "GSAY0128Grandstream GWN7660E AX3000 Wi-Fi
                        # Direct 0 % 6 AP Warranty 35B04F0685" bled in
                        # both this way.
                        if col in ("Discount", "Warranty", "RateIncl"):
                            continue

                        # A bare unit word under the Quantity/Rate/Per/
                        # Amount/Total column ("1 set", "3,500.00 set") is
                        # the line's unit, not description text (1786.pdf:
                        # "CAN DRC 240 ROLLER KIT set set Import").
                        if (col in ("Quantity", "Rate", "Per", "Amount", "Total")
                                and txt.lower().strip(".,)") in _COLUMN_UNIT_WORDS):
                            continue

                        # Numbers under other columns are ignored; free
                        # text becomes description. A glued multi-money
                        # cluster (see is_glued_money_cluster) is never
                        # real description text either, even though it
                        # isn't a bare number itself - most often seen
                        # here when the row's real Rate/Price column has
                        # no anchor at all, so this token was never
                        # claimed by the dedicated Quantity/Rate/Amount
                        # handling above and would otherwise land here
                        # as if it were ordinary free text. A glued day+
                        # month+year date fragment (see
                        # _MONTH_YEAR_FRAGMENT_RE) is the same kind of leak,
                        # just from an unanchored date column instead of a
                        # money one (e.g. TRAVEL PLUS's own "Stay Date"
                        # column, never recognised as its own column at
                        # all).
                        if (
                            not is_number(txt)
                            and not is_glued_money_cluster(txt)
                            and not _MONTH_YEAR_FRAGMENT_RE.match(txt)
                        ):
                            current_item["Description"] += " " + txt

                        continue


                    # ------------------------------------------
                    # Fallback: no detected columns -> old heuristic
                    # ------------------------------------------

                    if is_hsn(txt):

                        current_item["HSN"] = txt

                        continue



                    if is_number(txt):

                        numbers.append({

                            "x":word["center_x"],

                            "value":clean_number(txt)

                        })

                        continue



                    # description continuation

                    current_item["Description"] += (
                        " " + txt
                    )

                # Decode the 3-way CGST/SGST/IGST breakdown positionally
                # (see is_gst3_breakdown/gst3_tokens above): CGST Rate, CGST
                # Amount, SGST Rate, SGST Amount, IGST Rate, IGST Amount,
                # then Line Total - the effective tax rate is always the
                # sum of the 3 rate slots (even indices 0/2/4); only one of
                # CGST+SGST vs IGST is ever non-zero on a real invoice (an
                # intra-state vs inter-state transaction), so summing all
                # three is correct either way without needing to know which.
                if is_gst3_breakdown:
                    rates = [clean_number(gst3_tokens[i]["text"]) for i in (0, 2, 4)]
                    current_item["TaxRatePercent"] = sum(r for r in rates if r is not None)

                # Decode the simpler 2-way CGST+SGST breakdown the same way
                # (see is_gst2_breakdown/gst2_tokens above): CGST Rate, CGST
                # Amount, SGST Rate, SGST Amount - the per-word loop above
                # already captured just the FIRST rate slot (index 0) as
                # TaxRatePercent (the generic bare-"%"-near-IGST-column
                # case a few lines up), which is only half the true
                # combined rate - this unconditionally overwrites it with
                # the correct sum of both slots.
                if is_gst2_breakdown:
                    rates = [
                        clean_number(gst2_tokens[i]["text"].rstrip("%").strip())
                        for i in (0, 2)
                    ]
                    current_item["TaxRatePercent"] = sum(r for r in rates if r is not None)

                # A row printing the same percentage twice, each followed by the
                # same tax amount ("9 % | 441.00 | 9 % | 441.00"), states the
                # CGST and SGST halves: the line's GST % is their sum. Only
                # taken when that percentage of the line's Amount is the
                # printed tax.
                halves = []
                cells = [w["text"].strip() for w in value_words]
                for a, b in zip(cells, cells[1:]):
                    pm = re.fullmatch(r"(\d{1,2}(?:\.\d+)?)\s*%", a)
                    if pm and float(pm.group(1)) and is_number(b):
                        halves.append((float(pm.group(1)), clean_number(b)))
                base = current_item.get("Amount")
                if (len(halves) == 2 and halves[0] == halves[1] and base
                        and halves[0][0] > 0
                        and abs(base * halves[0][0] / 100 - halves[0][1]) < 0.06):
                    current_item["TaxRatePercent"] = halves[0][0] * 2
                elif not 0 <= (current_item.get("TaxRatePercent") or 0) <= 40:
                    current_item.pop("TaxRatePercent")

                # -----------------------------
                # Assign numeric values (fallback, by order)
                # -----------------------------

                numbers.sort(
                    key=lambda x:x["x"]
                )


                if not value_cols and len(numbers) >= 3:


                    current_item["Quantity"] = (
                        numbers[0]["value"]
                    )


                    current_item["Rate"] = (
                        numbers[1]["value"]
                    )


                    current_item["Amount"] = (
                        numbers[-1]["value"]
                    )


                elif not value_cols and len(numbers) == 2:


                    current_item["Rate"] = (
                        numbers[0]["value"]
                    )


                    current_item["Amount"] = (
                        numbers[1]["value"]
                    )



            else:


                # ----------------------------------
                # Charge line / description continuation
                # ----------------------------------

                # A bare physical-dimension spec ("18.5\"") has no letters
                # either, so it fails the isalpha() check below same as a
                # leaked tax/summary number does - but its trailing inch
                # mark makes it unambiguous (a plain number or a percent
                # figure like "18%" never has one), so it can safely count
                # as real content without reopening the regression a
                # broader "any non-numeric token" rule caused earlier.
                has_text = (
                    any(c.isalpha() for c in row_text)
                    or any(_SIZE_SPEC_RE.match(w["text"].strip()) for w in words)
                    or any(
                        _PART_NO_RE.match(w["text"].strip())
                        and not _DATE_LIKE_RE.match(w["text"].strip())
                        for w in words
                    )
                )

                # "HSN/SAC-84733099" glued onto its own wrapped line (see
                # EXCLUDE_KW's "hsn/sac" entry above) is excluded from the
                # open item's Description on purpose, but the code itself is
                # real, PDF-stated data - a vendor with no dedicated HSN
                # table column has nowhere else to put it. Recover it onto
                # the still-open item so a genuine HSN value isn't lost
                # outright and mistaken for the template lacking one.
                if current_item is not None and "hsn/sac" in lower and not current_item.get("HSN"):
                    hsn_match = re.search(r"hsn\s*/\s*sac\D{0,3}(\d{4,8})", lower)
                    if hsn_match:
                        current_item["HSN"] = hsn_match.group(1)

                # "Freight / Courier & Handling Charges (TAXABLE)" is a charge;
                # the bracketed remark is not a tax row.
                is_charge = (has_text
                             and any(k in lower for k in CHARGE_KW)
                             and not any(k in re.sub(r"\(\s*(?:non[\s-]*)?taxable\s*\)", "", lower)
                                         for k in ("total", "tax", "output")))

                if is_charge:
                    # Same fused Description+HSN/SAC token as the generic
                    # item path above (see _split_glued_hsn_suffix) - a
                    # charge/freight line's own label and HSN/SAC code are
                    # exactly as prone to landing as one glued OCR word
                    # with no gap (this row has no Quantity/Rate at all,
                    # so there's even less visual separation between its
                    # only two populated cells than a normal item row).
                    words = _split_glued_hsn_suffix(words, value_cols)

                    def _val(t):
                        t = t.strip()
                        if is_number(t.replace(",", "")):
                            return clean_number(t)
                        v = number_with_unit(t)
                        if v is not None:
                            return v
                        v = leading_number(t)
                        if v is not None:
                            return v
                        # "Less : Rounding Off (-)0.10" - a parenthetical
                        # "(-)" immediately before the number is Indian-
                        # invoice shorthand for a negative/deduction amount
                        # (same idea as a trailing "/-" meaning "only",
                        # already handled by _strip_currency for an
                        # ordinary positive amount) - tried only as the
                        # very last resort, once every ordinary positive-
                        # number parse above has already failed, so it can
                        # never turn a genuine positive amount negative by
                        # mistake. Without this, a charge line shaped like
                        # this has no Amount at all, failing the mandatory-
                        # field gate and routing the whole invoice to NEW
                        # TEMPLATE over a rounding adjustment worth a few
                        # paise.
                        m = re.match(r"^\(-\)\s*([\d,]+(?:\.\d+)?)$", t)
                        if m:
                            n = clean_number(m.group(1))
                            return -n if n is not None else None
                        return None

                    amt = None
                    if value_cols and "Amount" in value_cols:
                        best = None
                        for w in words:
                            v = _val(w["text"])
                            if v is not None:
                                d = abs(w["x"] - value_cols["Amount"])
                                if best is None or d < best[0]:
                                    best = (d, v)
                        amt = best[1] if best else None
                    if amt is None:
                        nums = [_val(w["text"]) for w in words]
                        nums = [n for n in nums if n is not None]
                        amt = nums[-1] if nums else None

                    hsn = next((w["text"].strip() for w in words
                                if is_hsn_or_sac(w["text"].strip())), None)
                    # "2 COURIER" read as one word: the serial is not its name.
                    label = " ".join(
                        re.sub(r"^\d{1,2}[.)]?\s+(?=[A-Za-z]{4})", "", w["text"].strip())
                        for w in words
                        if (_val(w["text"]) is None
                            or re.match(r"\d{1,2}[.)]?\s+[A-Za-z]{4}", w["text"].strip())) and not is_hsn_or_sac(w["text"].strip())
                    ).strip() or "Freight"

                    # Some layouts print the charge's OWN GST rate as a
                    # separate cell on this same row (e.g. "Freight Outward
                    # 9968 | 18 | % | 120.00" - a bare number immediately
                    # followed by "%", not the HSN and not the Amount). The
                    # number itself is a valid _val() match, so the label-
                    # building comprehension above already excludes it from
                    # the description - it just isn't captured anywhere
                    # else otherwise, silently discarding a real, explicitly
                    # stated freight tax rate. Read straight from row_text
                    # (before that exclusion) rather than the words list, so
                    # it doesn't matter whether "18" and "%" arrived as one
                    # token or two.
                    charge_rate_match = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", row_text)
                    charge_rate = (
                        float(charge_rate_match.group(1)) if charge_rate_match else None
                    )

                    # A bare charge-keyword row with no number of its own,
                    # immediately after an already-open charge line (e.g.
                    # "Freight Charges" on one row, then a lone "Shipping"
                    # wrapping onto the very next row with no amount/HSN of
                    # its own) is that same charge's label wrapping onto a
                    # second line, not a second charge - fold it into the
                    # open charge's own Description instead of closing it
                    # out and opening an empty duplicate charge line (which
                    # then fails mandatory-field validation with no
                    # Quantity/Rate of its own).
                    if amt is None and current_item and current_item.get("charge"):
                        current_item["Description"] = (
                            current_item["Description"] + " " + label
                        ).strip()
                        last_peelable_addition = None
                        continue

                    if current_item:
                        items.append(current_item)
                    item_seq += 1
                    current_item = {
                        "SI": str(item_seq),
                        "Description": (pending_lead_in + " " + label).strip() if pending_lead_in else label,
                        "HSN": hsn,
                        "Quantity": 1, "Rate": amt, "Amount": amt,
                        "charge": True,
                        "ChargeRatePercent": charge_rate,
                    }
                    pending_lead_in = ""
                    last_peelable_addition = None
                    continue

                # "1007 PickUp Roller" / "1213", "... M2140/2170" / "/3170/3180":
                # a model number alone on the line right below the description
                # it belongs to. An HSN code, a "001" counter or a long serial
                # number is none.
                if (current_item and not has_text and not footer_started
                        and len(words) == 1 and current_item.get("_at")
                        and not current_item.get("charge")
                        and re.fullmatch(r"/?[1-9]\d{2,5}(?:/\d{3,5})*", row_text.strip())
                        and row_text.strip() != str(current_item.get("HSN") or "")
                        and -30 <= words[0]["x"] - current_item["_at"][0] <= 120):
                    last_y = max([current_item["_at"][1]]
                                 + [y for y, _t in current_item.get("_cont") or []])
                    if 0 < words[0]["y"] - last_y <= 90:
                        model = row_text.strip()
                        current_item["Description"] = (
                            current_item["Description"].rstrip()
                            + ("" if model[0] == "/" else " ") + model)
                        current_item.setdefault("_cont", []).append((words[0]["y"], model))
                        continue

                # "(LECS case id:INS/2026/09/05-" / "882074)": the digits close
                # a bracket the description opened on the line above.
                if (current_item and not has_text and not footer_started
                        and re.fullmatch(r"[\d/\-]+\)", row_text.strip())
                        and current_item["Description"].count("(")
                        > current_item["Description"].count(")")):
                    tail = current_item["Description"].rstrip()
                    current_item["Description"] = (
                        tail + ("" if re.search(r"[\w/]-$", tail) else " ")
                        + row_text.strip())
                    current_item.setdefault("_cont", []).append((words[0]["y"], row_text.strip()))
                    continue

                if (current_item and has_text and not footer_started
                        and not any(k in lower for k in EXCLUDE_KW)
                        and not any(k in lower for k in CHARGE_KW)
                        and not re.search(r"\btota\b", lower)
                        and not (
                            re.search(r"\btax\b", lower)
                            and not re.search(r"[A-Za-z]{3,}", re.sub(r"\btax\b", "", lower))
                        )):
                    # A scanned/garbled image can split one logical item
                    # row across several OCR rows, with the Quantity/Rate/
                    # Amount figures landing on a row that has no
                    # recognisable serial of its own and so falls through
                    # to here as plain description continuation. Recover
                    # any of those columns this item is still missing
                    # before appending the row as description text -
                    # only a token tight against a value column's own
                    # x-position qualifies, so a part number or size that
                    # happens to be numeric but sits elsewhere on the row
                    # isn't mistaken for it.
                    recovered_value = False
                    if value_cols:
                        for w in words:
                            t = w["text"].strip()
                            # The HSN/SAC cell can sit on the same detail
                            # line as the price cells ("Serial Number: ...
                            # 84716040 ₹508.47 ₹1,016.94") - recovered like
                            # the numeric columns are, only when this item
                            # still has none.
                            if not current_item.get("HSN") and current_item.get("Amount") is None:
                                hv = _hsn_token_value(t.replace(",", ""))
                                if (hv is not None and "HSN" in value_cols
                                        and min(value_cols, key=lambda c: abs(w["x"] - value_cols[c])) == "HSN"):
                                    current_item["HSN"] = hv
                                    continue
                            if not is_number(t):
                                continue
                            col = min(value_cols, key=lambda c: abs(w["x"] - value_cols[c]))
                            if (
                                col in ("Quantity", "Rate", "Amount")
                                and current_item.get(col) is None
                                and abs(w["x"] - value_cols[col]) < 150
                            ):
                                current_item[col] = clean_number(t)
                                recovered_value = True
                    content = descriptive_text(words)
                    if content:
                        current_item["Description"] += " " + content
                        current_item.setdefault("_cont", []).append((words[0]["y"], content))
                    # Only a plain, non-parenthetical, non-"label: value",
                    # multi-WORD text-only row is ever a candidate to be
                    # peeled back onto a LATER item as its own lead-in (see
                    # last_peelable_addition's comment near pending_lead_in
                    # above). One that also carried a real Quantity/Rate/
                    # Amount for THIS item, or a "(...)" clarifying suffix,
                    # definitely belongs here. So does a "Serial No.:"/
                    # "S/N:"/etc. reference line (e.g. Bestech's own "S/N:
                    # IN0HH6MPB8TFC66J039U", right below its Dell monitor,
                    # immediately followed by an unrelated "COURIER CHARGES"
                    # item) - a colon-introduced attribute line is always
                    # describing whatever item precedes it, never a new
                    # item's own opening name. Same for a bare single word
                    # (e.g. Bestech's own "cable", the tail of "HP PRO BOOK
                    # 440 G8 LAPTOP DISPLAY / cable" wrapping onto its own
                    # line, immediately followed by an unrelated "COURIER
                    # CHARGES" item) - a genuine new item's opening name, if
                    # it needed to wrap onto its own line at all, is almost
                    # always more than one word; a lone leftover word is far
                    # more likely the tail of whatever came before it.
                    last_peelable_addition = (
                        content
                        if (
                            content
                            and not recovered_value
                            # The peel-back this feeds (see its own comment
                            # near current_item["Description"].endswith(...)
                            # below) exists ONLY for a vendor whose values sit
                            # in the MIDDLE of a wrapped description cell, so
                            # the current item's own Amount is still unknown
                            # at this point. When this item's row already
                            # carried its own serial + values (Amount already
                            # set well before this line), this continuation
                            # is a genuine TRAILING spec line of THIS item
                            # (e.g. "MOTHERBOARD ... 9,800.00" / "HP 280 PRO
                            # G6 MICROTOWER PC RCTO" right below it) - never
                            # the next item's opening name, so it must not be
                            # peeled away from it.
                            and current_item.get("Amount") is None
                            and not content.startswith("(")
                            and ":" not in content
                            and len(content.split()) > 1
                            # a serial/ID line ("112540108037, Warranty") is
                            # never a next item's opening name: it needs two
                            # real words
                            and len(re.findall(r"[A-Za-z]{3,}", content)) >= 2
                        )
                        else None
                    )
                elif (current_item is None and has_text
                        and not any(k in lower for k in EXCLUDE_KW)
                        and not any(k in lower for k in CHARGE_KW)):
                    content = descriptive_text(words)
                    if content:
                        pending_lead_in = (
                            pending_lead_in + " " + content
                        ).strip() if pending_lead_in else content



        if current_item:

            items.append(
                current_item
            )

        # Last-resort fallback: a flat single-charge invoice whose item
        # table has no per-row description text at all - the charge's own
        # name lives entirely in the column HEADER (e.g. THE PROFESSIONAL
        # COURIERS: "...Total Courier Charges | CGST @9% | SGST @9% |
        # Total" over one lone data row of bare numbers, "1622.00 | 243.30
        # | 1,865.30 | 167.88 | 167.88 | 2,201.06", no letters anywhere on
        # it). Every row here already failed the main loop above for
        # exactly that reason: the header/tax row has no leading serial
        # (skipped as a tax row further up), and the data row fails the
        # item-start gate's own "needs real description text" check (the
        # SAME check, for the opposite reason - no letters at all). Only
        # ever attempted when NOTHING else produced a single item, so an
        # ordinary invoice - which always carries its own item-level
        # description text - is completely unaffected by this; it can only
        # ever turn a genuine "0 items" result into 1, never change an
        # already-produced item.
        if not items and value_cols.get("Amount") is not None:
            # Prefer "Amount" itself over "Total": detect_table_columns can
            # now resolve them to two genuinely DIFFERENT columns (pre-tax
            # subtotal vs. final grand total) - Amount is always the one
            # actually wanted here, "Total" is only a fallback for a layout
            # where no distinct subtotal column was ever found at all.
            target_x = value_cols.get("Amount", value_cols.get("Total"))
            label_words = []
            data_row_words = None
            hsn_val = None
            # clean_table_rows already strips the table's own header row
            # (that's its job) by the time `table_rows` reaches here - but
            # that header row is exactly where this fallback's label text
            # lives, so it needs the PRE-clean rows instead. Falls back to
            # the (already-cleaned) `table_rows` itself when the caller
            # doesn't supply raw_table_rows, so this never breaks if called
            # from anywhere else with the older 2-argument signature.
            source_rows = raw_table_rows if raw_table_rows is not None else table_rows
            # First pass: pick out the one all-numeric data row and the
            # standalone HSN-caption row.
            label_row_word_lists = []
            for row in source_rows:
                row_words = [w for w in row if w["text"].strip()]
                if not row_words:
                    continue
                if (
                    data_row_words is None
                    and len(row_words) >= 2
                    and all(is_number(w["text"].strip().replace(",", "")) for w in row_words)
                ):
                    data_row_words = row_words
                    continue
                if len(row_words) == 1:
                    hsn_m = re.fullmatch(
                        r"(?i)hsn\s*/?\s*(?:sac)?\s*[-:]?\s*(\d{4,10})",
                        row_words[0]["text"].strip(),
                    )
                    if hsn_m:
                        hsn_val = hsn_m.group(1)
                        continue
                # Every other row is the header - which, unlike this
                # invoice's single data row, can legitimately span 2+
                # physical OCR rows ("Total Courier" on one line, its own
                # continuation "Charges" directly below it) - so label text
                # isn't limited to whichever one row happens to mention
                # "cgst"/"sgst" itself.
                label_row_word_lists.append(row_words)
            for row_words in label_row_word_lists:
                label_words.extend(
                    w["text"] for w in row_words
                    if abs(w["x"] - target_x) < 150
                )
            label = " ".join(label_words).strip()
            amount_val = None
            if data_row_words:
                best_gap = None
                for w in data_row_words:
                    v = clean_number(w["text"])
                    if v is None:
                        continue
                    gap = abs(w["x"] - value_cols["Amount"])
                    if best_gap is None or gap < best_gap:
                        best_gap = gap
                        amount_val = v
            if label and amount_val:
                items.append({
                    "SI": 1,
                    "Description": label,
                    "HSN": hsn_val,
                    "Quantity": 1,
                    "Rate": amount_val,
                    "Amount": amount_val,
                    "summary_line": True,
                })

        # A "next serial + name words" row that never received any value of
        # its own was really a wrapped description line whose leading digits
        # only looked like the next serial ("2 PORT SERAIL CARD", or the
        # amount's own tail "02KV9G Dell Latitude ..."): fold it back into
        # the item above instead of leaving an empty phantom line.
        folded = []
        for item in items:
            if (
                folded
                and item.get("Amount") is None
                and item.get("Quantity") is None
                and item.get("Rate") is None
                and not item.get("charge")
            ):
                folded[-1]["Description"] = (
                    folded[-1]["Description"] + " " + item.get("_digits", "") + item["Description"].strip()
                ).strip()
                continue
            folded.append(item)

        # The mirror case: an item with NO Description at all (its own row
        # had no serial and fell through the "orphan value row" fallback -
        # e.g. a degraded scan where the real item's Rate/Amount cells OCR'd
        # onto their own separate line, a line with no product name of its
        # own to show) is never a genuine standalone line - it is leftover
        # data belonging to whichever real item follows it. Merge its
        # Quantity/HSN/Rate/Amount into the NEXT item's still-blank fields
        # (never overwriting a value that item already has from its own
        # row) and drop it, rather than leaving a phantom extra line with
        # a blank Description that would only fail mandatory-field
        # validation anyway. Only when a next item actually exists -
        # otherwise there is nothing to merge into, so it is left alone
        # rather than silently discarding data.
        merged = []
        for idx, item in enumerate(folded):
            is_blank_desc = not (item.get("Description") or "").strip()
            has_next = idx + 1 < len(folded)
            if is_blank_desc and not item.get("charge") and has_next and not folded[idx + 1].get("charge"):
                nxt = folded[idx + 1]
                for key in ("HSN", "Quantity", "Rate", "Amount"):
                    if nxt.get(key) is None and item.get(key) is not None:
                        nxt[key] = item[key]
                # This orphan row has no HSN/Quantity/Rate of its own either
                # (nothing else to identify it except a bare money figure) -
                # on a table too garbled to separate "Rate (Incl. of Tax)"
                # from "Amount" into two distinct detected columns, the
                # next item's own "Amount" is really just whichever value
                # landed nearest the one detected money column, which can
                # easily be the wrong one of the two. This orphan value,
                # printed on its own stray line, is the more reliable of
                # the two - take it over the next item's own guess rather
                # than only filling a gap.
                if (
                    item.get("Amount") is not None
                    and item.get("HSN") is None
                    and item.get("Quantity") is None
                    and item.get("Rate") is None
                    and nxt.get("Amount") != item.get("Amount")
                ):
                    nxt["Amount"] = item["Amount"]
                continue
            merged.append(item)
        folded = merged
        items = folded

        # Cleanup

        for seq, item in enumerate(items, start=1):

            # Service First's own registered part text (matched against in
            # service_api._apply_hsn_map) keeps serials/alternate P/N codes
            # inline that the noise-stripping below removes for display -
            # save the fully row-merged text now, before any of it runs, so
            # that exact-string match still has the best chance of lining up
            # with SF's own wording instead of silently losing it to cleanup
            # noise-removal that SF's side was never applying.
            item["_description_raw"] = item.get("Description", "")
            item.pop("_lead", None)
            item.pop("_cont", None)
            item.pop("_digits", None)
            item.pop("_at", None)

            # Device serial numbers ("Serial Number:CN05NT8RPRC00626041SA08",
            # "S/N: CN-0657PN-64180-...") are never part of the item's name:
            # drop each label + its value, keeping the product text.
            before = item["Description"]
            item["Description"] = _SERIAL_NO_RE.sub(
                lambda m: " " if re.search(r"\d", m.group("val")) else m.group(0),
                before,
            )
            if item["Description"] != before:
                # ...and the brackets or comma that held only the serial.
                item["Description"] = re.sub(
                    r",\s+(?=,)", "", re.sub(r"\(\s*\)", " ", item["Description"]))
            # Unlabelled Dell service-tag serials ("CN-05NT8R-PRC00-627-08LI-A08").
            item["Description"] = _DELL_TAG_RE.sub(" ", item["Description"])
            # Unlabelled bare serial lists ("3ZXRTD4 / 59YRTD4 / HT2S7D4 /").
            # A list labelled as the part number ("Dell P/N: 01K2CF / RJ40G")
            # is part of the name.
            item["Description"] = _BARE_SERIAL_LIST_RE.sub(
                lambda m: m.group(0) if re.search(
                    r"(?i)(?:\bp\s*/\s*n|\bpart\s*(?:no|number)|\bmodel)\W*(?:no\W*)?$",
                    m.string[:m.start()]) else " ",
                item["Description"])
            # Misdetected column boundary carrying the row's own Sl.No. +
            # table rule into the start of the Description cell.
            item["Description"] = _LEADING_SL_NO_PIPE_RE.sub("", item["Description"])
            # Unit/Rate column reprinted inline, splitting the item's name
            # from its own continuation/spec line.
            item["Description"] = _UOM_AMOUNT_CLUSTER_RE.sub(" ", item["Description"])
            # A "FY<year-range>" financial-year marker glued to its
            # surrounding text on a continuation/spec line.
            item["Description"] = _FY_YEAR_GLUED_RE.sub(" ", item["Description"])
            # Rental period / PO cross-reference / validity-till boilerplate
            # restated inline in the Description (common on rental/lease
            # invoices) - administrative noise, never the item's own name.
            item["Description"] = _RENTAL_CHARGES_PERIOD_RE.sub(" ", item["Description"])
            item["Description"] = _REF_PO_RESTATEMENT_RE.sub(" ", item["Description"])
            item["Description"] = _VALIDITY_TILL_RE.sub(" ", item["Description"])
            # A restated end-customer "CLIENT NAME -" marks a rental invoice
            # layout rare enough (see _CLIENT_NAME_PRESENT_RE's own comment)
            # that the item's genuine product name can be isolated: strip
            # the leading "<ref>/<ref> <date>" pair, everything from
            # "CLIENT NAME" onward, and the bare asset tag immediately
            # before it.
            if _CLIENT_NAME_PRESENT_RE.search(item["Description"]):
                item["Description"] = _LEADING_REF_DATE_RE.sub("", item["Description"])
                item["Description"] = _CLIENT_NAME_ONWARD_RE.sub("", item["Description"])
                item["Description"] = _TRAILING_ASSET_TAG_RE.sub("", item["Description"])

            item["Description"] = re.sub(
                r"\s+",
                " ",
                item["Description"]
            ).strip()

            # Renumber serials sequentially in row (invoice) order so a
            # mis-read serial ("18") cannot propagate into Line No. downstream
            # (Line_No = SI * 10000).
            item["SI"] = seq

            # A charge line (freight/courier/shipping/...) that reached
            # "Item" creation via its OWN printed serial number (e.g. "2 |
            # Freight Charges | 996532 | 200.00") only ever gets its flat
            # Amount filled from the row's own columns - unlike the
            # dedicated no-serial charge path further above, nothing here
            # states a per-unit Rate or a Quantity, so both stay None and
            # the line fails mandatory Quantity/Direct Unit Cost validation
            # even though the invoice states its amount perfectly clearly.
            # A flat charge is conceptually "1 unit costing the stated
            # amount" - default it the same way the dedicated path already
            # does, rather than leaving it incomplete.
            if item.get("charge") and item.get("Amount") is not None:
                if item.get("Quantity") is None:
                    item["Quantity"] = 1
                if item.get("Rate") is None:
                    item["Rate"] = item["Amount"]

            # A genuine Item line (not a charge) with no Quantity cell read
            # at all - some vendor layouts (Supreme Computers, e.g.) print
            # only a bare unit word ("Nos.") with no leading quantity
            # figure when it's a single unit, relying on that alone rather
            # than ever printing "1". Only inferred when the invoice's own
            # arithmetic already proves it: Rate and Amount both present
            # and EQUAL is only possible at Quantity 1 (Rate * Qty =
            # Amount) - derived from the PDF's own stated numbers, not a
            # guessed constant, so it can never contradict what's actually
            # printed.
            elif (
                item.get("Quantity") is None
                and item.get("Rate") is not None
                and item.get("Amount") is not None
                and item["Rate"] == item["Amount"]
            ):
                item["Quantity"] = 1

        return items

    # A trailing page/sequence marker on a label ("REVERSEPAGE1",
    # "FORWARDPAGE-Z"). A letter misread for a digit only counts after a
    # dash/space, so an ordinary word's own last letter is never stripped.
    _TRAILING_SEQ_MARKER_RE = re.compile(
        r"(?:[\s\-]*[0-9]{1,2}|[\s\-]+[OIZSBGL])\s*$", re.IGNORECASE)

    _GST_SLABS = (5, 12, 18, 28, 40)

    def _extract_repeated_total_item(self, rows):
        """Fallback for a page with no item table whose amounts sit in a
        vertical "<label> <amount>" summary: charge rows, "TOTAL",
        surcharge rows (e.g. fuel), a second "TOTAL" (the pre-tax value),
        CGST/SGST rows, "GRAND TOTAL".

        Charge rows differing only by a trailing page number are summed into
        one line; a surcharge on their TOTAL is not a line of its own but is
        shared over them in proportion to their value. The lines are used only
        when they add up exactly to the printed pre-tax TOTAL - otherwise a
        single line carrying that TOTAL is returned, so the purchase lines
        always tally with the PDF. Returns None when the shape is absent."""
        sections = [[]]     # labelled rows, split at each bare "TOTAL"
        totals = []
        grand_total_seen = False
        # Text well left of the summary block (more than half its own width
        # before the "TOTAL" caption) is unrelated content sharing the row,
        # e.g. a "For <company>" signature.
        left_limit = min(
            (row[i]["x"] - (row[-1]["right"] - row[i]["x"]) / 2
             for row in (sorted(r, key=lambda w: w["x"]) for r in rows)
             for i in range(len(row) - 1)
             if row[i]["text"].strip().lower() == "total"),
            default=0,
        )
        # Likewise text right of the amounts, e.g. a handwritten G/L code.
        right_limit = max(
            (row[i + 1]["right"]
             for row in (sorted(r, key=lambda w: w["x"]) for r in rows)
             for i in range(len(row) - 1)
             if row[i]["text"].strip().lower() == "total"),
            default=float("inf"),
        )
        for row in rows:
            texts = [w["text"].strip() for w in sorted(row, key=lambda w: w["x"])
                     if w["text"].strip() and w["right"] >= left_limit
                     and w["x"] < right_limit]
            if not texts:
                continue
            if "grandtotal" in "".join(texts).lower().replace(" ", ""):
                grand_total_seen = True
                break
            if len(texts) < 2 or not re.fullmatch(r"[\d,]+(?:\.\d+)?", texts[-1]):
                continue
            amt = float(texts[-1].replace(",", "") or 0)
            if not amt:
                continue
            label = " ".join(texts[:-1])
            if label.lower() == "total":
                totals.append(amt)
                sections.append([])
            else:
                sections[-1].append((label, amt))
        if not (grand_total_seen and len(totals) >= 2):
            return None

        taxable = totals[-1]
        lines, names = {}, {}
        for label, amt in sections[0]:
            base = (self._TRAILING_SEQ_MARKER_RE.sub("", label).strip() or label).upper()
            # "REVERSE PAGE-1" and "REVERSEPAGE-2" are the same charge.
            base = names.setdefault(re.sub(r"\s", "", base), base)
            lines[base] = lines.get(base, 0.0) + amt
        surcharge = sum(a for section in sections[1:-1] for _, a in section)
        base_total = sum(lines.values())
        if surcharge and base_total:
            lines = {k: round(a + surcharge * a / base_total, 2) for k, a in lines.items()}
            # A paisa lost to rounding goes on the last line.
            last = list(lines)[-1]
            lines[last] = round(
                lines[last] + base_total + surcharge - sum(lines.values()), 2)
        if (not sections[0] or abs(sum(a for _, a in sections[0]) - totals[0]) >= 0.01
                or abs(sum(lines.values()) - taxable) >= 0.01):
            lines = {"TOTAL": taxable}

        # The tax labels on a poor scan can be unreadable, so the rate comes
        # from the arithmetic: the tax rows against the pre-tax TOTAL.
        tax_pct = sum(a for _, a in sections[-1]) / taxable * 100
        gst_rate = next((r for r in self._GST_SLABS if abs(tax_pct - r) < 0.02), None)

        def squash(s):
            return re.sub(r"[^A-Z0-9]", "", str(s).upper())

        wording = {squash(k): v for k, v in
                   (config_store.load_config().get("summary_line_descriptions") or {}).items()}

        items = []
        for i, (label, amt) in enumerate(lines.items(), start=1):
            item = {
                "SI": i,
                "Description": wording.get(squash(label)) or re.sub(
                    r"(?<=[A-Z])(PAGE|CHARGE)", r" \1", label).title(),
                "HSN": None,
                "Quantity": 1,
                "Rate": round(amt, 2),
                "Amount": round(amt, 2),
                "summary_line": True,
            }
            if gst_rate:
                item["TaxRatePercent"] = gst_rate
            items.append(item)
        return items

    def detect_table_columns(self, table_rows):
        """
        Detect invoice table column positions dynamically.
        Returns pixel X positions of each column.
        """

        columns = {}

        if not table_rows:
            return columns

        # ------------------------------------------
        # Find Header Row
        # ------------------------------------------
        header_row = None

        HEADER_KEYWORDS = [
            "description",
            "goods",
            "hsn",
            "sac",
            "qty",
            "quantity",
            "rate",
            "amount",
            "disc",
            "discount",
            "per",
            "unit",
            "si",
            "sl",
            "sr",
            "no",
            # multi-row / tax-style headers (e.g. Sainath layout)
            "name",
            "product",
            "service",
            "particular",
            "taxable",
            "value",
            "igst",
            "cgst",
            "sgst",
            "total",
            "price",
            "warranty",
        ]

        def _is_data_tok(t):
            t = t.replace(",", "")
            return bool(re.search(r"\d\.\d", t)) or bool(re.fullmatch(r"\d{3,}", t))

        # A column header can span several stacked rows — e.g.
        #   "Name of Product / Service | HSN / SAC | Taxable Value | IGST"
        #   "Qty | Rate | % | Total"
        #   "Amount"
        # Merge the leading label rows (header keywords, no data values) into
        # one combined header so every column label is seen. Single-row
        # headers (the common case) merge to just that one row.
        merged = []
        for row in table_rows:
            text = " ".join(w["text"].lower() for w in row)
            has_kw = any(k in text for k in HEADER_KEYWORDS)
            has_data = any(_is_data_tok(w["text"]) for w in row)
            if has_kw and not has_data:
                merged.extend(row)
            elif merged:
                break            # first data row -> header block ended
            # else: skip leading non-header rows until the header starts

        if merged:
            header_row = merged
        else:
            best_score = 0
            for row in table_rows:
                text = " ".join(w["text"].lower() for w in row)
                score = sum(1 for key in HEADER_KEYWORDS if key in text)
                if score > best_score:
                    best_score = score
                    header_row = row

        if header_row is None:
            return columns

        # ------------------------------------------
        # Sort left -> right
        # ------------------------------------------

        header_row = sorted(
            header_row,
            key=lambda w: w["x"]
        )

        # ------------------------------------------
        # Detect Columns
        # ------------------------------------------

        amount_locked = False   # "Taxable Value" wins the Amount column

        # A "Rate" caption is not always the unit price: stacked under "GST"
        # it is the tax rate, and with "(Incl. of Tax)" under it, the price
        # including tax. Only set aside when another plain "Rate"/"Price"
        # heading is there to be the unit price.
        def _stacked(a, b):
            """b sits directly above/below a, over the same column."""
            return (a is not b
                    and 5 < abs(a.get("y", 0) - b.get("y", 0)) < 130
                    and a["x"] < b.get("right", b["x"])
                    and b["x"] < a.get("right", a["x"]))

        price_heads = [w for w in header_row
                       if re.fullmatch(r"(?i)(unit\s*)?(rate|price)\.?", w["text"].strip())]
        gst_rate_heads = [
            w for w in price_heads
            if any(_stacked(w, o) and re.search(r"(?i)gst", o["text"]) for o in header_row)]
        incl_heads = [
            w for w in price_heads
            if w not in gst_rate_heads
            and any(_stacked(w, o) and re.search(r"(?i)\bincl", o["text"]) for o in header_row)]
        others = [w for w in header_row
                  if re.search(r"(?i)rate|price", w["text"])
                  and w not in gst_rate_heads and w not in incl_heads]
        if not others:
            gst_rate_heads = incl_heads = []

        for word in header_row:

            txt = word["text"].lower().replace(".", "").strip()

            if any(word is w for w in gst_rate_heads):
                continue              # its own "GST" caption is the column
            if any(word is w for w in incl_heads):
                columns["RateIncl"] = word["x"]
                continue

            x = word["x"]

            if txt in ("si", "sl", "sr"):
                columns["SI"] = x

            elif txt == "no":
                columns.setdefault("SI", x)

            elif "description" in txt:
                columns["Description"] = x

            elif (txt in ("goods", "particulars", "particular")
                  or "name" in txt or "product" in txt):
                columns.setdefault("Description", x)

            elif "hsn" in txt:
                columns["HSN"] = x
                # A scanned page with no visible gap between adjacent
                # headers can OCR-merge two labels into one token (e.g.
                # "HSN/SACQuantity", HSN and Quantity glued together with
                # nothing between them) - the elif chain only ever
                # classifies a token as ONE column, so "Quantity" would
                # otherwise never get an anchor at all, and its row values
                # have nowhere to attach for the rest of the document.
                # Same x as HSN (the true split point is unknown) is still
                # far better than no anchor at all; setdefault so a later,
                # separately-printed "Quantity" header (the normal case)
                # always wins over this approximation.
                if "qty" in txt or "quantity" in txt:
                    columns.setdefault("Quantity", x)

            elif "sac" == txt:
                columns.setdefault("HSN", x)

            elif "qty" in txt or "quantity" in txt:
                columns["Quantity"] = x

            elif "rate" in txt or "price" in txt:
                # A grouped CGST/SGST/IGST breakdown repeats its own "Rate"
                # sub-label once per tax group (e.g. Bestech: base Rate,
                # then CGST Rate, SGST Rate, IGST Rate, four occurrences
                # total) - only the FIRST (base, leftmost) one is the real
                # per-unit Rate column; setdefault so a later repeat can
                # never drag this anchor rightward onto a tax sub-column,
                # which would then misattribute every token in the row by
                # nearest-x distance (scrambling Quantity along with it -
                # see extract_items' value recovery, which reads off this
                # same anchor).
                columns.setdefault("Rate", x)

            elif txt == "per":
                columns["Per"] = x

            elif "disc" in txt:
                columns["Discount"] = x

            elif "warranty" in txt:
                # A non-numeric column (e.g. Supreme Computers' own
                # "Warranty" column, valued "Direct"/"On-site" per row) -
                # kept only as a partition anchor (see extract_items'
                # value_cols, same idea as IGST/CGST/SGST below) so its own
                # value never bleeds into the item's Description the way
                # "GSAY0128Grandstream GWN7660E AX3000 Wi-Fi Direct 0 % 6
                # AP Warranty 35B04F0685" did - nothing here ever reads
                # the Warranty column's own value out, it's dropped
                # entirely, the same as any other recognized-but-unused
                # column (IGST/CGST/SGST) already is.
                columns["Warranty"] = x

            elif "taxable" in txt:
                # Pre-tax base amount; authoritative Amount column.
                columns["Amount"] = x
                amount_locked = True

            elif "igst" in txt or "cgst" in txt or "sgst" in txt:
                # Tax columns: kept only as partition anchors so their
                # amounts don't spill into the item Amount.
                columns.setdefault("IGST", x)

            elif "gst" in txt:
                # A compact single "GST" column combining amount + rate in
                # one cell (e.g. "Rs 45.00 (18%)"), distinct from the full
                # IGST/CGST/SGST breakdown above - kept only as a partition
                # anchor (see extract_items' value_cols/GST skip below) so
                # its glued amount+percent text doesn't leak into Quantity/
                # Rate/Amount or, worse, the item Description itself.
                columns.setdefault("GST", x)

            elif txt == "total":
                columns.setdefault("Total", x)

            elif "amount" in txt:
                # Same repeated-sub-column reasoning as "Rate" just above -
                # the first plain "Amount" wins and later repeats (CGST/
                # SGST/IGST's own Amount, then a final "Total Amount") are
                # ignored, UNLESS "Taxable" explicitly locked a different,
                # more authoritative Amount column already (still wins
                # unconditionally either way - amount_locked only gates
                # THIS generic branch, never the "taxable" branch above).
                if not amount_locked:
                    columns.setdefault("Amount", x)

        # A header whose "Total" caption has OTHER words glued onto it with
        # no gap at all ("Total Courier Charges" OCR'd as one fused box,
        # e.g. THE PROFESSIONAL COURIERS) never matches the exact `txt ==
        # "total"` branch above (reserved for a genuine standalone grand-
        # total column) - it's silently left with no column at all, and
        # the genuine data under it (the pre-tax subtotal) has nowhere to
        # land. By GST-invoice convention the pre-tax subtotal always sits
        # to the LEFT of the CGST/SGST/IGST breakdown while the final,
        # bare "Total" always sits to its right - so a "total"-containing
        # word found there plays the same authoritative-Amount role as a
        # "Taxable Value" column would, and only ever fires when nothing
        # more specific (a real "Amount"/"Taxable" word) already claimed
        # Amount.
        if "Amount" not in columns:
            tax_x = columns.get("IGST")
            for word in header_row:
                txt = word["text"].lower().replace(".", "").strip()
                if txt != "total" and "total" in txt and (tax_x is None or word["x"] < tax_x):
                    columns["Amount"] = word["x"]
                    break

        # A scanned page can OCR the "Amount" header into something
        # unrecognizable (e.g. "Aannnt") - no keyword above ever matches it,
        # so the column is silently never created and every value in it
        # (the line's own Amount) has nowhere to land and is dropped
        # entirely. Last-resort positional fallback: a standard GST-invoice
        # item table's rightmost header column is always Amount, so the
        # header row's own rightmost word - as long as it sits past every
        # column already found (never overrides a genuinely-matched one) -
        # is that column even when its text is unrecognizable.
        if "Amount" not in columns and header_row:
            rightmost = max(header_row, key=lambda w: w["x"])
            if not columns or rightmost["x"] > max(columns.values()):
                columns["Amount"] = rightmost["x"]

        # A flat-charge layout with no HSN/Qty/Rate breakdown at all (e.g.
        # THE PROFESSIONAL COURIERS: "...CGST @9% SGST @9% Total", no
        # "Amount" word anywhere) captions its one amount-bearing column
        # "Total" instead - that word's own branch above claims it as
        # "Total", not "Amount", so it's already the header's rightmost
        # column and the generic fallback just above never fires (nothing
        # sits further right to adopt). Reusing "Total"'s own position as
        # "Amount" only when no Amount column was found by any route above
        # is still never wrong: a layout that truly has both a separate
        # Amount and a later Total column already set "Amount" earlier in
        # the elif chain, so this is only ever reached when "Total" is the
        # sole amount-bearing column there is.
        if "Amount" not in columns and "Total" in columns:
            columns["Amount"] = columns["Total"]

        # ------------------------------------------
        # Merge split headers
        # Example:
        # SI | No.
        # HSN | SAC
        # ------------------------------------------

        if "SI" not in columns:
            for w in header_row:
                if w["text"].lower().startswith("no"):
                    columns["SI"] = w["x"] - 40
                    break

        if "HSN" not in columns:
            for w in header_row:
                if "sac" in w["text"].lower():
                    columns["HSN"] = w["x"] - 40
                    break

        # ------------------------------------------
        # Sort columns by X position
        # ------------------------------------------

        columns = dict(
            sorted(
                columns.items(),
                key=lambda item: item[1]
            )
        )

        print("\nDetected Table Columns")
        print("-" * 40)

        for name, pos in columns.items():
            print(f"{name:<12}: {pos:.0f}")

        print("-" * 40)

        return columns
    def clean_table_rows(self, table_rows):

        cleaned_rows = []
        # Still inside the table's (possibly multi-line) column-header
        # block — some layouts wrap it across 2+ short rows (e.g.
        # "Sl | Description of | ..." then "No. | Goods and Services").
        # Stays True until the first row that isn't dropped as a header,
        # so the structural fallback below only ever consumes a
        # contiguous run of header lines at the very start of the table,
        # never a genuine short/numberless line appearing later.
        in_header_block = True

        for row in table_rows:

            words_in_row = [w["text"].strip() for w in row if w["text"].strip()]
            text = " ".join(words_in_row)

            if not text:
                continue


            lower = text.lower()


            # Tax / total / round-off rows are dropped. Freight / courier /
            # forwarding etc. are KEPT — extract_items turns them into their
            # own (charge) line item (item 6).
            remove_words = [
                "output igst",
                "input igst",
                "igst",
                "cgst",
                "sgst",
                "tax amount",
                "total",
                "round off",
                "round-off",
                "roundoff",
            ]


            if any(x in lower for x in remove_words):
                # A marketplace-style item row prints its own "Tax Type"
                # cell on the SAME row as the product ("1 | Symbol Trigger
                # Assembly for MC9000 ... | ₹3,117.77 1 ₹3,117.77 18% IGST
                # ₹561.20 ₹3,678.97"): serial + a real multi-word product
                # name + the tax-type word. Only that shape is kept - a
                # genuine tax row never opens with a serial and a product
                # name, and never mentions "total"/"tax amount"/"round".
                only_tax_type_hit = not any(
                    x in lower for x in (
                        "output igst", "input igst", "tax amount", "total",
                        "round off", "round-off", "roundoff",
                    )
                )
                name_words = [
                    w for w in re.findall(r"[A-Za-z]{3,}", text)
                    if w.lower() not in ("igst", "cgst", "sgst")
                ]
                if not (
                    only_tax_type_hit
                    and re.fullmatch(r"\d{1,3}[.)]?", words_in_row[0])
                    and len(name_words) >= 3
                ):
                    continue


            # remove duplicate headers
            header_words = [
                "description",
                "hsn",
                "quantity",
                "qty",  # some templates abbreviate the column header itself
                "rate",
                "amount"
            ]


            score = sum(
                1
                for x in header_words
                if x in lower
            )


            if score >= 3:
                continue

            # The table's own column-header row(s) (e.g. "No. | Goods and
            # Services") don't always match >=3 of the known header words
            # above — some layouts title their columns differently, or OCR
            # garbles the caption words enough that fewer than 3 recognized
            # header words survive (e.g. "HSN/SAC" OCR'd into one token
            # that no longer contains "quantity"/"rate", leaving only
            # "hsn"+"amount" = 2). Structurally, though, a header line has
            # no numeric content at all (no SI no., HSN, qty, rate or
            # amount) — a genuine item/description row practically always
            # carries at least one number. That digit-free shape alone is
            # the reliable signal; word count isn't - a caption row can
            # legitimately run past 4 words (e.g. "# Item name HSN/SAC
            # Quantity Price/Unit GST Amount") and still be pure header
            # text, so no length cap is applied. Only applies while still
            # inside the leading header block, so a genuine short/
            # numberless line appearing later (e.g. a wrapped description)
            # is never dropped this way.
            # Exception: a full sentence with no caption word in it is the
            # first line of a wrapped description printed above its own
            # serial number ("Backup Support Given For Capri ... GROUND").
            row_words = re.findall(r"[a-z]+", lower)
            is_lead_in = (len(row_words) >= 6 and len(words_in_row) == 1
                          and not _CAPTION_WORDS.intersection(row_words))
            if (in_header_block and not is_lead_in
                    and not any(re.search(r"\d", w) for w in words_in_row)):
                continue

            in_header_block = False
            cleaned_rows.append(row)


        return cleaned_rows
    
    def split_serial_description(self, rows):
        """
        Split OCR text like:
        1Adaptor
        2Laptop

        into:
        1   Adaptor
        2   Laptop
        """

        new_rows = []


        for row in rows:

            updated_row = []


            for word in row:

                text = word["text"].strip()


                match = re.match(
                    r"^(\d+)\s*([A-Za-z].+)$",
                    text
                )

                # A token that is wholly a measurement ("8GB", "1TB",
                # "2666MHz", "500GB") or a warranty/validity period ("45
                # Days", "90 DAYS") is NOT a serial glued to a description —
                # it is real content in the item description (a size spec,
                # or - per descriptive_text's own docstring - a genuine spec
                # number like "90" in "90 Days Warranty" that must survive).
                # Leave it intact so it is not mis-split into a fake serial +
                # "GB"/"TB"/"Days".
                if match and re.fullmatch(
                    r"\d+\s*(GB|TB|MB|KB|GHZ|MHZ|HZ|MAH|WH|W|V|DAYS?|YEARS?|MONTHS?)",
                    text,
                    re.IGNORECASE,
                ):
                    match = None

                # Same reasoning, but for a token that is the size/period
                # PLUS more description text glued on with it as one run
                # ("8GB PC4 2R*8 3200 DESKTOP RAM", "45 DAYS WARRNATY" - a
                # born-digital PDF's whole item-name/continuation-line cell
                # read as a single word, no space detected before the next
                # word). The measurement/period still isn't a serial number
                # here either - only the immediately-following unit matters,
                # not whether anything else follows it.
                if match and re.match(
                    r"^\d+\s*(GB|TB|MB|KB|GHZ|MHZ|HZ|MAH|WH|W|V|DAYS?|YEARS?|MONTHS?)\b",
                    text,
                    re.IGNORECASE,
                ):
                    match = None

                # General case covering any OTHER part/SKU code that
                # happens to start with a digit (e.g. "4QL27-80101" - a
                # genuine part number wrapped onto its own line within a
                # multi-line item description, unrelated to the specific
                # measurement/period vocabulary above) - rather than
                # listing every possible code shape, check the word
                # immediately after the digit for the one thing a real
                # English word (a genuine "1Adaptor"-style serial +
                # description) always has and a code never does: a
                # lowercase letter. "Adaptor" has one; "QL27-80101" does
                # not. Without this, the leading digit is silently torn
                # off and lost as a fake serial number.
                if match:
                    first_word = match.group(2).split(None, 1)[0] if match.group(2).split() else ""
                    # A plain unit abbreviation ("QTY", "PCS", "NOS", ...)
                    # has no lowercase letter either, but it is legitimate
                    # glued text (e.g. the invoice's own unlabelled
                    # grand-total row "03 QTY") - only reject as a part/SKU
                    # code when it ISN'T also a recognised unit, so this row
                    # still splits into serial "03" + "QTY" and can be
                    # folded back downstream instead of surviving as one
                    # unsplit token that item-detection then mistakes for a
                    # standalone new item with no description.
                    is_unit_word = first_word.lower().strip(".,)") in (
                        "no", "nos", "pcs", "pc", "kg", "kgs", "unit", "qty",
                        "each", "ea", "day", "days",
                    )
                    if first_word and not is_unit_word and not any(c.islower() for c in first_word):
                        match = None

                # A quantity printed with its unit ("1 set", "2 Nos") further
                # along the row is the Quantity cell, not a serial + text:
                # split, its unit word was moved to the description start
                # (1786.pdf: "CAN DRC 240 ROLLER KIT set ..."). Only the
                # row's first box can be a serial ("03 QTY" total row).
                if (match and re.fullmatch(r"\d+\s*[A-Za-z]+\.?", text)
                        and match.group(2).lower().strip(".,)") in _COLUMN_UNIT_WORDS
                        and any(o is not word and o["x"] < word["x"] for o in row)):
                    match = None

                if match:

                    serial = match.group(1)

                    desc = match.group(2)


                    # -----------------------------
                    # Serial box
                    # -----------------------------

                    serial_box = word.copy()

                    serial_box["text"] = serial
                    # how the digits stood before the text ("126NW" / "8 GB")
                    serial_box["glue"] = " " if re.match(r"^\d+\s", text) else ""

                    serial_box["right"] = (
                        serial_box["x"]
                        +
                        len(serial) * 10
                    )


                    serial_box["width"] = (
                        serial_box["right"]
                        -
                        serial_box["x"]
                    )


                    serial_box["center_x"] = (
                        serial_box["x"]
                        +
                        serial_box["width"] / 2
                    )



                    # -----------------------------
                    # Description box
                    # -----------------------------

                    desc_box = word.copy()

                    desc_box["text"] = desc


                    DESCRIPTION_START = 180

                    desc_box["x"] = DESCRIPTION_START
                    desc_box["left"] = DESCRIPTION_START

                    desc_box["left"] = desc_box["x"]


                    desc_box["width"] = (
                        word["right"]
                        -
                        desc_box["x"]
                    )


                    desc_box["center_x"] = (
                        desc_box["x"]
                        +
                        desc_box["width"] / 2
                    )


                    updated_row.append(
                        serial_box
                    )


                    updated_row.append(
                        desc_box
                    )


                else:

                    updated_row.append(
                        word
                    )


            updated_row.sort(
                key=lambda x:x["x"]
            )


            new_rows.append(
                updated_row
            )


        return new_rows
    def merge_table_header_rows(self, rows):

        merged = []
        i = 0

        while i < len(rows):

            current = rows[i]

            if i + 1 < len(rows):

                current_text = " ".join(w["text"] for w in current).lower()
                next_text = " ".join(w["text"] for w in rows[i + 1]).lower()

                if current_text.startswith("si") and next_text == "no.":

                    current.extend(rows[i + 1])
                    current.sort(key=lambda x: x["x"])

                    merged.append(current)
                    i += 2
                    continue

                # A grouped CGST/SGST/IGST header prints its own "Rate"/
                # "Amount" sub-labels as a SECOND physical header row (e.g.
                # "SL. | Name... | CGST | SGST | IGST | Total Amount" then
                # "No. | Rate | Amount | Rate | Amount | Rate | Amount") -
                # the "si"+"no." check above only catches this when the
                # first row's own leading word literally starts "si"; this
                # vendor's header says "SL." instead, so that check misses
                # it. Caught more generally here: a row made up ENTIRELY of
                # repeated "No."/"Rate"/"Amount" tokens is unambiguously a
                # sub-header, never real item data - merged into the
                # header regardless of what the row before it says, so it
                # can never fall through as ordinary table content and get
                # glued onto item 1's own Description as a false lead-in
                # (see pending_lead_in above).
                next_words = next_text.split()
                if next_words and all(
                    w in ("no.", "no", "rate", "amount") for w in next_words
                ):
                    current.extend(rows[i + 1])
                    current.sort(key=lambda x: x["x"])

                    merged.append(current)
                    i += 2
                    continue

            merged.append(current)
            i += 1

        return merged