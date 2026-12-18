"""
Invoice format (template) learning and detection for PIIPS.

A "format" is identified by the **seller's GSTIN** — each vendor issues
one invoice template, and the GSTIN is constant across every invoice they
send, regardless of the invoice's data (amounts, dates, buyer, items).
This reliably separates one vendor's template from another's, which the
field-label set alone cannot (most GST invoices contain the same fields).

The set of field labels is still recorded per format for display, but
matching is by GSTIN.

Persisted to format_model.json:

    {
      "formats": [
        {
          "name": "AVS_ENTERPRISES",
          "seller_gstin": "07DMBPS3307A2ZH",
          "seller_name": "AVS ENTERPRISES",
          "source": "1077.pdf",
          "fields": ["amount", "buyer", "gstin", "hsn", ...]
        }
      ]
    }
"""

import json
import os
import re
import shutil
import threading
from datetime import datetime

from backend.reading.anchor_extract import _gstin_checksum_ok as gstin_checksum_ok


from backend.paths import PROJECT_ROOT
BASE_DIR = PROJECT_ROOT  # project top folder (config.json, format_model.json, frontend/)

MODEL_FILE = os.path.join(BASE_DIR, "format_model.json")

BACKUP_DIR = os.path.join(BASE_DIR, "model_backups")

# A PDF is accepted as a known format when its similarity to some stored
# format is at least this fraction (90%); otherwise it is moved to New_Format.
MATCH_THRESHOLD = 0.90


# Canonical invoice fields -> label phrases (recorded for display only).
FIELD_LABELS = {
    "invoice_no":     ["invoice no", "invoice number", "bill no", "tax invoice"],
    "invoice_date":   ["dated", "invoice date"],
    "consignee":      ["consignee", "ship to", "shipped to"],
    "buyer":          ["buyer", "bill to", "billed to"],
    "gstin":          ["gstin", "uin", "gst no"],
    "state":          ["state name", "state code"],
    "hsn":            ["hsn", "sac"],
    "description":    ["description of goods", "description", "goods and services",
                       "name of product", "particulars"],
    "quantity":       ["quantity", "qty"],
    "rate":           ["rate"],
    "per":            ["per"],
    "discount":       ["disc", "discount"],
    "amount":         ["amount"],
    "taxable":        ["taxable"],
    "igst":           ["igst"],
    "cgst":           ["cgst"],
    "sgst":           ["sgst"],
    "tax_amount":     ["tax amount"],
    "buyers_order":   ["buyer's order", "order no", "purchase order"],
    "dispatch":       ["dispatch", "dispatched through"],
    "destination":    ["destination"],
    "delivery_terms": ["terms of delivery", "mode/terms of payment"],
    "reference":      ["reference no", "other references"],
    "eway":           ["e-way", "eway"],
    "amount_words":   ["amount chargeable", "in words"],
    "bank":           ["bank name", "a/c no", "account no", "ifsc", "ifs code"],
    "declaration":    ["declaration"],
    "email":          ["e-mail", "email"],
    "phone":          ["phone", "mobile"],
    "pan":            ["pan"],
    "signatory":      ["authorised signatory", "authorized signatory"],
    "delivery_note":  ["delivery note"],
}


