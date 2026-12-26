# PIIPS - Purchase Invoice Intelligent Processing System

PIIPS reads supplier invoice PDFs, turns them into NAV-ready purchase data,
checks them, and tracks each invoice from upload to "Completed in NAV".

## Folder map

| Folder / file | What it is | Edit? |
|---|---|---|
| `main.py` | Start point. The service runs `uvicorn main:app --host 127.0.0.1 --port 8000`. | Rarely. Keep the name: the Windows service uses it. |
| `backend/` | All Python code, grouped by job. See [backend/README.md](backend/README.md). | **Yes**, this is where developers work. |
| `frontend/` | The web screens (React + Vite). Code is in `frontend/src`. | **Yes**, in `frontend/src` and `frontend/public`. |
| `sql/` | One-time database upgrade scripts for servers (run by hand). | Yes, when a new release needs one. |
| `docs/` | Deployment runbook (`Deploy_To_Network.txt`) and deployment notes. | Yes. |
| `manuals/` | User / admin / developer manuals (PDF), shown in the Manuals menu. | Replace the PDFs when the app changes. |
| `assets/logo/` | PIIPS logo source files. | Only for a logo change. |
| `required_softwares/` | Installers needed on a new server (NSSM, IIS URL Rewrite, ARR). | **No** - outside software, used as is. |
| `web.config` | IIS settings that pass the site through to the backend. | Only for IIS changes. |
| `requirements.txt` | Exact Python library versions. | Only when adding/upgrading a library. |
| `CHANGELOG.md` | What changed in each release. | Yes, every release. |

### Files each server keeps for itself - never edit by hand, never copy between servers

| File / folder | What it is |
|---|---|
| `config.json` | Database connection, folder paths and settings. Changed from the Configuration screens. |
| `format_model.json` | Trained invoice templates. Changed only by Training. (Copied to UAT/live by hand at release.) |
| `model_backups/` | Automatic backups of `format_model.json` taken before each training. |
| `New_Format/`, `announcement_media/`, `logs/` | Data the app writes while running. |

### Never edit - outside libraries and build output

| Folder | What it is |
|---|---|
| `venv/` | Python libraries (installed from `requirements.txt`). |
| `frontend/node_modules/` | JavaScript libraries (installed by `npm install`). |
| `frontend/dist/` | Built screens (made by `npm run build`). |
| `__pycache__/` | Python's own compiled files. |

### Local only (not in git)

| Folder | What it is |
|---|---|
| `sample_input/` | Test invoice PDFs used for before/after checks. Do not move or rename. |
| `tools/` | Developer scripts (database clean, checks). |

## How an invoice flows

1. **Upload** - File Explorer screen puts PDFs into the Input folder (`backend/api/app.py`).
2. **Run** - a batch run or the scheduler starts (`backend/services/processor.py`, `scheduler.py`).
3. **Read** - each PDF is read: text or OCR, template match, header fields, lines, checks
   (`backend/reading/`, see its README).
4. **Decide** - the invoice gets a status (READY TO LOAD, DATA MISMATCH, UNSUPPORTED, ...)
   and is saved (`backend/db/database.py`); the PDF moves to its status folder (`backend/db/config_store.py`).
5. **Use** - Excel export, Service First checks, Load / Post / Complete in NAV
   (`backend/services/`).

## Run locally

```
venv\Scripts\python -m uvicorn main:app --host 127.0.0.1 --port 8000
cd frontend && npm run build      # after any screen change
```
