# backend - PIIPS Python code

Import a module by its folder, for example
`from backend.db import database` or `from backend.reading.proof import unproven`.
Paths to files in the project top folder (`config.json`, `format_model.json`,
`frontend/dist`, `manuals/`) come from `backend/paths.py` (`PROJECT_ROOT`).

## api/ - what the screens call

| File | Purpose |
|---|---|
| `app.py` | Every web request the screens send (upload, run, dashboard, lifecycle, training, settings, publish). |
| `security.py` | Login tokens and who may call what (roles). |

## reading/ - reading one invoice PDF (in the order they run)

| File | Purpose |
|---|---|
| `extract_worker.py` | Runs inside each reader process; starts the reading of one PDF. |
| `ocr_engine.py` | Gets the text: PDF text for original PDFs, OCR (with second looks) for scans. |
| `format_model.py` | Finds which trained template the invoice matches; Training saves templates. |
| `anchor_extract.py` | Reads header fields (invoice No., date, GST No., addresses) next to their captions. |
| `invoice_schema.py` | Builds the final invoice data: header, lines, tax, totals. |
| `proof.py` | For scans: checks every value against the page; GST No. shape correction. |
| `gl_code.py` | Hand-written G/L code (SERVICE / EXPENSES). |
| `vendor_code.py` | NAV vendor code (SERVICE). |
| `buyer_order.py` | Buyer's order (PO) number. |
| `pin_code.py` | PIN code vs state check (warning only). |
| `telecom_statement.py` | Telecom "charges summary" bills. |
| `english_words.py` | Spelling help for scanned addresses. |

## db/ - storage

| File | Purpose |
|---|---|
| `database.py` | All SQL Server access; creates/updates its own tables and procedures at start-up. |
| `config_store.py` | `config.json` settings, folder paths, moving PDFs between status folders. |
| `template_store.py` | Business templates (the upload template choices). |
| `secret_store.py` | Protects stored passwords/keys. |

## services/ - jobs and outputs

| File | Purpose |
|---|---|
| `processor.py` | Batch runs: reader pool, memory limit, status decision, saving results. |
| `scheduler.py` | Timed runs (Scheduler menu). |
| `service_api.py` | Service First / NAV checks. |
| `excel_export.py` | Excel export of batches. |
| `report_pdf.py` | PDF export for the Reports menu. |
| `mailer.py` | Emails (new user, password reset). |
| `deploy.py` | Publish menu: stages a build for UAT / live. |

## Rules

- Never put a fixed value in place of something the PDF did not show clearly; leave it blank.
- After changing anything in `reading/`, re-read the `sample_input` PDFs and compare with before.
- New database columns go in `database.py`'s start-up DDL so every server gets them.
