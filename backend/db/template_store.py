"""
Business templates for PIIPS.

A template is identified by an entity (PI / PT / PB), an invoice type
(PART / SERVICE) and a name (e.g. "Services_Chennai", "trichy/service"). It
holds a PO number format and the static/constant values written into each
Excel sheet's columns for that template.

On save, the folder  <pdf_folder>/<entity>/<invoice_type>/<name>  must
already exist (the name may contain "/" for nested folders); otherwise the
save is rejected.

Stored in SQL Server (tbl_Template + tbl_TemplateStaticValue). The in-memory
shape used by the API and the processor is unchanged:

    { "Static_Values": { "PT\\PART\\Services_Chennai": {
        "PO_Number_Format": "PO-2627-",
        "Purchase Header": { "Document Type": "Order", ... },
        "Purchase Line":   { ... },
        "Reservation Entry": { ... }
    } } }
"""

import os
import re

from backend.db import config_store


from backend.paths import PROJECT_ROOT
BASE_DIR = PROJECT_ROOT  # project top folder (config.json, format_model.json, frontend/)

ENTITIES = ["PI", "PT", "PB"]

INVOICE_TYPES = ["PART", "SERVICE", "EXPENSES"]

SHEETS = ["Purchase Header", "Purchase Line", "Reservation Entry"]

# Folder level a GST-unregistered vendor template lives under:
# PT\SERVICE\UnRegistered\Outlocation (a registered one stays
# PT\SERVICE\Outlocation - unchanged).
UNREGISTERED_DIR = "UnRegistered"


def unregistered_name(name, gst_unregistered):
    """The template name as stored. A registered vendor template keeps its
    name exactly as typed (existing templates and folders never change).
    An unregistered one gets the UnRegistered level in front - never
    doubled when the name was typed with it already.
    Sample: unregistered_name('Outlocation', True) -> 'UnRegistered\\Outlocation'"""
    if not gst_unregistered:
        return name
    rest = re.sub(r"(?i)^(?:unregistered\s*[\\/]+\s*)+", "", (name or "").strip())
    return f"{UNREGISTERED_DIR}\\{rest}" if rest else ""


def load():
    """{"Static_Values": {key: entry}} for EVERY template, active and
    inactive alike (each entry carries "IsActive") - the Template screen
    lists/toggles both. A caller that must only ever use an ACTIVE
    template (see static_for_path) checks "IsActive" on the entry itself;
    this function does not filter it out. Returns an empty set if the
    database is unavailable."""
    try:
        from backend.db import database
        return {"Static_Values": database.get_templates_data()}
    except Exception:  # noqa: BLE001 - DB optional at read time
        # Do NOT hide the cause: historically this silently returned an
        # empty set, so a template-read failure looked exactly like
        # "no templates" on screen with nothing in the log. Print the
        # real error so the Template screen going empty is diagnosable.
        import traceback
        print("[template_store.load] get_templates_data failed, returning empty template list:")
        traceback.print_exc()
        return {"Static_Values": {}}


def folder_for(entity, invoice_type, name):
    """
    Absolute folder path for a template (under the Input folder), and the
    configured Input base.
    e.g. <folder_path>/Input/<entity>/<invoice_type>/<name>.
    """
    folders = config_store.folders(create=False)
    base = folders.get("input", "") if folders else ""
    parts = [p for p in name.replace("\\", "/").split("/") if p]
    folder = os.path.join(base, entity, invoice_type, *parts) if base else ""
    return folder, base


