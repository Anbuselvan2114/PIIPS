"""
Simple JSON-file backed configuration store for PIIPS.

Holds the single working Folder Path (the base for Input, its per-template
subfolders, New_Format and the extracted output) and the SQL Server
connection string.
"""

import json
import os
import re
import threading
import shutil
import time
import traceback
import xml.etree.ElementTree as ET

from backend.db import secret_store


from backend.paths import PROJECT_ROOT
BASE_DIR = PROJECT_ROOT  # project top folder (config.json, format_model.json, frontend/)

CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

WEBCONFIG_FILE = os.path.join(BASE_DIR, "web.config")


DEFAULT_CONFIG = {
    # Single working folder. Input (and its per-template subfolders),
    # New_Format and the extracted output all live under here. Only a
    # starting point for a brand-new config.json (an environment that
    # already has one keeps whatever it's set to) - always changeable
    # afterward from the Folder Configuration screen.
    "folder_path": r"E:\PIIPS_UPloads",
    # SQL Server connection string. Kept in config.json (git-ignored),
    # never hard-coded here, so the credential is not committed to source.
    "db_connection": "",
    # Base URL of the Service First / NAV backend that supplies reservation
    # (spare-purchase) and HSN details. e.g. "http://10.0.1.x:port".
    "sf_api_url": "",
    # Local folder the Publish feature (Super Admin > Manual > Publish)
    # stages a built UAT/Live copy into - see deploy.py.
    "publish_root": "",
    # {"uat"|"live": {"at": iso-str, "by": username, "status": "Success"|"Failed"}}
    # - last Publish outcome per environment, shown on the Publish page.
    "publish_status": {},
    # Off by default (the original, conservative behaviour): a scanned/
    # photocopied invoice (no embedded text layer) from a vendor with NO
    # template yet (New_Format - training mode) is rejected outright rather
    # than OCR-read, since a first-time vendor's unknown layout read purely
    # off a scanned image is unreliable. There's no template yet to carry
    # a per-vendor toggle at that point, so this one global Configuration-
    # screen setting is all training mode has to go on. Super Admin only
    # (see app.py's /api/config/scanned-pdfs). Once a vendor IS trained,
    # its own template's "Allow scanned/photocopied PDFs" checkbox (Template
    # screen, tbl_Template.AllowScannedPdfs) takes over instead - see
    # processor.py's _allow_scanned_for. A genuine handheld-photo page is
    # still rejected either way regardless of any toggle (see
    # ocr_engine._looks_like_photo_page).
    "allow_scanned_pdfs_new_vendor": False,
    # Wording to save for a summary line instead of the one printed on the
    # invoice: {printed label: description}. Compared ignoring case/spaces.
    "summary_line_descriptions": {
        "REVERSE PAGE": "REVERSE - INWARD",
        "FORWARD PAGE": "FORWARD - OUTWARD",
    },
    # Our own companies' addresses by GSTIN, used as the Ship-to Address of an
    # EXPENSES invoice that prints our name and GSTIN but no address at all.
    # One GSTIN covers every office in a state, so each has a list: the office
    # is picked by the PIN code on the invoice (see processor.py).
    "company_addresses": {
        "33AAACL9296J1Z3": [
            {
                "address1": "22, SENAI THALAIVAR MALLIGAI, 3RD FLOOR",
                "address2": "HABIBULLAH ROAD, T NAGAR, Chennai",
                "city": "Chennai",
                "pincode": "600017",
            },
        ],
    },
}

# Legacy keys that used to hold folder paths; migrated into folder_path.
_LEGACY_FOLDER_KEYS = ("output_folder", "pdf_folder")

# Legacy single toggle that used to apply to both invoice types at once;
# migrated into the two allow_scanned_pdfs_* keys above.
_LEGACY_SCANNED_PDFS_KEY = "allow_scanned_pdfs"