class FormatModel:

    def __init__(self, model_file=MODEL_FILE):
        self.model_file = model_file
        self._lock = threading.Lock()
        self.formats = self._load()

    # -- persistence -------------------------------------------------------

    def _load(self):
        if os.path.exists(self.model_file):
            try:
                with open(self.model_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data.get("formats", [])
            except (json.JSONDecodeError, OSError):
                pass
        return []

    def save(self):
        with open(self.model_file, "w", encoding="utf-8") as f:
            json.dump({"formats": self.formats}, f, indent=4, ensure_ascii=False)

    def clear(self):
        """Forget all trained formats."""
        with self._lock:
            self.formats = []
            self.save()

    # -- backup / restore --------------------------------------------------

    def backup(self):
        """
        Copy the current model file to model_backups/ with a timestamp.
        Returns the backup filename (or "" if there was no model yet).
        """
        if not os.path.exists(self.model_file):
            return ""

        os.makedirs(BACKUP_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = os.path.join(BACKUP_DIR, f"backup_model_{stamp}.json")

        n = 1
        while os.path.exists(dest):
            dest = os.path.join(BACKUP_DIR, f"backup_model_{stamp}_{n}.json")
            n += 1

        shutil.copy2(self.model_file, dest)
        return os.path.basename(dest)

    @staticmethod
    def list_backups():
        """Available backups, newest first."""
        if not os.path.isdir(BACKUP_DIR):
            return []

        out = []
        for f in os.listdir(BACKUP_DIR):
            if not f.endswith(".json"):
                continue
            p = os.path.join(BACKUP_DIR, f)
            try:
                data = json.load(open(p, "r", encoding="utf-8"))
                count = len(data.get("formats", [])) if isinstance(data, dict) else 0
            except (json.JSONDecodeError, OSError):
                count = 0
            out.append({
                "name": f,
                "modified": datetime.fromtimestamp(
                    os.path.getmtime(p)
                ).strftime("%Y-%m-%d %H:%M:%S"),
                "formats": count,
            })

        return sorted(out, key=lambda x: x["name"], reverse=True)

    def restore(self, name):
        """
        Restore a backup by filename: copy it over the live model. Does NOT
        create a new backup, so the backup list/order is unchanged. Raises
        FileNotFoundError if the backup does not exist.
        """
        name = os.path.basename(name)
        src = os.path.join(BACKUP_DIR, name)

        if not os.path.isfile(src):
            raise FileNotFoundError(name)

        with self._lock:
            shutil.copy2(src, self.model_file)
            self.formats = self._load()

        return name

    # -- signature ---------------------------------------------------------

    @staticmethod
    def seller_gstin(ocr_result):
        """Normalized seller GSTIN — the format key."""
        fields = ocr_result.get("Fields", {}) or {}
        g = re.sub(r"[^A-Z0-9]", "", (fields.get("Seller GSTIN/UIN") or "").upper())
        # A look-alike in a position that cannot hold it ("...DIZ6" for
        # "...D1Z6"), corrected only when that makes it a valid GST No.
        from backend.reading import proof
        return proof.fix_gstin_shape(g) or g

    @staticmethod
    def _norm(text):
        """Uppercase, alphanumerics only — for stable name comparison."""
        return re.sub(r"[^A-Z0-9]", "", (text or "").upper())

    @classmethod
    def _party_gstins(cls, ocr_result):
        """The buyer's and consignee's GSTINs (normalized)."""
        fields = ocr_result.get("Fields", {}) or {}
        return {
            cls._norm(fields.get(k))
            for k in ("Buyer GSTIN/UIN", "Consignee GSTIN/UIN")
            if cls._norm(fields.get(k))
        }

    @classmethod
    def trusted_gstin(cls, ocr_result):
        """The seller GSTIN, but ONLY when it is genuinely the seller's — i.e.
        present and not equal to the buyer's/consignee's. Some layouts print
        the seller GSTIN in a spot OCR can't read (e.g. crammed against the
        UDYAM line); then the only GSTIN on the page is the buyer's, which must
        never be used as the seller's key."""
        g = cls.seller_gstin(ocr_result)
        # Only a GST No. right in every part (state code, PAN, "Z", check
        # character - proof.gstin_valid): a misread one is never learned,
        # since proof.complete_gstin later trusts this value.
        from backend.reading import proof
        return g if (g and g not in cls._party_gstins(ocr_result) and proof.gstin_valid(g)) else ""

    @classmethod
    def seller_name_key(cls, ocr_result):
        """Normalized seller name — the fallback format key when the seller
        GSTIN is unreadable."""
        fields = ocr_result.get("Fields", {}) or {}
        return cls._norm(fields.get("Seller Name"))

    @staticmethod
    def field_set(ocr_result):
        """Field labels present (recorded for display / reference)."""
        text = (ocr_result.get("Text", "") or "").lower()
        return sorted(
            key
            for key, phrases in FIELD_LABELS.items()
            if any(p in text for p in phrases)
        )

    # -- matching ----------------------------------------------------------

    @staticmethod
    def _similarity(fields_a, fields_b):
        """Jaccard similarity between two field-label sets (0.0 - 1.0)."""
        a, b = set(fields_a or []), set(fields_b or [])
        union = a | b
        if not union:
            return 0.0
        return len(a & b) / len(union)

    def match(self, ocr_result):
        """
        Compare the PDF against every stored format and return
        (format_name, score), where score is 0.0 - 1.0.

        - An identical (trusted) seller GSTIN is a definitive match (1.0).
        - If the seller GSTIN is unreadable, an identical seller NAME is a
          definitive match (1.0) — this keeps one vendor as one format instead
          of splitting/collapsing onto whatever buyer GSTIN was on the page.
        - Otherwise the best field-set similarity is used; accepted only when
          the score is >= MATCH_THRESHOLD (90%).
        - When nothing reaches the threshold, returns (None, best_score) and
          the caller moves the PDF to New_Format.
        """

        gstin = self.trusted_gstin(ocr_result)
        name_key = self.seller_name_key(ocr_result)
        pdf_fields = self.field_set(ocr_result)

        best_name, best_score = None, 0.0
        for fmt in self.formats:
            if gstin and fmt.get("seller_gstin") and fmt["seller_gstin"] == gstin:
                return fmt["name"], 1.0
            # Name fallback only when this invoice or the trained format has
            # no trusted GSTIN, so a GSTIN-keyed vendor is never matched by
            # name alone.
            if ((not gstin or not fmt.get("seller_gstin")) and name_key
                    and self._norm(fmt.get("seller_name")) == name_key):
                return fmt["name"], 1.0
            score = self._similarity(pdf_fields, fmt.get("fields", []))
            if score > best_score:
                best_name, best_score = fmt["name"], score

        if best_name is not None and best_score >= MATCH_THRESHOLD:
            return best_name, best_score

        return None, best_score

    # -- registration ------------------------------------------------------

    def repair_gstin(self, ocr_result):
        """A seller GSTIN that fails its own check digit was misread. When it
        is one character away from exactly one trained vendor's valid GSTIN,
        use that one, so the vendor is recognised and the right number saved.
        Sample: 33AABFI4073R1ZT -> 33AABFI4973R1ZT (trained IDEAL SYSTEMS)"""
        known = {g for g in (f.get("seller_gstin") or "" for f in self.formats)
                 if len(g) == 15 and g.isalnum() and gstin_checksum_ok(g)}
        for part in [ocr_result] + list(ocr_result.get("Invoices") or []):
            g = self.seller_gstin(part)
            if len(g) != 15 or not g.isascii() or gstin_checksum_ok(g):
                continue
            near = [k for k in known if sum(a != b for a, b in zip(k, g)) == 1]
            if len(near) == 1:
                part["Fields"]["Seller GSTIN/UIN"] = near[0]

    def _next_name(self):
        """Next sequential format name: format1, format2, ..."""
        nums = []
        for f in self.formats:
            m = re.fullmatch(r"format(\d+)", f.get("name", ""))
            if m:
                nums.append(int(m.group(1)))
        return f"format{(max(nums) + 1) if nums else 1}"

    def register(self, ocr_result, source="", persist=True):
        """
        Learn a NEW format from this OCR result. Returns its name.
        Set persist=False to append in memory only (caller saves later) —
        used so a training run commits atomically at the end.
        """

        fields = ocr_result.get("Fields", {}) or {}
        seller = (fields.get("Seller Name") or "").strip()
        # Store only a TRUSTED seller GSTIN; never the buyer's. When the seller
        # GSTIN is unreadable the format is keyed on the seller name instead.
        gstin = self.trusted_gstin(ocr_result)

        with self._lock:
            name = self._next_name()
            self.formats.append({
                "name": name,
                "seller_gstin": gstin,
                "seller_name": seller,
                "sources": [os.path.basename(source)] if source else [],
                "fields": self.field_set(ocr_result),
            })
            self._learn_invoice_no_shape(self.formats[-1], ocr_result, source)
            if persist:
                self.save()

        return name

    def _merge_into(self, fmt, ocr_result, source, persist):
        """Merge another same-format sample into an existing format."""
        with self._lock:
            merged = set(fmt.get("fields", [])) | set(self.field_set(ocr_result))
            fmt["fields"] = sorted(merged)

            src = os.path.basename(source)
            sources = fmt.setdefault("sources", [])
            if src and src not in sources:
                sources.append(src)

            self._learn_invoice_no_shape(fmt, ocr_result, source)

            # keep a seller name if we didn't have one yet
            if not fmt.get("seller_name"):
                fmt["seller_name"] = (
                    (ocr_result.get("Fields", {}) or {}).get("Seller Name") or ""
                ).strip()

            # Backfill a trusted GSTIN if a later sample of a name-keyed format
            # finally has a readable seller GSTIN.
            if not fmt.get("seller_gstin"):
                g = self.trusted_gstin(ocr_result)
                if g:
                    fmt["seller_gstin"] = g

            if persist:
                self.save()

    @staticmethod
    def _learn_invoice_no_shape(fmt, ocr_result, source):
        """Every trained sample adds its invoice No.'s shape ("JIS/#-#/#" -
        see proof.invoice_no_shape) to the format's "invoice_no_shapes",
        the vendor's own invoice No. rule (see proof.invoice_no_off_pattern).
        Only a number known to be right is used: printed in an original
        PDF's own text, or read clearly on a scan."""
        try:
            from backend.reading import proof
            from backend.reading.invoice_schema import build_invoice_json
            data = build_invoice_json(ocr_result, source)
            number = str(data.get("invoice_no") or "")
            # A format keyed on the seller NAME still gets its rule found by
            # the vendor's GSTIN (see proof.vendor_invoice_no_shapes).
            gstin = str(data.get("seller_gstin") or "").strip().upper()
            if not fmt.get("seller_gstin") and gstin and proof.gstin_valid(gstin):
                fmt["invoice_no_vendor_gstin"] = gstin
            if not any(ch.isdigit() for ch in number):
                return
            if ocr_result.get("IsScanned"):
                known = proof._Page(ocr_result.get("Pages")).code(number)
            else:
                flat = lambda t: re.sub(r"\s", "", str(t or "")).upper()  # noqa: E731
                known = flat(number) in flat(ocr_result.get("Text"))
            if known:
                shapes = set(fmt.get("invoice_no_shapes") or [])
                shapes.add(proof.invoice_no_shape(number))
                fmt["invoice_no_shapes"] = sorted(shapes)
        except Exception:  # noqa: BLE001 - never blocks training itself
            import traceback
            traceback.print_exc()

    def learn(self, ocr_result, source="", persist=True):
        """
        Training helper. Keyed on the TRUSTED seller GSTIN, or the seller NAME
        when the GSTIN is unreadable. If the key matches a known format, MERGE
        this sample into it; otherwise register a new formatN.

        When NEITHER is readable at all (common on a badly-scanned PDF whose
        seller block OCR can't make out), falls back to the same field-layout
        similarity match() already uses to recognize an unkeyed format later
        - so clicking Train always succeeds instead of leaving that file
        stuck in New_Format forever with nothing to key it on. The tradeoff:
        an unkeyed format has no seller identity, so a later invoice from a
        different vendor with a similarly generic field layout (common on
        plain tax invoices) could occasionally match it too - accepted as
        better than training being a dead end for these files.

        Returns (name, status): 'merged'/'learned' (keyed on a real seller
        identity), or 'merged_by_layout'/'learned_by_layout' (no seller
        GSTIN/name - keyed on field layout only).
        """

        gstin = self.trusted_gstin(ocr_result)
        name_key = self.seller_name_key(ocr_result)

        for fmt in self.formats:
            if gstin and fmt.get("seller_gstin") and fmt["seller_gstin"] == gstin:
                self._merge_into(fmt, ocr_result, source, persist)
                return fmt["name"], "merged"
            if ((not gstin or not fmt.get("seller_gstin")) and name_key
                    and self._norm(fmt.get("seller_name")) == name_key):
                self._merge_into(fmt, ocr_result, source, persist)
                return fmt["name"], "merged"

        if gstin or name_key:
            return self.register(ocr_result, source, persist=persist), "learned"

        pdf_fields = self.field_set(ocr_result)
        best_fmt, best_score = None, 0.0
        for fmt in self.formats:
            score = self._similarity(pdf_fields, fmt.get("fields", []))
            if score > best_score:
                best_fmt, best_score = fmt, score
        if best_fmt is not None and best_score >= MATCH_THRESHOLD:
            self._merge_into(best_fmt, ocr_result, source, persist)
            return best_fmt["name"], "merged_by_layout"

        return self.register(ocr_result, source, persist=persist), "learned_by_layout"

    def names(self):
        return [f["name"] for f in self.formats]