def save_template(entity, invoice_type, name, po_format, static, user_id=None, original_key=None,
                   allow_scanned_pdfs=False, gst_unregistered=False):
    """`original_key`, when given and different from the key this call
    computes, is a RENAME (Template Edit screen's Template name field,
    admin-editable): the existing folder is moved to the new name and the
    existing DB row is updated in place - see usp_SaveTemplate. Entity and
    Invoice Type stay fixed in the UI (only `name` is editable there), but
    this is written generically off `original_key` in case that ever
    changes. `allow_scanned_pdfs`: whether a scanned/photocopied invoice
    under this template is OCR-extracted instead of rejected outright -
    see processor.py's _allow_scanned_for. `gst_unregistered`: the
    template's vendors have no GSTIN - the template goes under the
    UnRegistered level (PT\\SERVICE\\UnRegistered\\Outlocation)."""
    entity = (entity or "").strip()
    invoice_type = (invoice_type or "").strip()
    name = unregistered_name((name or "").strip().strip("/\\ "), gst_unregistered)

    if entity not in ENTITIES:
        raise ValueError(f"Entity must be one of {', '.join(ENTITIES)}.")
    if invoice_type not in INVOICE_TYPES:
        raise ValueError(f"Invoice type must be one of {', '.join(INVOICE_TYPES)}.")
    if not name:
        raise ValueError("Template name is required.")

    folder, base = folder_for(entity, invoice_type, name)
    if not base:
        raise ValueError("Folder Path is not configured. Save it under Configuration first.")

    key = f"{entity}\\{invoice_type}\\{name}"
    is_rename = bool(original_key) and original_key != key
    is_new = not original_key

    # A genuinely new/unique name always goes straight through - this only
    # fires on an actual collision with an existing key (rename landing on
    # one, or a fresh create reusing one), never for editing a template
    # under its own unchanged key.
    if is_new or is_rename:
        existing = load()["Static_Values"].get(key)
        if existing is not None:
            if existing.get("IsActive", True):
                raise ValueError(f'A template named "{name}" already exists.')
            raise ValueError(
                f'You cannot create a template with the name "{name}" - one '
                "template with the name is in inactive status. Kindly "
                "activate it."
            )

    if is_rename:
        old_parts = original_key.split("\\")
        if len(old_parts) < 3:
            raise ValueError(f"Can't resolve the current template's folder from key {original_key!r}.")
        from backend.db import database
        if database.template_folder_has_batches(old_parts[0], old_parts[1], "\\".join(old_parts[2:])):
            raise ValueError(
                "Can't rename this template - it already has invoices/batches "
                "processed under it. Only a template with no batches yet can "
                "be renamed."
            )
        old_folder, _ = folder_for(old_parts[0], old_parts[1], "\\".join(old_parts[2:]))
        if old_folder and os.path.isdir(old_folder):
            if os.path.exists(folder):
                raise ValueError(f"Can't rename: a folder already exists at {folder}.")
            try:
                os.makedirs(os.path.dirname(folder), exist_ok=True)
                os.rename(old_folder, folder)
            except OSError as exc:
                raise ValueError(f"Could not rename the template folder: {exc}")
        else:
            # The old folder is already gone/never existed - nothing to
            # move, just make sure the new one is there.
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"Could not create the template folder: {folder} ({exc})")
    else:
        # Create the template's folder under Input (<Input>/<entity>/<invoice_type>/<name>).
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"Could not create the template folder: {folder} ({exc})")

    clean_static = {
        sheet: {k: v for k, v in (static or {}).get(sheet, {}).items() if k}
        for sheet in SHEETS
    }

    from backend.db import database
    try:
        database.save_template(entity, name, key, po_format or "", clean_static, user_id, invoice_type,
                                old_template_key=original_key if is_rename else None,
                                allow_scanned_pdfs=allow_scanned_pdfs,
                                gst_unregistered=gst_unregistered)
    except Exception as exc:  # noqa: BLE001 - most likely UQ_Template on a stale/inactive key
        if is_rename:
            raise ValueError(f'Could not rename to "{name}" - that key may already be in use: {exc}')
        raise

    # The History popup only ever showed activate/deactivate events - a
    # template's own creation (and rename) never left a trace there at all.
    if is_new:
        database.log_event("TEMPLATE_CREATED", entity="TEMPLATE", invoice_no=key,
                            user_id=user_id, detail=f"Template created: {key}")
    elif is_rename:
        database.log_event("TEMPLATE_RENAMED", entity="TEMPLATE", invoice_no=key,
                            user_id=user_id, detail=f"Template renamed: {original_key} -> {key}")
    return key, folder