# Legacy PER-INVOICE-TYPE toggles (moved to a per-template setting - see
# "allow_scanned_pdfs_new_vendor" above); migrated into that one key below
# so an environment that had any of these on for training purposes doesn't
# silently lose that after upgrading.
_LEGACY_SCANNED_PDFS_TYPE_KEYS = (
    "allow_scanned_pdfs_part", "allow_scanned_pdfs_service", "allow_scanned_pdfs_expenses",
)


# ---------------------------------------------------------------------------
# web.config <appSettings> holds the Folder Path (authoritative when present)
# ---------------------------------------------------------------------------

def webconfig_get(key):
    """Read an <appSettings> value from web.config, or '' if absent."""
    if not os.path.exists(WEBCONFIG_FILE):
        return ""
    try:
        root = ET.parse(WEBCONFIG_FILE).getroot()
    except ET.ParseError:
        return ""
    for add in root.findall("./appSettings/add"):
        if add.get("key") == key:
            return add.get("value") or ""
    return ""


def current_environment():
    """'Local (test)' / 'UAT' / 'Live' - which deployment this running
    instance is, read from web.config's own <appSettings> "environment"
    key. Every outbound email (mailer.py) shows this so a recipient can
    tell at a glance which environment sent it - important since the same
    codebase runs on all three. Defaults to "Local (test)" when the key is
    absent, which is the normal case for a developer's own machine (no
    web.config-driven IIS hosting there) - a UAT/Live web.config sets this
    explicitly (<add key="environment" value="UAT" /> / "Live") as part of
    that server's one-time setup."""
    return webconfig_get("environment") or "Local (test)"


def webconfig_set(key, value):
    """Set an <appSettings> value in web.config, preserving the rest."""
    if not os.path.exists(WEBCONFIG_FILE):
        return
    try:
        tree = ET.parse(WEBCONFIG_FILE)
        root = tree.getroot()
    except ET.ParseError:
        return

    appsettings = root.find("appSettings")
    if appsettings is None:
        appsettings = ET.SubElement(root, "appSettings")

    add = next(
        (a for a in appsettings.findall("add") if a.get("key") == key),
        None,
    )
    if add is None:
        add = ET.SubElement(appsettings, "add")
        add.set("key", key)
    add.set("value", value)

    try:
        ET.indent(tree, space="  ")
    except AttributeError:
        pass
    tree.write(WEBCONFIG_FILE, encoding="utf-8", xml_declaration=True)


def load_config():
    """Return the saved configuration merged over the defaults. The Folder
    Path comes from web.config when present (authoritative)."""

    config = dict(DEFAULT_CONFIG)
    saved = {}

    if os.path.exists(CONFIG_FILE):

        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as file:
                saved = json.load(file)

            if isinstance(saved, dict):
                config.update(saved)
            else:
                saved = {}

        except (json.JSONDecodeError, OSError):
            # Corrupt / unreadable file -> fall back to defaults
            saved = {}

    # Migrate the old per-invoice-type scanned-PDFs toggles (and, one layer
    # further back, the original single shared toggle) into the one
    # remaining "new vendor" key - only when this environment's saved file
    # actually had an old key AND has never been through this migration
    # before (the new key not saved yet), so a later explicit Off isn't
    # overwritten back to a stale legacy value on every load. ANY of the
    # old type toggles being on is enough (matches training mode's old
    # "OR of all three" behaviour).
    if "allow_scanned_pdfs_new_vendor" not in saved:
        legacy_any = any(bool(saved.get(k)) for k in _LEGACY_SCANNED_PDFS_TYPE_KEYS) or bool(
            saved.get(_LEGACY_SCANNED_PDFS_KEY)
        )
        if legacy_any:
            config["allow_scanned_pdfs_new_vendor"] = True
    config.pop(_LEGACY_SCANNED_PDFS_KEY, None)
    for _legacy_key in _LEGACY_SCANNED_PDFS_TYPE_KEYS:
        config.pop(_legacy_key, None)

    # Migrate the old two-folder config (output_folder / pdf_folder) into the
    # single folder_path, then drop the legacy keys.
    if not (config.get("folder_path") or "").strip():
        for key in _LEGACY_FOLDER_KEYS:
            if (config.get(key) or "").strip():
                config["folder_path"] = config[key]
                break
    for key in _LEGACY_FOLDER_KEYS:
        config.pop(key, None)

    # web.config wins for the Folder Path
    wc_path = webconfig_get("folder_path") or webconfig_get("pdf_folder")
    if wc_path:
        config["folder_path"] = wc_path

    # db_connection is stored encrypted at rest (DPAPI); hand callers the
    # decrypted value. A decryption failure is treated as "not configured"
    # rather than crashing the app.
    try:
        config["db_connection"] = secret_store.unprotect(config.get("db_connection") or "")
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        config["db_connection"] = ""

    return config


def save_config(updates):
    """Merge `updates` into the current config and persist it. The Folder
    Path is also written to web.config."""

    config = load_config()

    for key, value in (updates or {}).items():
        if value is not None:
            config[key] = value

    # Written as plain, human-readable text - DPAPI encryption ties the
    # value to the exact machine it was saved on, which repeatedly broke
    # moving/redeploying config.json between servers (a copy taken on one
    # machine can't be decrypted on another - see secret_store.py). A
    # config.json copied around, or edited by hand, must just work.
    on_disk = dict(config)
    on_disk["db_connection"] = config.get("db_connection") or ""

    with open(CONFIG_FILE, "w", encoding="utf-8") as file:
        json.dump(on_disk, file, indent=4, ensure_ascii=False)

    if updates and updates.get("folder_path"):
        webconfig_set("folder_path", updates["folder_path"])

    return config


def ensure_secret_plaintext():
    """One-time migration (reversed from the old DPAPI-encrypting version):
    if config.json holds a DPAPI-protected db_connection from before this
    was switched to plain text, decrypt it back to plain text ON THIS SAME
    MACHINE (the only place that ever could) and rewrite just that field -
    the rest of the file is preserved verbatim. Idempotent - a value that's
    already plain text is left untouched. Run this once more per machine
    before removing DPAPI encryption entirely: a value that's still
    protected AND can no longer be decrypted here (e.g. copied from another
    machine - see secret_store.py) is left as-is rather than raising, since
    Database Configuration can still overwrite it with a fresh plain value."""
    if not os.path.exists(CONFIG_FILE):
        return
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as file:
            raw = json.load(file)
    except (json.JSONDecodeError, OSError):
        return

    dbc = raw.get("db_connection") or ""
    if dbc and secret_store.is_protected(dbc):
        try:
            raw["db_connection"] = secret_store.unprotect(dbc)
        except Exception:  # noqa: BLE001 - protected under a different machine's key
            traceback.print_exc()
            return
        with open(CONFIG_FILE, "w", encoding="utf-8") as file:
            json.dump(raw, file, indent=4, ensure_ascii=False)


def folders(create=True):
    """
    Resolve the working folders under the single Folder Path:

        <folder_path>/Input        PDFs to process (Dashboard -> Start), with
                                   per-template subfolders <entity>/<name>
        <folder_path>/New_Format   PDFs to train (Training -> Train), and where
                                   Start moves PDFs of untrained formats
        <folder_path>              extracted JSON / Excel output

    Returns {} if the Folder Path is not configured. Creates Input and
    New_Format when `create` is True.
    """

    config = load_config()
    base = (config.get("folder_path") or "").strip()

    if not base:
        return {}

    result = {
        "base": base,
        "input": os.path.join(base, INPUT_DIR),
        "new_format": os.path.join(base, NEW_FORMAT_DIR),
        # Server-local New_Format (next to the model file). This is the
        # training source; Start also mirrors unrecognized PDFs here.
        "server_new_format": os.path.join(BASE_DIR, "New_Format"),
        # Dedicated Output folder; extracted JSON is written under here
        # mirroring the Input template structure (<entity>/<name>).
        "output": os.path.join(base, OUTPUT_DIR),
    }

    # Trained PDFs are archived here after a successful training run.
    result["trained_format"] = os.path.join(base, TRAINED_FORMAT_DIR)

    if create:
        # Server New_Format lives with the app; create it regardless.
        os.makedirs(result["server_new_format"], exist_ok=True)
        if os.path.isdir(base):
            os.makedirs(result["input"], exist_ok=True)
            os.makedirs(result["new_format"], exist_ok=True)
            os.makedirs(result["output"], exist_ok=True)
            os.makedirs(result["trained_format"], exist_ok=True)

    return result