def entity_type_name_from_relpath(rel):
    """
    Parse (entity, invoice_type, name) from a path already relative to the
    Input root, e.g. "PT/PART/Services_Chennai/inv1.pdf" (same shape as
    tbl_InputFile_Log.RelPath). Returns (None, None, None) if not resolvable
    (e.g. fewer than 4 path segments) — independent of whether a template is
    actually defined for that path.
    """
    if not rel:
        return None, None, None
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if len(parts) < 4:            # need entity / invoice_type / name / file
        return None, None, None

    entity, invoice_type = parts[0], parts[1]
    # A GST-unregistered vendor template sits one level deeper, under
    # UnRegistered (PT/SERVICE/UnRegistered/Outlocation/inv.pdf), and is
    # stored as "UnRegistered\\Outlocation". Only that exact third folder;
    # every registered path is read exactly as before.
    if len(parts) >= 5 and parts[2].lower() == UNREGISTERED_DIR.lower():
        return entity, invoice_type, UNREGISTERED_DIR + "\\" + "/".join(parts[3:-1])
    name = "/".join(parts[2:-1])   # everything between invoice_type and filename
    return entity, invoice_type, name


def _split_path(input_folder, pdf_path):
    """
    Parse (entity, invoice_type, name) from a PDF located under
    <input_folder>/<entity>/<invoice_type>/<name>/<file>. Returns
    (None, None, None) if not resolvable — independent of whether a
    template is actually defined for that path.
    """
    if not input_folder:
        return None, None, None
    try:
        rel = os.path.relpath(pdf_path, input_folder)
    except ValueError:
        return None, None, None
    return entity_type_name_from_relpath(rel)


def invoice_type_for_path(input_folder, pdf_path):
    """Invoice type (PART/SERVICE) parsed directly from a PDF's path, or
    None if it can't be resolved."""
    return _split_path(input_folder, pdf_path)[1]


def static_for_path(input_folder, pdf_path):
    """
    Given a PDF located under <input_folder>/<entity>/<invoice_type>/<name>/...,
    return (static_entry, key) for that template, or ({}, None) if the PDF
    is not inside an entity/invoice_type/template subfolder, the template
    isn't defined, or it's been deactivated (an inactive template is never
    used for live processing, only shown/toggled on the Template screen).
    """
    entity, invoice_type, name = _split_path(input_folder, pdf_path)
    if entity is None:
        return {}, None

    key = f"{entity}\\{invoice_type}\\{name}"
    entry = load()["Static_Values"].get(key)
    if entry is not None and not entry.get("IsActive", True):
        entry = None
    return (entry or {}), (key if entry else None)


def delete_template(key, user_id=None):
    """Soft-delete (deactivate) a template. Refuses while any batch it
    produced hasn't reached Completed yet (see
    database.template_incomplete_batches) - raises ValueError listing
    them. Returns True if one was found."""
    from backend.db import database
    parts = key.split("\\")
    if len(parts) >= 3:
        incomplete = database.template_incomplete_batches(parts[0], parts[1], "\\".join(parts[2:]))
        if incomplete:
            listing = "\n".join(f"- {b['batch']} ({b['status']})" for b in incomplete)
            raise ValueError(
                "Can't deactivate - the following batches are not yet "
                f"Completed:\n{listing}\nComplete them, then come back and "
                "deactivate the template."
            )
    return database.delete_template(key, user_id)


def activate_template(key, user_id=None):
    """Reactivate a soft-deleted template. Returns True if one was found."""
    from backend.db import database
    return database.activate_template(key, user_id)