# ---------------------------------------------------------------------------
# Per-status folders (siblings of Input under the Folder Path)
# ---------------------------------------------------------------------------

# Reserved subfolders under the Folder Path that are NOT invoice-status folders
# and must never be searched/overwritten when relocating a processed PDF.
_RESERVED_SUBDIRS = {"INPUT", "NEW_FORMAT", "OUTPUT", "TRAINED_FORMAT", "ALL_INVOICES", "ORIGINAL_UPLOADS"}

# Fixed folder names under the Folder Path, all in capitals (the Folder Path
# itself is named by the user). Older installs used "Input"/"New_Format"/
# "Output"/"Trained_format" - ensure_structure renames them at startup.
INPUT_DIR = "INPUT"
OUTPUT_DIR = "OUTPUT"
NEW_FORMAT_DIR = "NEW_FORMAT"
TRAINED_FORMAT_DIR = "TRAINED_FORMAT"

# Renamed archive copies of every Posted/Completed invoice live here -
# see copy_pdf_to_all_invoices().
ALL_INVOICES_DIR = "ALL_INVOICES"

# A PDF holding several invoices is split into one PDF per invoice when it
# is processed; the file as uploaded is kept here (not a status folder).
ORIGINAL_UPLOADS_DIR = "ORIGINAL_UPLOADS"


def _skip_dir(name):
    """Folders under the Folder Path never searched for an invoice PDF
    (case-insensitive: older installs have "Output", newer "OUTPUT")."""
    return str(name).upper() in {NEW_FORMAT_DIR, OUTPUT_DIR, TRAINED_FORMAT_DIR, ALL_INVOICES_DIR,
                                 ORIGINAL_UPLOADS_DIR}


def _safe_folder(name):
    """A filesystem-safe folder name for a status value."""
    return re.sub(r'[<>:"/\\|?*]+', "_", str(name or "")).strip(" .") or "Unknown"


def status_folder(status_name, create=False):
    """Path of the folder for a tracker status, a sibling of Input under the
    Folder Path (e.g. <folder_path>/Ready to Load). '' if not configured."""
    base = (load_config().get("folder_path") or "").strip()
    if not base:
        return ""
    path = os.path.join(base, _safe_folder(status_name))
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
    return path


def _capitalise_folder(parent, name):
    """Make <parent>/<name> carry exactly the name `name` (capitals) when a
    folder of the same name in another case exists ("Input" -> "INPUT").
    The folder is renamed as a whole, so every file inside moves with it.
    On a case-sensitive disk where both exist, the files are moved across
    one by one and a file already in the target is never overwritten (it
    stays in the old folder). Returns a note of what was done, or ""."""
    import shutil
    try:
        entries = os.listdir(parent)
    except OSError:
        return ""
    if name in entries:
        others = [e for e in entries if e != name and e.upper() == name.upper()
                  and os.path.isdir(os.path.join(parent, e))]
        moved = 0
        for old in others:          # case-sensitive disk: merge, never overwrite
            for root, _dirs, files in os.walk(os.path.join(parent, old)):
                rel = os.path.relpath(root, os.path.join(parent, old))
                dest_root = os.path.normpath(os.path.join(parent, name, rel))
                os.makedirs(dest_root, exist_ok=True)
                for fn in files:
                    dest = os.path.join(dest_root, fn)
                    if not os.path.exists(dest):
                        shutil.move(os.path.join(root, fn), dest)
                        moved += 1
        return f"merged {moved} file(s) into {name}" if moved else ""
    old = next((e for e in entries if e.upper() == name.upper()
                and os.path.isdir(os.path.join(parent, e))), None)
    if not old:
        return ""
    src, tmp, dest = (os.path.join(parent, old), os.path.join(parent, name + ".__renaming"),
                      os.path.join(parent, name))
    try:
        os.rename(src, tmp)        # two steps: a case-only rename in one step
        os.rename(tmp, dest)       # is not reliable on every Windows share
        return f"renamed {old} -> {name}"
    except OSError:
        if os.path.isdir(tmp) and not os.path.exists(src):
            try:
                os.rename(tmp, src)    # put it back exactly as it was
            except OSError:
                pass
        return ""


def ensure_structure(template_keys=(), status_names=()):
    """Re-create the whole working-folder structure under the Folder Path
    when any of it is missing (e.g. deleted by hand) - run at every service
    start. Creates only what is missing; never deletes or moves anything.
    The Folder Path itself is created too, as long as its drive exists.
    Returns the list of folders it had to create.
    Sample: ensure_structure(["PT\\PART\\Services_Chennai"], ["READY TO LOAD"])"""
    base = (load_config().get("folder_path") or "").strip()
    if not base:
        return []
    drive = os.path.splitdrive(os.path.abspath(base))[0]
    if drive and not os.path.isdir(drive + os.sep):
        return []          # drive not there (unplugged/renamed): never guess another
    wanted = [base]
    # Older installs made these in mixed case ("Input", "New_Format"):
    # rename them to capitals, files and all, before anything else.
    for name in (INPUT_DIR, OUTPUT_DIR, NEW_FORMAT_DIR, TRAINED_FORMAT_DIR, ALL_INVOICES_DIR):
        _capitalise_folder(base, name)
    f = {"input": os.path.join(base, INPUT_DIR), "output": os.path.join(base, OUTPUT_DIR)}
    wanted += [f["input"], f["output"], os.path.join(base, NEW_FORMAT_DIR),
               os.path.join(base, TRAINED_FORMAT_DIR), os.path.join(base, ALL_INVOICES_DIR),
               os.path.join(base, ORIGINAL_UPLOADS_DIR)]
    for key in template_keys or ():
        parts = [p for p in str(key).replace("\\", "/").split("/") if p]
        if len(parts) >= 3:
            wanted += [os.path.join(f["input"], *parts), os.path.join(f["output"], *parts)]
    wanted += [os.path.join(base, _safe_folder(s)) for s in status_names or ()]
    created = []
    for path in wanted:
        if not os.path.isdir(path):
            try:
                os.makedirs(path, exist_ok=True)
                created.append(path)
            except OSError:
                pass
    folders(create=True)
    return created


def ensure_status_folders(status_names):
    """Create a folder for each status value; returns {status: path}."""
    return {s: status_folder(s, create=True) for s in (status_names or [])}


def find_pdf(filename):
    """Locate a PDF/image by name anywhere under the Folder Path (Input or any
    status folder), skipping Output/New_Format/Trained_format/ALL_INVOICES -
    falling back to ALL_INVOICES itself only if the name isn't found
    anywhere else (an orphaned archive copy whose original status-folder
    file and database row are both gone - see database.completed_invoices's
    orphan rows - still needs to be viewable/downloadable from its only
    remaining copy). '' if missing."""
    base = (load_config().get("folder_path") or "").strip()
    if not base or not filename:
        return ""
    filename = os.path.basename(filename)
    for root, dirs, files in os.walk(base):
        if root == base:
            dirs[:] = [d for d in dirs if not _skip_dir(d)]
        if filename in files:
            return os.path.join(root, filename)
    for archive in (ALL_INVOICES_DIR, ORIGINAL_UPLOADS_DIR):
        candidate = os.path.join(base, archive, filename)
        if os.path.isfile(candidate):
            return candidate
    return ""


def move_pdf_to_original_uploads(src_path):
    """Keep a multi-invoice PDF, as uploaded, in <Folder Path>/ORIGINAL_UPLOADS
    once it has been split into one PDF per invoice. An older copy of the
    same name there is replaced. Returns the destination path, or "".
    Sample: move_pdf_to_original_uploads(r"D:\\PIIPS\\INPUT\\PT\\EXPENSES\\X\\bills.pdf")"""
    base = (load_config().get("folder_path") or "").strip()
    if not base or not src_path or not os.path.isfile(src_path):
        return ""
    target = os.path.join(base, ORIGINAL_UPLOADS_DIR)
    dest = os.path.join(target, os.path.basename(src_path))
    try:
        os.makedirs(target, exist_ok=True)
        if os.path.exists(dest):
            os.remove(dest)
        shutil.move(src_path, dest)
    except OSError:
        return ""
    return dest


_REASONS_FILE = "_reasons.json"


def unsupported_reasons():
    """{file name: why it was rejected} for the UNSUPPORTED folder. Those
    files have no database row, so the reason is kept beside them."""
    folder = status_folder("UNSUPPORTED", create=False)
    try:
        with open(os.path.join(folder, _REASONS_FILE), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, TypeError, ValueError):
        return {}


_REASONS_LOCK = threading.Lock()   # runs side by side write the same file


def save_unsupported_reason(filename, reason):
    """Record why `filename` was moved to UNSUPPORTED, dropping entries whose
    file has since left the folder."""
    folder = status_folder("UNSUPPORTED", create=True)
    if not folder:
        return
    with _REASONS_LOCK:
        reasons = {f: r for f, r in unsupported_reasons().items()
                   if os.path.isfile(os.path.join(folder, f))}
        reasons[filename] = str(reason)
        with open(os.path.join(folder, _REASONS_FILE), "w", encoding="utf-8") as fh:
            json.dump(reasons, fh, ensure_ascii=False, indent=1)


def move_pdf_to_status(filename, status_name, src_path=None):
    """
    Move a processed PDF into its status folder under the Folder Path.

    If `src_path` is given and exists it is moved directly; otherwise the file
    is located by name across the Folder Path (skipping the Input/Output/
    New_Format/Trained_format reserved subfolders and the other status
    folders). Returns the destination path, or "" if nothing was moved.
    """
    base = (load_config().get("folder_path") or "").strip()
    if not base or not filename:
        return ""
    target = status_folder(status_name, create=True)
    if not target:
        return ""

    src = src_path if (src_path and os.path.isfile(src_path)) else None
    if not src:
        for root, dirs, files in os.walk(base):
            if root == base:  # don't descend into extraction/training folders
                dirs[:] = [d for d in dirs if not _skip_dir(d)]
            if os.path.abspath(root) == os.path.abspath(target):
                continue
            if filename in files:
                src = os.path.join(root, filename)
                break

    if not src or not os.path.isfile(src):
        return ""
    dest = os.path.join(target, filename)
    if os.path.abspath(src) == os.path.abspath(dest):
        return dest
    try:
        if os.path.exists(dest):
            os.remove(dest)
        shutil.move(src, dest)
    except OSError:
        return ""
    if str(status_name or "").strip().upper() != "UNSUPPORTED":
        drop_stale_unsupported(filename, dest)
    return dest


def drop_stale_unsupported(filename, dest):
    """A re-uploaded Unsupported PDF that has now reached another status: its
    old copy in UNSUPPORTED (and the reason kept for it) is removed, so it
    is no longer counted there. Only when the old copy is the very same PDF
    byte for byte - another bill with the same file name is left alone.
    Sample: drop_stale_unsupported("x.pdf", "D:/Up/READY TO LOAD/x.pdf") -> True"""
    import filecmp
    folder = status_folder("UNSUPPORTED", create=False)
    if not folder or not filename or not dest:
        return False
    stale = os.path.join(folder, filename)
    try:
        if (os.path.abspath(stale) == os.path.abspath(dest) or not os.path.isfile(stale)
                or not filecmp.cmp(stale, dest, shallow=False)):
            return False
        os.remove(stale)
    except OSError:
        return False
    with _REASONS_LOCK:
        reasons = unsupported_reasons()
        if reasons.pop(filename, None) is not None:
            try:
                with open(os.path.join(folder, _REASONS_FILE), "w", encoding="utf-8") as fh:
                    json.dump(reasons, fh, ensure_ascii=False, indent=1)
            except OSError:
                pass
    return True


def move_pdf_to_input(filename, status_name, relpath):
    """
    File Explorer's retry action (Unsupported/Pending In SF/Deleted tabs):
    move `filename` out of `status_name`'s folder and back into
    <Input>/<dirname(relpath)>, ready for reprocessing.

    Looks ONLY in status_folder(status_name) (where the tab it was retried
    from expects it) and, failing that, in the destination Input folder
    itself (a prior retry already moved it there but a later step failed -
    retrying again should not error out just because there's nothing left to
    move). Deliberately does NOT fall back to a Folder-Path-wide search or
    the ALL_INVOICES archive the way find_pdf/move_pdf_to_status do - a
    missing status-folder copy is a real problem worth surfacing, not
    something to paper over by relocating an unrelated archived duplicate.

    Returns (dest_path, already_there) - ("", False) if not found anywhere.
    """
    base = (load_config().get("folder_path") or "").strip()
    filename = os.path.basename(filename or "")
    if not base or not filename or not relpath:
        return "", False

    rel_dir = "/".join(
        p for p in os.path.dirname(relpath.replace("\\", "/")).split("/") if p
    )
    dest_dir = os.path.join(base, INPUT_DIR, *rel_dir.split("/")) if rel_dir else os.path.join(base, INPUT_DIR)
    dest = os.path.join(dest_dir, filename)

    if os.path.isfile(dest):
        return dest, True

    src = os.path.join(status_folder(status_name), filename)
    if not os.path.isfile(src):
        return "", False

    try:
        os.makedirs(dest_dir, exist_ok=True)
        shutil.move(src, dest)
    except OSError:
        return "", False
    return dest, False


def expire_stale_files(status_name, days, target_status):
    """Move any PDF sitting in `status_name`'s folder for more than `days`
    (by filesystem modified time) into `target_status`'s folder. Used for
    a status that never gets a database row at all - UNSUPPORTED, a pure
    exception + file move (see processor.py) - so filesystem age is the
    only "how long has this sat unresolved" signal available; a status
    with real tracker rows (Data Mismatch/Excluded/New Template) is aged
    off LastModifiedDatetime instead - see database.expire_stale_unresolved.
    Returns the list of filenames moved.

    Sample: expire_stale_files('UNSUPPORTED', 10, 'MANUALLY UPDATED')"""
    src_folder = status_folder(status_name, create=False)
    if not src_folder or not os.path.isdir(src_folder):
        return []
    cutoff = time.time() - days * 86400
    moved = []
    for fname in os.listdir(src_folder):
        src = os.path.join(src_folder, fname)
        if not os.path.isfile(src):
            continue
        try:
            if os.path.getmtime(src) > cutoff:
                continue
        except OSError:
            continue
        if move_pdf_to_status(fname, target_status, src_path=src):
            moved.append(fname)
    return moved


def copy_pdf_to_all_invoices(src_path, dest_filename):
    """Copy a Posted/Completed invoice's PDF into <Folder Path>/ALL_INVOICES
    under a new name (invoice no + vendor name), leaving the original where
    it is. Returns the destination path, or "" if the copy didn't happen.
    Sample: copy_pdf_to_all_invoices(r"D:\\PIIPS\\Posted\\inv1.pdf", "INV-102_Acme Corp.pdf")
    """
    base = (load_config().get("folder_path") or "").strip()
    if not base or not src_path or not dest_filename or not os.path.isfile(src_path):
        return ""
    target = os.path.join(base, ALL_INVOICES_DIR)
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        return ""
    dest = os.path.join(target, dest_filename)
    try:
        shutil.copy2(src_path, dest)
    except OSError:
        return ""
    return dest
