# Changelog

This file is the one place to check **which version is where, when it was
released, what it contains and how it differs from the version before**.

- The tables at the top give every version's dates and times (IST), commits,
  UAT and live publishes, specifications and differences.
- Below them, each version has its own detailed section, newest first.

## How versions are tracked

On every release:

1. Bump `version=` in `backend/api/app.py`. This is the number the app shows.
2. Add a dated section below, with the time, for example
   `## 2.5 — 2026-12-28 18:30`. Move the in-progress items into it.
3. Add a row to **Release history**, **Version specifications** and
   **Differences between versions**.
4. Tag the release commit in git as `vX.Y` (for example `v2.5`), and push the
   tag.
5. When it is published, record the date and time in **Live publish log**.
   Record the UAT server publish date and time too.

Notes on the data below:

- **Times** are commit and push times taken from git (IST).
- **UAT column:** this is when the git `uat` branch was updated. The UAT
  server itself is published by hand, and that time was not always recorded.
- **Live publishes up to 2026-11-16** are the git `live` branch updates.
- **The 2026-12-20 go-live** was published by hand (robocopy), not through the
  `live` branch. Its exact time was not recorded.
- **Version ranges** are the commits made while that version was current.
- **2.3.1 is a label given afterwards.** The app still showed `2.3` during
  that period.
- **The 2.2 and 2.2.1 detailed sections** were written at the time of each
  version bump. Some of their items are work done just before the bump.
- **`format_model.json`** holds the trained invoice formats. It is not in
  git, so it is copied to UAT and live by hand. Format counts are given only
  where they were recorded.

## Release history

| Version | Released (IST) | First commit | Last commit | Commits | UAT (git `uat` branch updates) | Live publish | Headline |
|---|---|---|---|---|---|---|---|
| **2.5** (in progress) | Not released yet | `ffb4905` 2026-12-21 15:23 | `4b062b4` 2026-12-24 16:57 | 8 | 2026-12-21 15:23 → 2026-12-24 16:57 (6 updates) | **Not live** | Multi-invoice split, GST Unregistered templates, Precision Group logo that follows the theme |
| **2.4** | 2026-12-08 19:10 (version set to 2.4) | `a9b8d63` 2026-11-24 14:32 | `7392711` 2026-12-18 19:34 | 34 | 2026-11-30 16:53 → 2026-12-16 15:45 (13 updates); the rest reached `uat` with the 2026-12-21 15:23 update | **2026-12-20 go-live**, by hand, code `7392711`, time not recorded | EXPENSES invoice type, proven-values-only scans, Scheduler, Performance Settings |
| **2.3.1** (label given afterwards; app showed 2.3) | 2026-09-24 18:58 (first commit after 2.3) | `fbe5aee` 2026-09-24 18:58 | `f47ed89` 2026-11-16 17:35 | 66 | 2026-09-24 20:30 → 2026-11-03 16:51 | 2026-09-26 16:02, 2026-10-06 11:16, 2026-10-31 17:20, 2026-11-16 17:36 | Parallel reading, who/when tracking, Invoice Search, Completed Invoices, Reports |
| **2.3** | 2026-09-24 18:26 | `7297246` 2026-09-24 18:26 | `7297246` (single release commit) | 1 | 2026-09-24 20:30 | 2026-09-26 16:02 (together with early 2.3.1 work) | Server-side sign-in security, reading sweep, two new templates |
| **2.2.1** | 2026-09-03 19:25 | `77c87a1` 2026-09-03 19:25 | `740fec8` 2026-09-21 17:58 | 22 | 2026-09-08 16:52, 2026-09-11 14:38, 2026-09-11 18:23 | No live update of its own; went live 2026-09-26 16:02 with 2.3 | Viewer role, Screen Access, download block on missing Buyer Order No. |
| **2.2** | 2026-08-30 10:22 | `b9c71bf` 2026-08-30 10:22 | `9f66553` 2026-09-02 17:52 | 10 | 2026-08-30 10:44 → 14:08 (6 updates) | No live update of its own; went live 2026-09-26 16:02 with 2.3 | Changelog started, Manually Updated status, Part Description Mapping |
| **2.1** | 2026-08-13 19:48 | `046712f` 2026-08-13 19:48 | `3ffbee1` 2026-08-29 17:11 | 72 | 2026-08-13 19:49 → 2026-08-29 17:12 | 2026-08-14 16:33 (first real code), 9 updates on 2026-08-19, 2026-08-20 17:40 | First release |

## Live publish log

| # | Live publish (IST) | How | Live commit | Code carried up to | Version |
|---|---|---|---|---|---|
| 1 | 2026-08-13 19:52 | git `live` branch | `767e883` | Empty placeholder (no application code) | none |
| 2 | 2026-08-14 16:33 | git `live` branch | `b3166c9` | `fbc3749` | 2.1 (first real code) |
| 3 | 2026-08-19 01:44, 03:22, 13:59, 15:32, 17:47, 18:02, 18:14, 19:03, 19:15 | git `live` branch (9 merges) | `b806c9d` … `18b9507` | 2.1 fixes of that day | 2.1 |
| 4 | 2026-08-20 17:40 | git `live` branch | `634e175` | `bde5482` | 2.1 |
| 5 | 2026-09-26 16:02 | git `live` branch | `c697efa` | `8a10ba8` (2026-09-26 16:00) | 2.2 + 2.2.1 + 2.3 + early 2.3.1 |
| 6 | 2026-10-06 11:16 | git `live` branch | `30620c0` | `cf8235f` | 2.3.1 |
| 7 | 2026-10-31 17:20 | git `live` branch | `45fcb1b` | `775f948` | 2.3.1 |
| 8 | 2026-11-16 17:36 | git `live` branch (last update of the branch) | `5639045` | `4ca35ce` (`f47ed89`, made a minute earlier, was not in it and went live with 2.4) | 2.3.1 |
| 9 | 2026-12-20 (time not recorded) | **By hand** (robocopy to the live server; `format_model.json` copied by hand) | — (git `live` branch not updated) | `7392711` (Development on 2026-12-18 19:34) | **2.4 (go-live)** |
| — | — | — | — | 2.5 is on Development, `uat` and `stable` only | 2.5 not live |

## Version specifications

| Version | App shows | Invoice types | Roles | Menus / screens added | Database changes | Trained formats |
|---|---|---|---|---|---|---|
| **2.5** | 2.4 (to be bumped to 2.5 at release) | PART, SERVICE, EXPENSES; any type can be a **GST Unregistered** template | Super Admin, Admin, Accounts, User, Viewer | Performance Settings → SQL Server memory panel; "GST Unregistered vendor template" checkbox on Template | `tbl_Template.GstUnregistered`; new `ORIGINAL_UPLOADS` folder under the Folder Path | 124 (2026-12-24, after 6 new formats); 118 on 2026-12-23 |
| **2.4** | 2.4 | PART, SERVICE, **EXPENSES** (new) | Super Admin, Admin, Accounts, User, Viewer | Scheduler, Performance Settings, File Explorer Unsupported / Pending in SF / Deleted tabs, Edit User | `tbl_Template.AllowScannedPdfs`, `tbl_User.FullName`, tracker `IsDeleted` / `DeletedByID` / `DeletedDatetime`, `tbl_Schedule`, `G/L CODE DOESN'T EXIST` status, `DELETED` status folder, `sql/PIIPS_Live_OneTime_Update.sql` for live | Not recorded at go-live |
| **2.3.1** | 2.3 | PART, SERVICE | Super Admin, Admin, Accounts, User, Viewer | Invoice Search, Completed Invoices, Reports, login history, configuration History | Who/when tracking columns on tracker, header, lines, `tbl_BatchDownload` (incl. `LastDocNo` / `LastEntryNo`), `tbl_Audit_Event`, `tbl_User` login fields; template Active/Inactive; Reports stored procedures | Not recorded |
| **2.3** | 2.3 | PART, SERVICE | Super Admin, Admin, Accounts, User, Viewer | — | `auth_secret` in `config.json` (signed sign-in tokens) | 75 |
| **2.2.1** | 2.2.1 | PART, SERVICE | Super Admin, Admin, Accounts, User, **Viewer** | Screen Access, Template rename | `DisplayOrder` on `tbl_status` | Not recorded |
| **2.2** | 2.2 | PART, SERVICE (scanned PDFs allowed per type) | Super Admin, Admin, Accounts, User, Viewer | Part Description Mapping (refined) | `MANUALLY UPDATED` status | Not recorded |
| **2.1** | 2.1 | PART, SERVICE | Super Admin, Admin, Accounts, User | Dashboard, File Explorer, Templates, Training, Load / Post / Complete, Users, Announcements, Mail Server, Database Configuration | Base schema | Not recorded |

## Differences between versions

### 2.5 vs 2.4 (in progress)

- A PDF holding several invoices is split into **one PDF per invoice**.
  - Each invoice is checked on its own.
  - The original file is kept in `ORIGINAL_UPLOADS`.
- **GST Unregistered templates** are added, stored under
  `<Entity>\<Type>\UnRegistered\<Name>`. Freelancer and unregistered bills
  are now read correctly.
- **Batch downloads:**
  - The rules apply per Document No. format, so the PART, SERVICE and
    EXPENSES teams can download side by side.
  - The Document No. format comes from the invoice's own upload template.
- **SQL Server memory panel** in Performance Settings.
- A "Network issue" message replaces the web server's "Bad Gateway" page.
- **Precision Group logo:** the PIIPS logo is now the Precision Group gem,
  in silver, tinted by the selected theme. The login page and its text boxes
  follow the theme as well.
- Green-to-blue progress colours.
- **Freelancer bills:** dates printed as "DT: 15 Oct. .26" are read, and a
  "Rate" such as "1/1000" or "2000/3" gives the correct Qty × Rate.

### 2.4 vs 2.3.1

- New **EXPENSES** invoice type:
  - each line gets the hand-written G/L code;
  - new `G/L CODE DOESN'T EXIST` status;
  - telecom and utility statements are read.
- **Scanned bills use only proven values.** Anything doubtful goes to
  Unsupported "Poor PDF" with the field names.
- **Allow scanned PDFs** moved from a Configuration switch per invoice type to
  a setting on each template.
- New **Scheduler** for timed runs, and **Performance Settings** for readers,
  threads and memory.
- **Batches:**
  - Super Admin can delete batches (soft delete into a `DELETED` folder);
  - Unsupported, Pending in SF and Deleted files can be retried;
  - each template gets its own batches;
  - several users can run side by side.
- **Vendor Invoice No. patterns** are learned per vendor. The PO No. and the
  vendor code can be typed into the file name.
- **Folders:** the project was re-arranged by purpose (`backend/api`,
  `reading`, `db`, `services`).
- **Dashboard:** redesigned, with a Reason column and its own colour for every
  status.

### 2.3.1 vs 2.3

- **Faster runs:** several files are read in parallel, with one combined
  progress bar.
- **Who did what, and when** is stored for files, batches, headers, lines,
  users and configuration (not shown on screen).
- **New menus:** Invoice Search, Completed Invoices and Reports (Batch timing,
  Stage-wise SLA).
- **Templates** are Active or Inactive instead of deleted. A template that
  has batches cannot be renamed.
- **SERVICE lines:**
  - use the "Service" GST group;
  - the Purchase Line No. is a template field;
  - the vendor code is read from the file name.
- **Part Description Mapping:**
  - Recheck All;
  - a Data Mismatch invoice blocks its batch's download;
  - Data Mismatch can no longer be reprocessed by re-uploading.
- **Reading:**
  - E-way Bill pages are kept with their invoice;
  - fields on a multi-page invoice are agreed across its pages;
  - Invoice No. and names are read again zoomed in;
  - broken-font PDFs are detected.
- **Batches:** a batch with an Unsupported invoice no longer stays "In
  Progress".

### 2.3 vs 2.2.1

- **Sign-in is checked on the server:**
  - a signed token valid for 12 hours;
  - each screen's actions are checked against the user's access;
  - sign-in attempts are limited.
- The extraction sweep fixed reading across the sample set.
- Two new templates (formats 74 and 75), 75 formats in all.
- About 700 lines of unused reading code removed.

### 2.2.1 vs 2.2

- New read-only **Viewer** role.
- **Screen Access:** Super Admin chooses which menus each role sees.
- A batch's download is blocked while an invoice has no Buyer Order No.
- Template rename, and type-to-search in File Explorer's Template list.
- **Security fixes:** CORS, and server-side checks on the Training screen.
- `DisplayOrder` on `tbl_status`.

### 2.2 vs 2.1

- This changelog was started.
- New **MANUALLY UPDATED** status, with stale invoices expiring automatically.
- **Part Description Mapping** refined. Descriptions that already match are
  left out.
- **Scanned / photocopied PDF support** for PART and Service.
- Item-table detection and reading fixes. The fallback payment terms are 30
  days.

### 2.1

- First release: PDF reading and OCR, GST rules, the Service First check,
  Business Central Excel export, the Load / Post / Complete lifecycle, users
  and roles. See the 2.1 section.

---

## 2.5 — in progress (not yet released or live)

Commits `ffb4905` (2026-12-21 15:23) to `4b062b4` (2026-12-24 16:57). These are
on Development, `uat` and `stable`; `live` is not updated. The app still shows
2.4.

### Multi-invoice PDFs are split per invoice (2026-12-23 20:00, `05103fb`)

- A PDF holding several invoices is split into one PDF per invoice, named
  `<InvoiceNo><OriginalName>.pdf`.
- **Each invoice is checked on its own:** scan quality, unproven fields and
  the invoice No. pattern. One invoice can be READY TO LOAD while another
  goes to Unsupported.
- **Pages:** duplicate-copy pages and e-Way Bill pages go into their
  invoice's PDF. An invoice printed twice is kept once.
- **EXPENSES:** a single G/L code written anywhere in the PDF applies to every
  invoice in it that has no code of its own.
- **Files:** the original upload is kept in the new `ORIGINAL_UPLOADS` folder.
  Single-invoice PDFs follow the same path as before.
- The progress label shows the page being read, for example "file 780:
  page 2 of 22".

### GST Unregistered templates and freelancer bills (2026-12-24 14:50, `b7a770c`)

- **Template:** new "GST Unregistered vendor template" checkbox
  (`tbl_Template.GstUnregistered`).
  - These templates live under `<Entity>\<Type>\UnRegistered\<Name>`.
  - Registered template paths are unchanged.
- **Freelancer bills (no seller GSTIN):**
  - dates written as "Dt : 22.10.26" are read;
  - payee rows (Beneficiary, PAN, Aadhar, bank account, IFSC) are no longer
    read as item lines;
  - wrapped rows are joined to their billed row;
  - the letterhead name and address are taken from the lines above "To,";
  - CASE ID bills read Qty and Amount from their columns, only when
    Rate × Qty = Amount.
- **Other reading fixes:**
  - a "Pin Code" line is never read as a G/L code;
  - a logo word is dropped from the seller name and address;
  - a 99xxxx SAC left in a description becomes the HSN.
- Ameerpet (Telangana) and Kurnool (Andhra Pradesh) were added to the city
  list, as approved by the user.
- **Trained formats:** 6 new formats were trained (local `format_model.json`:
  118 → 124 formats). Copy the file by hand when publishing.

### RKS INFOTECH and reading fixes (2026-12-23 20:00, `05103fb`)

- A glued title ("BILLOF SUPPLY") is never read as the vendor name.
- The scan-quality check leaves out signature and logo marks. The 6% limit is
  unchanged.
- A seller PIN glued to the next word ("281121Uttar") is read.
- A unit word in the Quantity, Rate or Amount cell ("1 set") no longer leaks
  into the description.

### Batch downloads (2026-12-21 15:23 `ffb4905`, 2026-12-22 16:43 `1d45480`)

- Only one batch per Document No. format (the template's PO Number Format)
  can be Downloaded or In Progress at a time. Creation-order blocking applies
  only between batches with the same format, so the PART, SERVICE and
  EXPENSES teams can download side by side.
- The Document No. format comes from the invoice's own upload template (the
  tracker's `TemplateKey`), not from an upload-log row matched by file name.
- `docs/Publish_Live_Commands.txt` added.

### Screens

- **Performance Settings → SQL Server memory panel** (2026-12-23 20:00,
  `43581b4`), for Super Admin, read only. It shows:
  - server memory;
  - databases by RAM;
  - queries running now;
  - cached queries, with their memory grants;
  - a Copy button and an Excel download.
- "Network issue: could not connect to the PIIPS server" replaces the web
  server's "Bad Gateway" page (2026-12-23 20:26, `e8fc7ed`).
- Run progress colours go green to blue (2026-12-24 16:44, `9a92844`).
- **New logo** (2026-12-24 16:57, `4b062b4`): a document-shaped "P" with a
  green tick, on a teal-to-blue badge. The old logo is kept in
  `assets/logo/old_logo_2026-12-24/`. Replaced the same evening (see below).

### Precision Group logo and themes (2026-12-24 evening, not yet committed)

- **Logo:** the PIIPS logo is now the **Precision Group gem**.
  - It was taken from the company's header logo (without the text) and
    redrawn as sharp vector shapes.
  - The company file is kept in `assets/logo/precision/`.
- **The logo follows the theme.** Inside the app (sidebar, login, change
  password) the gem is silver, tinted by the selected theme:
  - Standard: silver-teal;
  - Light: graphite;
  - Dark: silver-cyan;
  - Ocean Blue: silver-blue.
- **Fixed icons:** the browser-tab, installed-app and phone icons can't change
  with the theme, so they show the silver gem on a navy badge. The offline
  cache name went to v4 so installed apps pick up the new icons.
- **Earlier logos are kept:**
  - the purple "P" in `assets/logo/old_logo_2026-12-24/`;
  - the blue "P" in `assets/logo/old_logo_2026-12-24_blue_P/`.
- **The login page follows the theme:**
  - its background uses the theme's colours;
  - the saved theme is applied before the page draws.
- **Login text boxes:**
  - Standard, Light and Dark use a soft slate or grey box, and Ocean Blue a
    pale ocean-blue box;
  - each has a thin border in the theme's colour;
  - the browser's own autofill colour is replaced by the theme's.
- **Focus glow:** the outline around the box being typed in uses each
  theme's own colour on every screen (it was fixed teal).
- **Light theme:** the "PIIPS" name in the sidebar was white text on a white
  sidebar, so it was invisible. It is now dark.
- "Invoice Processing Suite" is shown semi-bold under the name, both in the
  sidebar and on the login page.

### Freelancer bills: date, case IDs and rate (2026-12-24 evening, not yet committed)

Found on "707 fre _ SUNVEN045.pdf" and "708 _ SUNVEN045.pdf". Both went to
Unsupported as "Poor PDF - not clear: Invoice Date", although the scan was
clear.

- **Date:** a "DT" date with dots or spaces before the year
  ("DT: 15 Oct. .26", "DT: 26 Oct .26") is read. Before, the date came out
  blank.
- **Case IDs:** a "1" or "0" read for "I" or "O" at the start of a case ID
  ("1NS/2026/10/07-889249") is restored. This is done only when it then
  matches the prefix of the bill's other case IDs.
- **Rate:** a CASE ID bill's Rate is printed as "1/1000", "8/1000" or
  "2000/3". The side of the "/" that times the printed Qty gives the printed
  Amount is used as the rate, so the line reads 13 × 1000 rather than
  1 × 13000. If no side multiplies out, nothing is filled in.
- **Checked on all 61 freelancer and case-ID bills on the PC:** 53 are
  unchanged. 8 changed, and all are corrections:
  - 707 and 708: date, all case IDs, Qty × Rate;
  - Jagadish Chandra 421: 3 × 2000, where it was read as 1 × 6000.

## 2.4 — 2026-12-08 19:10 (live 2026-12-20)

Commits `a9b8d63` (2026-11-24 14:32) to `7392711` (2026-12-18 19:34). The
version was set to 2.4 in `a923258` on 2026-12-08 19:10. The work from
2026-11-24 to 2026-12-05 ran under the 2.3 number but was built for 2.4.
Published to live by hand at the 2026-12-20 go-live.

### New invoice type: EXPENSES (2026-11-30 16:52, `b3fec6d`)

- EXPENSES is split off from SERVICE. Like SERVICE, it has no Service First
  check and no Buyer's Order No.
- **G/L code:** each Purchase Line "No." is the hand-written G/L code.
  - One code applies to every item.
  - A code count equal to the item count applies line by line.
  - Any other count parks the invoice at the new **G/L CODE DOESN'T EXIST**
    status.
- Telecom and utility statements are read (2026-12-04, `0fbc73b`): only the
  real tax-invoice page drives the header, and GST is 0% on electricity
  bills.

### Scanned bills: summary

(2026-12-16 to 2026-12-18: `4987664`, `4bd9cdc`, `5171b2e`)

- The detailed rules are in the last three sections of 2.4.
- **Allow scanned PDFs** is now set on each template, by Super Admin
  (2026-12-08, `a923258`).
  - Defaults: off for PART and SERVICE, on for EXPENSES.
  - The Configuration switch now covers only untrained vendors.
- **Unclear scans** go to UNSUPPORTED with the reason shown
  (2026-12-16, `1e8f9cd`).
- **Missing vendor code:** a trained SERVICE or EXPENSES bill with no vendor
  code goes to Unsupported "Vendor code missing" (`b3a59fc`).

### Header field accuracy (2026-12-17 14:19, `4bd9cdc`; 2026-12-18 11:52, `91737ff`)

- **File names:** the PO No. can be typed into the file name
  (`_SPRPUR-YYYY-MM-DD-NNNNN`). Bills at BUYER ORDER NO DOESN'T EXIST can be
  re-uploaded and update the same record.
- **Vendor Invoice No.:**
  - patterns are learned per vendor at training;
  - an invoice No. off the pattern goes to Unsupported.
- **PIN code** is read as printed, with a warning when it is not 6 digits.
- **G/L Code** is digits only, 6–40 long.
- **Dates printed month first** ("December 8, 2026") are read.
- **GST No.:** a look-alike character is corrected only when the printed
  number is invalid and the corrected one passes the check digit.

### Service First (2026-12-16 12:57, `1e8f9cd`)

- No item number is copied on HSN and price alone.
- The billed quantity is checked against the received quantity.
- Exchanged part mappings go to DATA MISMATCH, with the exact reason.

### Reading fixes (2026-11-24 to 2026-12-11)

- **Garbled fields:**
  - pages where only the variable fields are garbled get a full-page OCR;
  - right-aligned letterheads are read (`a9b8d63`).
- **Item lines:**
  - an "Amount Payable" footer is no longer read as a second item
    (`d54cdfe`);
  - Warranty and Discount column text no longer bleeds into the description
    (`1dd050f`);
  - rental-invoice boilerplate, row index / pipe and Unit Rate column bleed
    are stripped (`e31fbdf`, `9abceef`).
- **Names and addresses:** Seller and Buyer name fixes (`0d4a637`,
  `e244f98`).
- **Amount in words and GST** gaps fixed (`e244f98`).

### Processing and statuses

- **Super Admin batch delete** (2026-12-08 19:23, `3db7e00`):
  - a soft delete: tracker `IsDeleted`, and the PDFs move to a `DELETED`
    folder;
  - kept off on the live site at first.
- **Retry:** File Explorer gets Unsupported, Pending in SF and Deleted tabs
  with Retry (2026-12-10, `5a9d966`).
- **Document No.** must come from the template's PO Number Format. Otherwise
  the download stops with an error (2026-12-09, `c119645`).
- **Templates** can set a fixed Purchase Line Description, and the real text
  goes to Narration (2026-12-09, `5d4fbd3`). A static Pay-to / Buy-from /
  Ship-to Address now takes effect.
- **SERVICE / EXPENSES** invoices with missing required fields go to NEW
  TEMPLATE (2026-12-11, `80ed421`).
- **Service First** data is fetched in parallel chunks, so large runs finish
  faster (`e244f98`).
- **Both batch Excel buttons** export READY TO LOAD only. Texts are kept
  within Navision's field lengths (`1e8f9cd`).
- **Per-template batches** and side-by-side runs by several users (`4bd9cdc`).

### Screens and menus

- **Scheduler** (2026-12-18, `5171b2e`, `bf95af5`): runs at set times of day
  or every N minutes.
  - Everyone sees it read only; Super Admin and Admin can change it.
  - A scheduled run fills the Scheduler button like a progress bar.
- **Performance Settings** (2026-12-18 19:08, `d987fea`): readers, OCR threads
  and a RAM budget, a speed test, and at most 5 readers × 5 threads.
- **Dashboard:**
  - redesigned, with a Reason column and a "why in Data Mismatch" box;
  - every status has its own colour;
  - run elapsed time, and percentages to 2 decimals;
  - shows which files another run already took.
- **"All templates"** is offered to Super Admin and Admin only. File Explorer
  follows the Dashboard choice (`080389e`).
- **Users:** optional Full Name, Edit User screen and Employee Name column.
- The Template list and the template picker are grouped by invoice type.

### Deployment and folders

- **Folders** re-arranged by purpose (2026-12-18 12:03, `64945b4`):
  `backend/api`, `backend/reading`, `backend/db`, `backend/services`, plus
  `sql/`, `docs/` and `assets/logo/`. The service command is unchanged
  (`uvicorn main:app`).
- `sql/PIIPS_Live_OneTime_Update.sql`: a one-time database update for live
  (`1e8f9cd`, `4987664`).

### Scanned bills: a value is used only when it is proven

- Every line of a scan is read twice. Where the two readings differ in a value
  the invoice needs, the file goes to Unsupported with the reason "Poor PDF -
  not clear: <fields>. Please upload a clearer PDF." and nothing is saved.
  A GSTIN is proven by its check digit, page totals by the printed total.
- A vendor's earlier invoices can only reject a value (a name or PIN that is
  nearly, but not exactly, the known one). No value is ever copied from them.
- Handwriting is ignored, except the G/L code and the NAV vendor code. Our own
  filing number ("PTEXPINV-2627-00733") is never used as an invoice number, and
  a handwritten purchase order number is not read.
- An unclear handwritten vendor code goes to Unsupported ("Poor PDF - not
  clear: Vendor Code") instead of New Template. The code in the file name is
  still used first.
- Look-alike characters settled by the printed shape or the word: "O" read as
  "0" in a code, "LAPT0P", "MALLIGA!", "Ij 706" -> "lj 706". Lost spaces are
  put back ("M200Printer" -> "M200 Printer"); an HSN printed against a table
  line ("|998713") is read.
- The next caption no longer sticks to the invoice number ("445 GR/RR No").

### Freight line Type on SERVICE and EXPENSES

- The freight/courier line takes its Type from the template ("G/L Account"),
  like every other line of these invoices. PART keeps "Charge (Item)".

### Scanned bills: letterhead, invoice number and city fixes

- Small letterhead print that a full-page scan skips (GSTIN, an address line,
  the city line) is read a second time, enlarged; only a clear reading is kept.
- An invoice number printed over two lines next to its date is joined
  (Zaco "ZCPLC2627JU-" + "L030" -> "ZCPLC2627JUL030").
- A capital "I" read as "1" inside a code is corrected from its printed shape.
- A PIN outside the seller's own GST state is read again.
- The City columns never carry a PIN code; it stays in the Post Code column.
- A trained format saved without a GSTIN still matches by vendor name.
- A trained SERVICE/EXPENSES bill with no vendor code goes to Unsupported with
  the reason "Vendor code missing".

## 2.3.1 — 2026-09-24 18:58 to 2026-11-16 17:35 (label given afterwards; the app showed 2.3)

Commits `fbe5aee` (2026-09-24 18:58) to `f47ed89` (2026-11-16 17:35), 66 commits.
Went live through the git `live` branch in four updates: 2026-09-26 16:02,
2026-10-06 11:16, 2026-10-31 17:20 and 2026-11-16 17:36.

The 2.3.1 number is given afterwards to group this work. During this period the
app still showed `2.3`. The items from 2026-10-02 onward were not written up at
the time. They are summarised first below, from the commit records; the
sections after them were written at the time.

### Reading fixes (2026-10-02 to 2026-11-16)

- **Multi-page invoices** (2026-10-02, `88c5043`):
  - item line numbers run in order across the whole invoice;
  - a page printing "ORIGINAL FOR RECIPIENT" is no longer skipped as a
    duplicate copy;
  - a tax-rate breakdown table is no longer read as item rows.
- **E-way Bill pages** are kept with the invoice before them instead of
  becoming a second, empty invoice (2026-10-05, `14ad080`).
- **Six item-line bugs** fixed (2026-10-09, `f7ff8bf`):
  - quantities and totals leaking into descriptions;
  - lines split in two by mistake;
  - blank dates from "3-0ct-26";
  - delivery charges typed as goods.
- **Invoice numbers** (2026-10-21, `015d39e`, `3761429`, `a2486fc`):
  - comparisons tolerate 8/B, 1/l, 2/Z and 6/G misreads;
  - unclear text boxes are read again closer up;
  - fields on a multi-page invoice are agreed across its pages;
  - single-page invoices re-read Invoice No. and names zoomed in.
- **Broken-font PDFs** (a text layer that decodes to gibberish) are detected
  and OCR'd. Training always registers or merges a format (2026-10-30,
  `3883401`).
- **Descriptions** keep "1 Years Warranty" and part numbers like
  "# 516810-002" (2026-10-30, `013e751`).
- **Dates and charges** (2026-10-31, `775f948`):
  - dates written with en or em dashes are read;
  - Round Off lines stay at 0% GST;
  - a logo word next to the company name no longer cuts the name short.
- **Buyer's Order No.** no longer takes digits from a date glued onto it
  (2026-11-03, `4ca35ce`).
- **Letterheads and names** (2026-11-16, `f47ed89`):
  - devotional phrases above a letterhead ("Jai Mata Di") are not taken as
    the company name;
  - a letterhead pasted in as a picture is OCR'd on its own.

### Processing and statuses (2026-10-03 to 2026-11-16)

- **SERVICE:** a missing NAV vendor code goes to DATA MISMATCH instead of its
  own status (2026-10-03, `3582c2e`).
- **Vendor Code** is required for every invoice type (2026-10-06, `cf8235f`).
- **Service First re-sync:** after a Buyer Order No. or a Part Description is
  updated, every field that comes from Service First or the template is
  synced again.
- **SERVICE vendor code from the file name:** it is read from the last
  `_segment` of the PDF's file name, then from the page if that is missing.
  SERVICE only (2026-10-30, `f583b58`, `013e751`).
- **Pending in SF** invoices are no longer reprocessed on re-upload; a
  re-upload becomes a new invoice. Include/Exclude added for them
  (2026-11-03, `fc2d1cc`).
- **Unsupported in a batch:** a batch with an Unsupported invoice settles at
  its real status instead of staying In Progress (2026-11-16, `f47ed89`).

### Screens and menus (2026-10-02 to 2026-10-31)

- **Dashboard** (2026-10-02, `323b260`, `10a7dd3`):
  - the last Document No. / Entry No. is filled in after a refresh;
  - Super Admin sees the batch download history.
- **Completed Invoices** count and list match the menu exactly. Archived files
  with no database row are shown only if they really reached COMPLETED
  (2026-10-03, `32d6caa`, `8ea72cf`).
- **New Reports menu:**
  - Batch Loaded/Posted Timing and Invoice Stage-wise SLA reports, with
    Excel and PDF export (2026-10-08, `43f7f20`);
  - Viewer can see Reports, Completed Invoices and Vendor Code Entry read
    only (`fc8951c`).
- **Mark as New Template / Revert** (Super Admin), for invoices stuck because
  of a bad layout (`43f7f20`).
- **Menu reorganisation:**
  - Access Control split out;
  - Mail Server Setting renamed to Mail Server Configuration.
- **Batches table:** rows-per-page selector (2026-10-30, `013e751`). The
  500-row limit on completed invoices was removed (2026-10-31, `96a576e`).

### Batch status: Rejected By Accounts no longer shows as a stuck "In Progress"

- A rejected invoice is folded into the Loaded tier for the Dashboard's
  batch-status label (it already passed through Loaded and needs the same
  next step - fix it, then Load/Post it again). 9 Posted + 1 Rejected now
  shows "Loaded" (the least-advanced tier reached) instead of the old
  generic "In Progress"; all-Rejected also shows "Loaded" for the same
  reason. The batch still stays locked (no Document No./Entry No.
  renumbering), but - unlike before - a rejection no longer blocks every
  OTHER batch's download; only genuine unstarted work (invoices still at
  Ready to Load) does that now.
- Load screen: Rejected rows always sort to the top, and are now listed
  even when their Document No. is blank (can happen after an Exclude/
  re-Include cycle) instead of silently disappearing.
- Dashboard Batches table: two new per-status count columns, "Rejected by
  Accounts" and "Manually Updated".

### Manually Updated auto-park window widened from 31 to 90 days

- A Data Mismatch/Excluded/New Template/Buyer Order/Vendor Code invoice
  (or an Unsupported file) left untouched now takes 90 days, not 31,
  before it auto-parks permanently as Manually Updated.

### Completed Invoices now surfaces archived files with no database row

- A file in ALL_INVOICES whose database row was deleted outright (e.g. its
  whole batch removed by a direct SQL delete, which only ever touches the
  database, never this folder) previously vanished from the app entirely
  despite still existing on disk. It now shows up as an "orphan" row
  (blank Invoice No./Vendor/Batch/Status, since that data is genuinely
  gone) - still viewable/downloadable from its only remaining copy, via a
  new ALL_INVOICES fallback in the file lookup used by View/Download.

### Dashboard: Super Admin read-only batch export

- A new download icon, first column in the Batches table, Super Admin
  only - exports a batch's data exactly as currently persisted (every
  header regardless of status, every Document No./Entry No. exactly as
  already stored), for comparing against a disputed Excel. Unlike the
  normal batch download, this never mints a number, locks anything, or
  marks the batch downloaded - a pure read, no write of any kind.

### Folder/API/Database Configuration: change tracking and History

- Saving any of the three now records who changed it, when, and the old
  value -> new value (the Database Configuration entry never logs the
  username/password, only server/database/auth type). A new History
  button on each of the three screens, Super Admin only, shows this
  timeline - same History pattern already used by Templates and Users.

### User Management: Change Password panel removed

- The "assign a new password for another user" panel is gone from User
  Management for every role. Per-row actions (Reset password to the
  username, Inactivate) are unchanged.

### SERVICE Purchase Line "No." is now a template field

- SERVICE never calls Service First, so unlike PART it had no way at all
  to resolve Purchase Line "No." (Nav Item No.) - it sat blank forever.
  It's now a template field (per template, like Location Code) - blank
  until configured, same "Template" source shown on the Template screen.
  PART's own "No." is completely unaffected: a regular PART line still
  resolves it via Service First, a freight/charge line still forces the
  fixed "FRIEGHT IN" - verified even with a stray template value present,
  to make sure PART never reads from it under any circumstance.

### SERVICE Purchase Lines now use "Service" GST Group Type/Code, not "Goods"

- Every Purchase Line on a SERVICE invoice showed GST Group Type "Goods"
  and GST Group Code "Goods NN%" - the same generic seed every PART line
  starts with, never corrected for SERVICE. A SERVICE invoice's lines are
  never goods, so they now use the exact same "Service ..." shape a PART
  freight/charge line already did: GST Group Type "Service", GST Group
  Code "Service NN%" (from that line's own tax rate). PART is unaffected -
  a normal PART goods line still shows "Goods"/"Goods NN%"; a PART
  freight line's own No./GST Group Type/Code are unchanged. Verified
  against a real SERVICE PDF and a real PART freight line.

### Invoice Search: click-to-view, a Details tab, and a few polish fixes

- File Name is now itself the View link (click it to open the shared PDF
  viewer, scoped to just that invoice's own pages) - the separate View/
  Download buttons were removed in favor of this single click.
- New "Details" button (PART invoices only) opens every configured
  Purchase Header/Line/Reservation Entry column and its current value,
  organized into tabs - mandatory and optional fields alike, nothing
  hidden for being blank. The Reservation tab is left out entirely when
  there are no reservation rows. No who/when here - that's what History
  is for.
- Typing in the search box now shows a live picklist of matching
  invoices (debounced) - picking one fills the box and runs the full
  search immediately; Enter/Search still work on their own regardless.
- Removed the results table's own separate "Search…" box - redundant
  with the page's own dedicated search above it.
- A timeline entry with a blank who/when/what field now shows "Unknown"
  there instead of a blank space.

### New menu: Completed Invoices

- Every invoice that has finished the full Load → Post → Complete
  lifecycle - exactly the ones archived into `ALL_INVOICES` along the
  way. The File Name column shows that archive copy's own name
  ("<Invoice No.>_<Vendor Name>.pdf") instead of the original upload
  name; View/Download still work off the original file underneath.
  Batch Status/File Status columns are left out here since every row is
  Completed by definition. Checkbox selection plus a "Download Selected"
  action downloads the chosen PDFs one after another.

### Templates: Active/Inactive replaces one-way Delete

- The Template list now shows a Status column (Active/Inactive) and an
  Activate/Deactivate toggle in place of the old permanent Delete -
  deactivating was already a soft-delete under the hood, this just makes
  it reversible from the screen too.
- Deactivating is blocked until every batch the template has ever
  produced - including a file merely uploaded but not yet run through
  Start - has actually reached Completed; the block lists exactly which
  ones are still outstanding.
- Renaming a template is blocked once it has any batch behind it at all -
  a rename leaves an already-processed invoice's saved data pointing at a
  folder name that no longer resolves, which can silently blank out
  static fields (e.g. Reservation Entry) the next time that invoice needs
  reprocessing (a Pending-in-SF resync, a Buyer's Order fix).
- Creating a template whose name collides with an existing one - active
  or inactive - is now blocked with a clear message, instead of silently
  overwriting it.
- A new "History" button shows exactly who activated/deactivated a
  template and when (only covers events from this point forward).
- An inactive template is never used for live processing, and no longer
  appears in the File Explorer's upload template picker.

### User Management: login history for Super Admin

- A new "History" button (Super Admin only, enforced server-side too)
  shows a user's full LOGIN/LOGOUT timeline.

### Dashboard: Duplicate column added to the Batches table

- The Batches table's per-status columns never included a Duplicate
  count even though Duplicate has always been a real, trackable status -
  it's now shown, positioned next to New Template right after Extracted.

### New menu: Invoice Search

- Look up an invoice by Invoice No. (or part of it) to see its file name,
  vendor, batch, that batch's own status, the invoice's own current
  status, and a full timeline of who did what and when (processing,
  Buyer Order Entry, Part Description Mapping updates, Load/Post/
  Complete, ...) - a read-only lookup, available to every role.
- Available immediately for existing deployments too, not just new ones -
  backfilled into every role's Screen Access on next startup, no manual
  Super Admin step needed.

### A 31-day-expired invoice's PDF could get stranded in its old folder

- Parking a stale invoice as Manually Updated updates its database status
  for every expired invoice in one commit, then moves each one's PDF into
  the Manually Updated folder in a plain loop with no per-file error
  handling - one file failing to move (locked/open, already moved by
  hand, a permission issue, ...) aborted the whole loop, leaving every
  file AFTER it stranded in its old folder even though its status already
  said Manually Updated. Fixed: one failure is now logged and skipped,
  never blocks the rest. Verified: a simulated failure on one of three
  files still correctly moves the other two.

### "Recheck All" / the Description migration also refreshes a stale Buyer's Order No.

- A misspelt PO ("SPRUR/..." instead of "SPRPUR/...") read as confident
  instead of doubtful by an older extraction sent the invoice to PENDING
  IN SF instead of BUYER ORDER NO DOESN'T EXIST (seen on Avantik -
  254.pdf) - and, since only Descriptions were ever refreshed, nothing
  ever re-checked or corrected it afterward either.
- reextract_and_fix_description (shared by the one-time migration and
  "Recheck All") now also refreshes the Buyer's Order No./doubtful flag
  from a fresh re-OCR when it differs from what's stored, moving the
  invoice to whatever status is now correct - UNLESS a human has since
  keyed in a correction on Buyer Order Entry (BuyerOrderSource =
  'MANUAL'), which is never touched or reverted. Verified both paths:
  a stale doubtful flag gets corrected and the invoice moves to BUYER
  ORDER NO DOESN'T EXIST; a manually-corrected PO is left untouched.
- Also fixed: a PO-only correction (no Description change) used to be
  silently dropped - the function bailed out before ever saving the
  corrected value or re-validating, whenever fix_purchase_line_
  descriptions found 0 lines actually needing a Description update.

### A partially-Loaded batch can be downloaded again for its remaining invoices

- Previously, the moment ANY invoice in a batch reached Loaded (or Posted/
  Completed/Rejected), the whole batch could never be downloaded again -
  even invoices still sitting at Ready to Load (a partial Load: only some
  of the batch was taken on to NAV so far). Those invoices had no way
  back into an active batch short of excluding and re-uploading them.
- Now, a locked batch can still be downloaded as long as it has invoices
  left at Ready to Load - the export (and any custom Document No./Entry
  No.) only ever touches those still-pending invoices; one already past
  Ready to Load is never re-fetched, re-exported, or renumbered (verified:
  a mixed Ready to Load + Loaded batch now downloads, and only the
  Ready to Load invoice is ever included). A batch only refuses download
  outright once there's genuinely nothing left to download.

### Data Mismatch is no longer reprocessable by re-upload

- Re-uploading a DATA MISMATCH invoice used to merge fresh extraction back
  onto the same invoice (like Excluded/Pending In SF/New Template/
  Unsupported still do) - but its intended fix path is now the Part
  Description Mapping menu (correct the description/part on Service
  First's own side, then Update or Recheck All re-validates it in place),
  not a re-upload, which would just re-run the same extraction against the
  same still-wrong Service First data and land right back at DATA
  MISMATCH. A re-upload of one now falls through to DUPLICATE instead,
  same as any other already-processed invoice. Verified: reprocessing and
  the duplicate-detection procedure both now correctly refuse a DATA
  MISMATCH header.

### "Recheck All" now also re-OCRs, not just re-checks Service First

- The one-time startup migration only ever examines each invoice ONCE - an
  invoice processed by a stale, not-yet-restarted worker right after that
  flag was already set (or before some later extraction fix existed) never
  gets a second look from it, and keeps a wrong Description forever (seen
  on Spares Bazar - 148.pdf / SPRPUR/2026/09/10-86617: the description's
  own continuation line - "3520 Palmrest with Kbd" - never made it into
  what was saved).
- "Recheck All" now does the SAME re-extraction the one-time migration
  does, for every current DATA MISMATCH/PENDING IN SF invoice, before
  falling back to a plain Service First re-check when nothing needed
  re-extracting - so it's no longer dependent on a one-shot flag's exact
  timing to catch this case; it can be run again any time.

### Part Description Mapping: the suggestion dropdown was missing options

- A PO's suggestion dropdown was trimmed to hide any of the invoice's own
  descriptions already claimed by a DIFFERENT, already-resolved part on
  that PO - meant to stop picking an already-used description, but it
  applied to every row on the PO (resolved or still pending), so a PO with
  most of its parts already resolved could leave only one, or zero, options
  visible anywhere. That guard was always redundant: picking an
  already-claimed description is - and always was - blocked separately,
  client-side (descriptionUsedElsewhereInPo, grayed out in the dropdown,
  re-checked server-side before ever saving). Removed the trim: every row
  now shows every one of its invoice's descriptions.
- A second, separate cause of the same symptom: the dropdown was also
  filtered, client-side, by the field's OWN pre-filled value - a Resolved
  row's textarea starts full of its confirmed Service First description,
  so the instant it was focused (before typing anything) every OTHER
  suggestion that didn't happen to contain that exact text was hidden.
  Now filtered only by what's actually been typed this session - focusing
  an untouched field shows every suggestion, narrowing down only as the
  user types something new.

### Part Description Mapping: "Recheck All" button for the pre-fix backlog

- A description confirmed directly on Service First's own side (rather than
  through this screen's Update button, which now auto-rechecks its own
  invoice right away) left that invoice sitting at DATA MISMATCH forever,
  with nothing to ever notice and re-check it - real backlog seen right
  after publishing today's auto-recheck fix, since it only covers a FUTURE
  Update click, not every already-confirmed one sitting there from before.
- New "Recheck All" button re-checks every current DATA MISMATCH/PENDING IN
  SF invoice against Service First right now, on demand - safe to run any
  time, reports how many it checked and which ones actually moved forward.

### Stale unresolved invoices now get 31 days before auto-parking, not 10

- `STALE_STATUS_EXPIRY_DAYS` (database.py) is now 31, not 10. A Data
  Mismatch/Excluded/New Template/Buyer Order No Doesn't Exist/NAV Vendor
  Code Doesn't Exist invoice now has a full month to get resolved before
  it's permanently parked as Manually Updated.

### A same-part, multi-serial line never resolved even after the description was confirmed

- A vendor can print the SAME physical part twice on one PO as separate
  serialized units (e.g. two individual monitors, "...RAA06UW05165" /
  "...RAA06UW05168"). Service First tracks purchasing demand by PART, not
  serial, so it only ever has ONE record - and one confirmed description -
  covering both. Whichever unit's own PDF text didn't happen to equal that
  one confirmed string could never get its own match, no matter how many
  times a description got "confirmed" - it stayed DATA MISMATCH forever
  (seen on Computer Point - 1233.pdf / SPRPUR/2026/09/07-86531).
- Fixed: a line sharing the same HSN/SAC code and Rate as an already-
  resolved sibling on the same PO now inherits its resolved Nav Item No/HSN
  data too, instead of staying permanently unmatched.
- Fixed alongside it: when two lines DO share one Nav Item No, every
  matching Service First reservation unit was being attributed to only the
  LAST such line (a plain dict collapsing the duplicate key) - the other
  line kept zero reservations even though it was just as genuinely
  received. Reservation units now correctly split one-per-line.
- Purchase Line's own Service-First-sourced columns (No., HSN/SAC Code, GST
  Group Code/Type, GST %) are now re-synced when an invoice is re-validated
  after a description fix - previously only the invoice's status/Reservation
  Entry rows were, leaving a resolved line's own [No.] column stuck blank
  even though the invoice had already moved to READY TO LOAD.
- Checked against the two lines this exact PO already has (correctly
  merged) and a different invoice's two same-HSN, different-Rate lines
  (correctly left alone, as genuinely different parts) - no regression on
  the other DATA MISMATCH/PENDING IN SF invoices re-checked alongside it.

### Part Description Mapping: irregular whitespace could push a description that never actually matches

- Only `.strip()` was applied before pushing a description to Service First -
  an embedded newline or double space (e.g. from a PdfDescriptions
  suggestion whose own OCR text still had one) survived into what got saved
  to Service First. PIIPS's own "already resolved" check collapses
  whitespace, so the row looked "✓ Updated" here, but Service First's own
  item-catalog match against the PDF's real, single-spaced text kept
  failing forever after - the invoice silently never left DATA MISMATCH
  (seen on ATH Printer - 2117.pdf). Fixed: the description is now collapsed
  to single spaces before both the duplicate-description check and the
  actual push to Service First.

### The Description continuation-line migration now also covers Pending in SF

- The one-time startup migration that re-checks a DATA MISMATCH invoice's
  Description for the continuation-line bug now also examines PENDING IN SF
  invoices - one parked there for an unrelated reason (Service First just
  hasn't received the part yet) can still be carrying the same bad
  Description from before the fix existed. Same scope as before: only
  Description (PDF-sourced) and Reservation Entry/status (Service First-
  sourced) are ever touched; BatchName, [No.], and [Entry No.] are never
  part of what it writes.

### Part Description Mapping: real invoice grouping, and the row now refreshes after Update

- Rows for the same invoice now show under one banner ("Invoice: ... · PO:
  ... · N of M description(s) updated"), sorted so an invoice's parts are
  always adjacent - not just a same-order sort with no visible grouping.
- Clicking Update previously left the row's Status/color stuck on "Pending"
  until a manual Refresh, even though the save had actually gone through
  (and, per the entry above, may have already moved the invoice off DATA
  MISMATCH entirely). It now re-fetches right after a successful save, so
  the row flips to "✓ Updated" (or drops off the list, if its invoice
  fully cleared) immediately.
- `DataTable` (the shared table component) gained two small opt-in props
  behind this - `rowStyle` (per-row background) and `groupBy` /
  `renderGroupHeader` (a banner row wherever the group key changes) - every
  other screen using it is unaffected, since neither is passed there.

### Part Description Mapping: updating a description now re-checks the invoice

- Previously, correcting a part's description on this screen only pushed the
  fix to Service First - the invoice stayed at DATA MISMATCH until some
  later, unrelated run happened to re-check it. It now re-validates the
  invoice against Service First right away and moves it to whatever status
  is now correct.
- The screen now shows an invoice's parts TOGETHER, including ones already
  resolved (previously dropped from view entirely) - a green "✓ Updated" row
  for a part that already matches the invoice, amber "⏳ Pending" for one
  that still needs a description fix - and sorts rows so the same invoice's
  parts land next to each other by default.

### A Data Mismatch invoice now blocks its whole batch's download

- Previously, downloading a batch simply skipped any Data Mismatch invoice
  (it's inactive, so it was never included in the Excel) and exported
  whatever was Ready to Load around it. Now, same as a missing Buyer Order
  No, a Data Mismatch invoice blocks the ENTIRE batch's download until it's
  resolved - the batch stays CREATED, Download is disabled on the
  Dashboard, and the server refuses the download too if it's called
  directly.

### One-time migration: re-check DATA MISMATCH invoices for the Description fix

- On first start after this update, every invoice currently at DATA MISMATCH
  is re-OCR'd with the fixed extraction (previous entry below). Only an
  invoice whose Description(s) actually changed - and whose item count
  didn't (a different count means the fix changed which rows exist, not
  just their text, so it's skipped rather than guessed at) - has its
  `tbl_Purchase_Line.[Description]` corrected and its status re-validated
  (Service First for PART, the same field gate a NAV vendor code correction
  uses for SERVICE). It may still end up DATA MISMATCH, just for a
  different, genuine reason unrelated to extraction. Runs once (config.json's
  `line_description_continuation_fix_done`), logged per invoice, never
  blocks startup.

### Purchase Line Description: a trailing spec line got shifted to the next item

- When a vendor prints each item's own serial + values on one row and a
  second, plain spec line right below it (e.g. AVS/26-27/00668: "1
  MOTHERBOARD ... 9,800.00" / "HP 280 PRO G6 MICROTOWER PC RCTO"), that spec
  line was being reassigned to the FOLLOWING item's Description instead of
  staying on the item it's actually printed under - losing it from item 1
  and gluing it onto item 2's, ahead of item 2's own name. Fixed: that
  reassignment now only happens for the layout it was actually built for (a
  vendor whose values sit in the middle of a wrapped multi-line cell, so the
  item's Amount is still unknown at that point) - a spec line under an item
  that already has its Amount stays with that item.
- Checked against a 40-file random sample - item counts unchanged everywhere.

### Buyer/Ship-to Name and State: a generic section heading was mistaken for data

- A party block captioned "Buyer Information:"/"Consignee Information:" (no
  real name text on that same line, e.g. Hewlett Packard.pdf) was reading the
  caption's own trailing word - "Information" - as the party's Name. Fixed:
  that caption filler is recognized and skipped, so the actual name (on the
  next line) is picked up instead.
- A layout that prints the label and the state code on one line with no
  spelled-out name of its own (e.g. "STATE CODE 33", the real name "TAMIL
  NADU" on the line above) was left with the bare word "State" as the State
  Name, which then blocked the usual GSTIN/state-code fallback from filling
  in the real name. Fixed: that bare label is now treated as unstated, so the
  correct name ("Tamil Nadu") is filled in from the code as normal.
- Checked against a 35-file random sample plus the SHWETMANI ENTERPRISES
  case this logic already had a regression test for in its own comments - no
  other invoice's Buyer/Seller/Consignee Name or State changed.

### Batch status when invoices are at different stages

- Once every counted invoice has reached at least Loaded, the batch shows the
  **least advanced** stage: 3 Loaded + 2 Posted is "Loaded", 3 Posted + 2
  Completed is "Posted". "In Progress" now only means some invoices have not
  reached Loaded yet.

### Purchase Line "Type" is now a template field

- The line `Type` (previously always the fixed "Item") is set on the **Template**
  screen, per template, like Location Code. Freight/courier charge lines stay
  "Charge (Item)".
- On first start the app unmaps the old `Type` mapping and gives every existing
  template `Type = Item`, so nothing changes until a template is edited. A new
  template must fill in `Type`; left blank the lines show it as missing.

### Who did what, and when - stored, not shown

Nothing is displayed for this yet; it is recorded in the database for reporting.
Every tracked value keeps just the user **ID** and the **datetime** (the name is one
join to `tbl_User`).

- **Tracker (`tbl_Purchase_Tracker`), one row per file:** who / when / source for
  the Buyer Order No (`PDF` read automatically, or `MANUAL` keyed in on Buyer
  Order Entry), who / when / source for the NAV Vendor Code (`PDF`,
  `Service First` or `MANUAL`), who / when for Loaded, Posted and Completed, who /
  when for the last status change, and who / when the batch was last downloaded.
  A value that arrived automatically is recorded against the person who
  STARTED the process, at the process time.
- **Header (`tbl_Purchase_Header`):** who / when the Buyer Order No was last set
  or changed, and who / when the NAV Vendor Code was (`BuyerOrderNoUpdatedByID` +
  `BuyerOrderNoUpdatedDatetime`, `NavVendorCodeUpdatedByID` +
  `NavVendorCodeUpdatedDatetime`; the person who started the process for
  values read automatically).
- **Lines (`tbl_Purchase_Line`):** who / when a part description was updated on
  Part Description Mapping (`PartDescriptionUpdatedByID` +
  `PartDescriptionUpdatedDatetime`) on the invoice lines that carry that
  description for the PO. None of these columns appear in the Excel export.
- **Batches (`tbl_BatchDownload`):** who last downloaded the batch (with the
  existing date and count).
- **History (`tbl_Audit_Event`):** every action as its own row - upload, process,
  Buyer Order No / NAV Vendor Code set, every status change (Load, Post,
  Complete, Reject, Exclude, automatic re-checks and expiry), batch downloads,
  sign-in and sign-out - so the full trail of any file or batch can be queried.
- **Users (`tbl_User`):** last login, last logout, and a logged-in flag. Signing
  out now cancels the session on the server; a session with no activity for 30
  minutes is closed with its last-seen time as the logout time.

## 2.3 — 2026-09-24 18:26

### Security hardening for production

- **Server-side authentication.** `/api/login` now returns a signed,
  12-hour bearer token (secret auto-generated into `config.json` as
  `auth_secret` on first start - one per environment, never deployed). Every
  `/api/*` route except health/version/login/forgot-password and the
  pre-login config/role-menu reads requires it; PDF/download links carry it
  as `?access_token=`. An expired or missing session sends the user back to
  the sign-in screen.
- **Server-side authorisation** (`security.py`): Viewer is read-only for
  every write; the Users, Configuration, API Configuration, Training,
  Mapping, Create Field and Template routes require the matching menu in the
  caller's Screen Access mapping (Super Admin always passes); and a request
  naming a different acting user than the token's owner is rejected - which
  makes every existing per-endpoint role check trustworthy. Previously all
  of this was enforced only by hiding menus in the browser.
- Sign-in is limited to 10 attempts / 15 min per client+user;
  forgot-password to 5 / hour per client and 3 / hour per account.
- `/api/config` no longer returns the signing secret; interactive API docs
  and the OpenAPI schema are disabled.
- Removed ~700 lines of unreachable extraction code from `ocr_engine.py`.

### Processing run

- **Parallel extraction.** Start now extracts several files at the same time
  in a pool of worker processes (`extract_worker.py`; each keeps its own
  OCR engine loaded and the pool is warmed at service start). Results are
  still consumed in file order, so duplicate detection and batching behave
  exactly as before - a 123-file check returned identical output either way.
  Default is one worker per CPU core (max 8); set `parallel_workers` in
  `config.json` to change it (`1` = old one-at-a-time behaviour). Runs of
  a single file stay in-process. After a service restart the workers need
  about a minute to finish loading; a run started in that window is just slower. If a worker dies the rest are extracted
  in-process instead of failing the run.
- **Step-based progress.** A run of N files has N+2 pieces on the bar: a
  leading "Preparing" piece (scanning the Input folder, sorting files,
  loading already-processed invoices and trained templates, starting the
  workers - the bar and what it is doing show the instant Start is clicked),
  one piece per file, and a final Service First sync / save piece. Every
  piece is a small 0-100% bar of its own and all look the same. File pieces
  are ordered original PDFs first, then scanned, then photographed ones and,
  inside each group, smallest file first (hover a piece for its name-less
  position and kind). Files being extracted in parallel fill side by side
  (stage by stage, with a smooth creep during a scanned page's OCR), and the
  last piece fills as the sync / save progresses. The run reads 100% and
  "completed" only after the last piece is full.
- **Faster start.** PaddleOCR is now loaded lazily (a born-digital PDF never
  needs it) and preloaded in the background by each worker, so workers are
  ready in about a second instead of ~30 s and born-digital files no longer
  wait on the OCR engine.
- **Shared visibility.** Only one process run can exist at a time (a second
  Start gets a clear "already running - started by <user>" message). Every
  signed-in user now sees the live bar: a strip at the top of every screen,
  and the Dashboard card with Start disabled, without reloading. Progress
  polling uses a brief payload (no per-file result list).

### Extraction

- Full 540-invoice sweep (520 PART + 20 SERVICE): line Quantity/Rate/Amount
  reconciliation against the GST rate, serial numbers ("S/N", "Serial
  Number:") stripped from item descriptions, wrapped description lines no
  longer attached to the wrong item, marketplace item rows (Amazon-style,
  tax type on the item row) recognised, amounts printed above a skewed
  scan's first item recovered, unreadable invoice dates left blank instead
  of invented.
- Addresses: labels no longer cut words mid-way ("Corporate" -> "Corpo"),
  table-column captions and CIN lines no longer leak into address blocks,
  missing seller/buyer PIN codes recovered from the letterhead text, the
  50-character Address / Address 2 limit still enforced.
- Buyer's Order No.: a misspelt "SPRPUR/" prefix (or wrong separator)
  around an otherwise valid date/serial is flagged doubtful and listed in
  Buyer Order Entry for correction.
- SERVICE NAV Vendor Code: handwritten "^" read as "I" (Sureworks).
- Fields popup: Purchase Header / Purchase Line / Reservation Entry tabs
  (Reservation hidden for SERVICE); Address 2 shown as optional.

## 2.2.1 — 2026-09-03 19:25 (version set; this section written up 2026-09-05)

### Read-only Viewer role

- A new "Viewer" user type sees Dashboard, File Explorer, Buyer Order
  Entry, Part Description Mapping, Load, Post, and Complete with every
  mutating action blocked server-side; no Manual or Setup/Mapping/Admin
  screen. Created directly by a Super Admin with a chosen
  username/password (no email, no forced first-login change). A PBV0030
  Viewer account is seeded on every startup, same as the built-in Sadmin
  account.
- A mandatory field sourced from the PDF itself (Quantity, Direct Unit
  Cost, Line Amount, …) being missing now routes the invoice to NEW
  TEMPLATE and copies it to `New_Format` for retraining, instead of the
  less actionable DATA MISMATCH; a gap in Service First's own data still
  correctly stays DATA MISMATCH.
- Outbound emails now show which environment sent them (Local/UAT/Live).

### Manually Updated status with stale-invoice auto-expiry; item-table fixes

- A Data Mismatch/Excluded/New Template invoice left unresolved for 10+
  days now auto-parks at a new MANUALLY UPDATED status (never
  reprocessed again, ignored for batch status); Unsupported invoices
  (no DB row at all) are swept by filesystem age the same way.
- `find_table` now detects an item-table header wrapped across two
  stacked lines (previously invisible end to end on some invoices); a
  scanned invoice whose format is trained but whose Vendor Invoice No.
  can't be read now routes to UNSUPPORTED instead of the misleading NEW
  TEMPLATE; Buyer state falls back to Tamil Nadu when a vendor prints no
  Buyer GSTIN/state at all.

### HSN/SAC, Buyer Order No., payment terms, and UI polish

- HSN/SAC Code is required for an Item line only when the PDF's own raw
  reading actually had one — flags "Service First failed to confirm an
  HSN the PDF had", not "neither side ever had one". The Fields popup
  applies the same rule and now also shows Buyer Order No.
- Default payment-terms fallback lowered from 45 to 30 days (used only
  when neither Service First nor the PDF states a usable value).
- The UI now shows the running app version (`GET /api/version`) and a
  copyright footer instead of hardcoding a separate copy of either.

### Screen Access — Super Admin-configurable per-role menu visibility

- Which screens Admin/User/Accounts/Viewer can see is now stored in a
  `tbl_RoleMenu` table instead of hardcoded in `App.jsx`, editable from
  a new "Screen Access" menu (Super Admin/Developer only — they always
  see every screen, unconfigurable by design). Self-seeds from the
  previous hardcoded defaults, so no deployment's menu visibility
  changes until a Super Admin actually edits and saves something.

### Template rename

- The Template Edit screen's "Template name" field is editable for an
  existing template, not just at creation. Saving a changed name
  renames the row in place (its saved static values carry over) and
  moves its Input folder to match; renaming to a name already in use is
  blocked with a clear error.

### File Explorer's Template dropdown gains type-and-search

- Replaces the plain `<select>` with a searchable, filter-as-you-type
  dropdown (arrow-key/Enter navigation) — a native `<select>` got
  tedious to scan as the template list grew.

### Purchase Invoice Mapping — built, then reverted before release

- A "Purchase Invoice Pending" step between Load and Loaded (requiring
  the vendor's real Purchase Invoice No. before an invoice reached
  LOADED), plus its own "Purchase Invoice Mapping" menu, was built,
  tested, and then fully removed within this same release cycle at the
  user's request — it never shipped. The lifecycle is unchanged from
  2.2: Load leads directly to LOADED. The original design (schema,
  endpoints, role visibility) is archived for a possible future
  re-implementation.

### Extraction accuracy fixes

Nine `anchor_extract.py` bugs found and fixed this cycle, each verified
against the full trained-format PDF corpus (209-211 files) with zero
unintended regressions:

- A GST e-Invoice IRN hash wrapped across two OCR words on the same row
  slipped past hash-fragment detection and got picked up as the Seller
  Name.
- A serial/description split meant only for item-table rows also ran on
  header metadata shaped like "1424 Dated:", corrupting row
  classification and losing the seller name on that invoice.
- A "GSTIN"/"UIN" label found anywhere in a row, even wrapped onto the
  next row's value, dropped the whole row and silently lost real
  address/city text that preceded the label on the same line.
- "ORIGINAL FOR RECIPIENT" and "COMMERCIAL INVOICE" title banners were
  no longer being recognized as non-name text and were picked up as the
  Seller Name on some invoices.
- A seller's own name sharing a row with an unrelated "e-Invoice" badge
  no longer gets discarded as a false title banner; the 3-column
  Bill-To/Ship-To header path now applies the same left/right divider
  slice and claimed-row exclusion every other row already gets.
- A vendor's own name is no longer wrongly duplicated as the first line
  of its own address when two separate extraction passes processed the
  same row.
- Non-standard "SELLER DETAILS"/"BUYER DETAILS" section captions are
  now recognized, including when the marker shares a row with unrelated
  left-side content (e.g. the seller's own GSTIN).
- A stray punctuation-only first line (e.g. a lone ".") no longer wins
  the Seller Name outright.
- Amazon-style marketplace invoices captioning the seller block
  "Sold By :" (instead of a name/address label) are now recognized, so
  that phrase isn't mistaken for the Seller Name itself.

### Block a batch's download while it has a missing Buyer Order No.

- `GET /api/batches/download` now refuses to export a batch that has any
  invoice still parked at BUYER ORDER NO DOESN'T EXIST - there's nothing
  usable for Navision on that invoice yet, and minting it a Document No.
  now would just need redoing once the PO is filled in. Returns a clear
  400 telling the user how many invoices are missing a PO and to fill it
  in first. `Dashboard.jsx`'s `canDownload`/Download-button tooltip gets
  the same check client-side, for a proactive disabled state instead of
  only failing after the click - matches the existing pattern already
  used for locked/blocked_by batches.
  Verified live: a batch with 2 Ready To Load invoices + 1 Buyer Order
  No Doesn't Exist invoice is correctly refused (400, exact invoice
  count in the message); fixing that one invoice's PO immediately
  unblocks the download, which then succeeds and produces a real .xlsx.

### Allow excluding a not-yet-advanced invoice from an In Progress batch

- `set_excluded` previously gated BOTH exclude and re-include purely on
  the batch's own status (Created/Downloaded only) - meaning once any
  ONE invoice in a batch reached Loaded/Purchase Invoice Pending/etc.,
  every OTHER invoice in that same batch got permanently stuck if it
  itself never advanced (e.g. was parked at Buyer Order No Doesn't
  Exist when the batch was downloaded, then only became Ready To Load
  afterward - too late for that download's Document No. minting, and
  its batch was already locked by the time it was fixed). That invoice
  could never get a Document No., never appear on the Load screen, and
  - since a batch only "clears" once every non-ignored invoice reaches
  the same terminal stage - permanently blocked every later batch from
  ever being downloaded too.
  Excluding now has one extra allowance: permitted while the batch is
  In Progress, as long as THIS invoice's own current status hasn't
  itself advanced past Ready To Load (checked against
  `_BATCH_LOCK_STATUSES`) - the batch-level lock exists because some
  OTHER invoice may already be committed downstream, which says nothing
  about whether pulling this still-unadvanced one out is safe.
  Re-including is deliberately NOT relaxed - it stays Created/Downloaded
  only, unchanged.
  Verified live with an isolated 20-invoice batch (19 at Purchase
  Invoice Pending, 1 stuck at Ready To Load): excluding the stuck one
  now succeeds; excluding one of the 19 already-advanced invoices still
  correctly fails with the (updated) error message; re-including the
  freshly-excluded invoice while the batch is still In Progress still
  correctly fails, unchanged.

### Security fix — CORS allowed any origin with credentials

- `allow_origins=["*"]` combined with `allow_credentials=True` (app.py)
  is a spec-disallowed combination - Starlette reflects the Origin
  header back, letting credentialed cross-site requests reach the whole
  API. Checked how the frontend actually uses this before fixing it:
  production is same-origin already (`api.js`'s own comment - the React
  build is served behind the same IIS site that reverse-proxies to this
  backend, `API_BASE` defaults to `""`), and no `fetch()` call anywhere
  in `api.js` ever sets `credentials: "include"` (auth here is a
  `user_id` in the request body/query, not a cookie/session) - so
  `allow_credentials=True` was protecting nothing. Now `allow_origins`
  is an explicit list - the two local Vite dev ports (5173, 3000), live
  (`https://piips.precisionit.co.in:8010`), and uat
  (`http://10.0.1.210:8080`) - and `allow_credentials` is `False`,
  matching actual usage instead of a wildcard that served no real
  purpose. Verified live: a preflight from each of the four real origins
  gets a proper `Access-Control-Allow-Origin` back; one from an
  arbitrary origin gets rejected outright (400, no CORS headers at all);
  the `Access-Control-Allow-Credentials` header is confirmed absent from
  every response.

### Security fix — Training screen actions had no server-side authorization

- `DELETE /api/formats` (wipes every trained vendor format), `POST
  /api/train`, and `POST /api/backups/restore` (silently discards
  everything learned since the chosen backup) had no authorization check
  at all - reachable by anyone who could hit the API directly, even
  though the Training screen these three actions live on is already
  Super Admin/Developer-only in the frontend's `ROLE_MENUS`. Found during
  a full-project review; the three unmatched endpoints were the only gap
  left in an otherwise-covered set (every other privileged endpoint
  already calls `_require_not_viewer` or stricter).
  Now all three call `_require_developer` (Super Admin only - the same
  guard `GET /api/db-config` already uses), matching what the UI already
  implied rather than adding a new access tier. `RestoreModel` gained a
  `user_id` field; `train_start`/`clear_formats` take it as a query
  param, same pattern as `get_db_config`. Frontend: `Training.jsx` didn't
  even accept the `user` prop App.jsx already passes to every page - now
  threads `user?.user_id` through Train/Restore; `clearFormats()` has no
  UI call site today (unused button), so only the backend guard applies
  there for now.
  Verified live: all three reject with 403 for an unauthenticated caller
  and for a Viewer; a Super Admin caller passes the check (confirmed via
  a safe not-found case on restore, without triggering the real
  destructive operations against the live model).

### New `DisplayOrder` column on `tbl_status` - decouples display order from StatusId

- The Dashboard's "Status breakdown" bar chart (and `usp_StatusCounts`
  generally) ordered by raw `StatusId`, an IDENTITY permanently frozen at
  whenever a status was first seeded on a given database - a status added
  later could never sort where it logically belongs no matter where it
  sits in `STATUS_VALUES`. Added a `DisplayOrder INT` column, re-synced
  from `STATUS_VALUES`' own list order on every startup (both the live
  `ensure_menu_schema` DDL path and the CLI-only `init_status_table`), so
  reordering that Python list is now always enough - no StatusId
  renumbering, ever. `usp_StatusCounts` orders by
  `ISNULL(DisplayOrder, StatusId)`. `/api/stats/status-counts` (the
  Dashboard's data source) had its own bug in the same family: it
  force-pinned INITIATED/UNSUPPORTED (synthetic, folder-based counts -
  they have no real tracker rows) to the very front of the list
  regardless of DisplayOrder; now re-inserted at the position they
  already held in the DisplayOrder-sorted list instead. Verified via
  `/api/stats/status-counts` after several live reorders (New Template,
  Duplicate and Unsupported each repositioned ahead of Initiated) - each
  one landed exactly where `STATUS_VALUES` placed it, including the
  previously-pinned Initiated/Unsupported.

## 2.2 — 2026-08-30 10:22

### New "MANUALLY UPDATED" status — stale-invoice auto-expiry

- A Data Mismatch, Excluded, or New Template invoice nobody resolves
  (re-uploads/fixes, re-includes, retrains) within 10 days
  (`database.STALE_STATUS_EXPIRY_DAYS`) now auto-parks as a new
  **MANUALLY UPDATED** status - permanently: it's deliberately never added
  to `_REPROCESSABLE_STATUSES`, so a later re-upload of that same invoice
  falls through to DUPLICATE instead of merging back in place, and it's
  added to `_BATCH_IGNORED_STATUSES` so it never holds up its batch's
  status label (same treatment Data Mismatch/New Template/Pending In SF
  already got). An Excluded invoice keeps its IsExcluded/PriorStatusID
  columns as-is when this fires - the frontend only offers Include/
  re-inclusion while the tracker's CURRENT status is literally "EXCLUDED",
  so once StatusID moves off of it that option is already gone. Runs
  automatically at the end of every Process/Start job
  (`processor.py`'s `_expire_stale_unresolved`, alongside the existing
  Pending In SF resync) via a new stored procedure,
  `usp_ExpireStaleUnresolved` - like the Pending In SF resync, this only
  ever fires as a side effect of someone clicking Start; there's no
  background scheduler in this codebase, so a batch nobody revisits
  won't auto-expire on its own.
  - Age is measured off `LastModifiedDatetime`, COALESCEd onto
    `CreatedDatetime` as a safety net for older rows. This surfaced a
    real pre-existing gap: `usp_SaveInvoiceBatch`'s tracker INSERT never
    stamped `LastModifiedDatetime` at all (only `CreatedDatetime`), so
    it sat NULL forever for any row nobody manually touched afterward -
    silently defeating any age check keyed off it. Now stamped at
    insert, same as `CreatedDatetime`.
  - **Unsupported is handled separately** - it never gets a
    Purchase_Header/Tracker row at all (a pure exception + file move, no
    database presence to age off), so it's swept by filesystem modified
    time instead: a new `config_store.expire_stale_files(status_name,
    days, target_status)` moves any PDF sitting in a status folder longer
    than the same 10-day window, called for UNSUPPORTED specifically
    from the same `_expire_stale_unresolved` step.
  - The DB-only status flip doesn't move the file on its own (these are
    older records from a past run, not part of the current job's own
    result list - see `_move_by_status`), so
    `expire_stale_unresolved()` also returns each expired row's FileName
    and the caller moves that PDF into the Manually Updated folder to
    match.
  - Verified directly: a stale row of each of the three DB-tracked
    statuses (11 days since last touch) expires, a fresh Data Mismatch
    row (2 days) doesn't; a stale Unsupported file (11-day-old mtime)
    moves via the filesystem sweep while a fresh one stays put;
    batch-status computation confirmed to ignore Manually Updated rows
    entirely (a batch with some Loaded and some Manually Updated still
    shows as LOADED, not stuck IN PROGRESS).

### Batch membership for auto-resynced Pending In SF records

- A record promoted out of PENDING IN SF by `_resync_pending` (runs
  automatically at the end of every Process/Start job, re-attempting
  Service First for anything still pending - see processor.py) stayed
  in whichever batch it was originally saved under, even though the
  equivalent case for a re-uploaded Data Mismatch/New Template/Excluded
  invoice already moves it into the batch of the run that cleared it
  (`reprocess_reworkable_header`). `usp_ReplaceReservation` now takes an
  optional `@BatchName` and `resync_pending()`/`_resync_pending` pass the
  current job's batch name through, so a Pending In SF record that
  clears during a Start now moves into THAT run's batch the same way,
  by updating its existing tracker row in place - no new row inserted.
  `@BatchName` defaults to NULL and is left unpassed by
  `apply_manual_buyer_order` (the Buyer Order Entry menu action, not a
  Start run), so that caller's behaviour - leave the record in its
  existing batch - is unchanged.

### Invoice extraction fixes (surfaced during GST e-invoice training)

- **Seller GSTIN regex boundary** — stripping spaces before matching could
  eat the word boundary the GSTIN regex needed, silently dropping a
  correctly-printed GSTIN. Now tries the original, space-intact text first.
- **Three-column header (Bill To / Ship To / Invoice Details) dropping data**
  — when a vendor's Invoice Details column has no literal
  "Invoice Details"/"Details" caption (just starts straight with e.g.
  "Inv No."), the whole column — including Invoice No., Dated, and Buyer's
  Order No. — was silently discarded. Now falls back to detecting the
  column boundary structurally, and the header row's own values are no
  longer lost.
- **Wrapped value continuations** — a value that line-wraps in a narrow
  column (e.g. an Invoice No. split across two lines) is now stitched back
  together instead of being read as only its first half.
- **Bare "Invoice :" label** — some vendors label the invoice number with
  no "No." at all; this is now recognized.
- **Anchor-offset bug** — when a matched label phrase straddled two OCR
  tokens, the wrong field's value (e.g. a date instead of an invoice
  number) could be returned. Fixed.
- **Item description word order** — a number glued directly onto the next
  word with no space (e.g. "1000Base-T") could get OCR'd as two
  overlapping boxes and end up spliced into the wrong position in the
  description. Row words are now sorted by box center, not left edge.
- **Item description spacing** — touching/overlapping OCR word boxes are
  now joined with no space instead of always inserting one, so a wrapped
  word like "1000Base-T" no longer gains a stray space.
- **Stray "days" fragment removed** — a bare "days" left over from a
  Warranty column split by OCR no longer leaks into the item description.
- **Freight/courier/shipping charges misclassified as parts** — a charge
  line that carries its own explicit serial number (not just the
  no-serial fallback case) is now correctly tagged as a charge, so it's
  excluded from the Part Description Mapping suggestion list instead of
  being offered as a selectable part description.
- **Charge lines missing Quantity/Direct Unit Cost** — a charge line whose
  row only ever states a flat amount now defaults Quantity to 1 and Rate
  to that amount, instead of failing mandatory-field validation.
- **Duplicate empty charge line** — a charge label that wraps onto a second
  line (e.g. "Freight Charges" / "Shipping") is now merged into the
  original charge line's description instead of opening a second, empty
  charge item.
- **ISO date parsing** — invoice dates printed as `yyyy-mm-dd` (common on
  computer-generated e-invoices) were not recognized, silently blanking
  both Invoice Date and the Due Date computed from it. Now handled.
- **PDF download filename** — downloading/saving an invoice PDF from the
  viewer could lose its real file name on some browsers; the server now
  sends both a plain and an RFC 5987 `Content-Disposition` filename so the
  real name is always kept.

### Part Description Mapping screen

- Renamed the "Invoice Part Description" column to
  "Invoice Part Description (IN SF)" and "Specification" to
  "SF Part Specification" for clarity.
- Purchase Details / Part Details columns now wrap instead of forcing
  horizontal scroll.
- A part whose Service First description already matches the invoice's own
  description is no longer listed, even if its PO's overall status is
  DATA MISMATCH for an unrelated reason — this screen now only surfaces a
  genuine PDF/SF description mismatch.

### Dashboard

- The Status Breakdown popup's invoice list no longer forces horizontal
  scroll — Invoice No., File, Vendor, Invoice Type, Status, and Batch
  columns wrap to fit on one screen.
- The Fields drill-down popup (Dashboard → DATA MISMATCH → Fields) no
  longer shows an "HSN_Type" row (redundant with the row directly above
  it); the field previously labeled "ProductNo" is now shown as
  "HSN/SAC Code", matching the actual saved column name; and it now also
  shows "Buyer Order No" in the Purchase Header section (previously only
  visible elsewhere in the app, not in this popup).

### Business rules

- Default payment terms, used only when neither Service First nor the PDF
  itself states a usable payment-terms value, changed from 45 days to
  30 days — affects both the Payment Terms Code shown on the invoice and
  the Due Date computed from it in that fallback case.
- HSN/SAC Code is now conditionally mandatory for an "Item" (part) line —
  missing exactly when the PDF itself had an HSN that Service First failed
  to confirm; if the PDF never printed one either, there was nothing for
  SF to confirm in the first place and it's not flagged. Stays fully
  optional for a "Charge (Item)" (freight/courier) line, since many
  vendors never print one on those. Source of truth is unchanged for
  either line type: a part's HSN still only ever comes from Service First
  (left blank when SF can't confirm the part, by design), a charge's HSN
  still comes from the PDF (SF is never queried for charges at all). Also
  fixed a duplicate this requirement briefly introduced: "HSN/SAC Code"
  was showing up as two separate rows in the Fields popup for the same
  value — now shown once.

### Other

- Added a per-tab single-tab guard: opening PIIPS in a second tab or
  window shows a blocking screen instead of running two copies at once
  (a convenience, not a security control).
- The app version now shows in the sidebar, next to "Invoice Processing
  Suite" — fetched from a new `/api/version` endpoint so it can never
  drift out of sync with the backend's own version string.
- Added a copyright footer — "© 2026 Precision Techserve Madras Pvt. Ltd.
  All Rights Reserved." plus the app name and version — to the Login
  screen and to the bottom of every page once logged in (pinned level with
  the sidebar's Logout button).

### Viewer role

- Added a fully read-only "Viewer" role. It sees the same invoice-
  processing screens as everyone else (Dashboard, File Explorer, Buyer
  Order Entry, Part Description Mapping, Load, Post, Complete) with every
  mutating action blocked (server-side too, not just hidden in the UI),
  but does not see the Manual screen or any Setup/Mapping/Admin screen
  (Folder/Database/API Configuration, Template, Create Field, Field
  Mapping, Model Training, User Management, Mail Server Setting,
  Announcement, Publish) - those configure the app itself, not data.
- A Viewer account is set up differently from every other role: a Super
  Admin assigns its username and password directly (no email required, no
  auto-generated temp password, no forced change on first login - the
  chosen password is meant to be the permanent one), instead of the normal
  emailed-temp-password flow. Its password isn't held to the usual
  complexity policy either, since it's an admin-assigned internal
  credential (e.g. matching an employee code) rather than a self-service
  one.
- Activating or deactivating a Viewer account sends no email (there's
  usually no email on file for one, and no self-service flow that would
  need notifying); an Admin/Super-Admin-triggered password change for any
  account, Viewer included, still emails the new credentials as before.
- Every outbound email now shows which environment sent it ("Local
  (test)" / "UAT" / "Live") in its footer, read from web.config's own
  `environment` <appSettings> key (`config_store.current_environment()`,
  defaulting to "Local (test)" when absent - the normal case for a
  developer's own machine). `deploy.py`'s publish step now tags the
  staged web.config it copies to `<published_root>/<environment>` with
  the right value automatically.
- Moved "Load" from the Accounts nav group into "Buyer Order Entry" and
  "Part Description Mapping"'s group, which was also renamed from
  "Review" to "Review & Update" to describe all three together.

### Business rules

- A mandatory field whose source is the PDF itself (not Service First,
  System, or a Template value) being missing now routes an invoice to
  NEW TEMPLATE instead of DATA MISMATCH, and copies it into New_Format
  for retraining - e.g. Quantity, Direct Unit Cost, or Line Amount not
  being read off the PDF signals the extraction/template needs work, not
  a one-off data gap. A missing Service-First-sourced field (like `No.`,
  when SF simply doesn't recognize the part) still correctly stays
  DATA MISMATCH. `excel_export.missing_required_fields()` now reports
  each missing field's sheet and source so the two cases can be told
  apart; verified against the full trained-format set with no new false
  positives.

### Viewer role - closing the remaining write endpoints

- Two mutating endpoints were reachable by a Viewer despite the role
  being meant as fully read-only: `POST /api/input/upload` (File
  Explorer's "Upload PDFs" button) and `POST /api/part-description-
  update/save` (Part Description Mapping's "Update" button) had no
  `_require_not_viewer` check. Both now block a Viewer with the same
  403 every other write endpoint already returns. Dashboard's Start,
  Buyer Order Entry's Save, and Load/Post/Complete's advance and reject
  actions were already correctly blocked - only these two were missed
  when the role was first added.
- The default "PBV0030" Viewer account is now seeded automatically on
  every app startup (`database.ensure_default_viewer()`, called
  alongside `ensure_default_super_admin()`), the same always-available
  way "Sadmin" already was. Publish only ever copies code - Local, UAT,
  and Live each have their own separate database, so a user account
  created by hand on one was never going to appear on the others; this
  makes PBV0030 exist everywhere the same way Sadmin already did,
  without a manual re-creation step per environment. Its seeded default
  password is `PIIPS@2026` (was the username itself); Forgot Password
  now works for it too, once it has an email on file to send a new
  temporary password to (it had none before, by design, since normal
  Viewer setup skips email entirely).

### Scanned/photocopied PDF support (PART and Service)

- An invoice with no embedded text layer (a scan or photocopy) used to
  be rejected outright, moved to UNSUPPORTED, every time, regardless of
  type. A new Super Admin-only toggle in Folder Configuration ("Allow
  scanned/photocopied invoices to be processed") switches this to OCR-
  extracting it instead, using the same PaddleOCR path already used for
  plain image files (.png/.jpg) — this infrastructure already existed,
  it just wasn't reachable for a scanned PDF page before. Off by default
  (unchanged behavior); a genuine handheld photo is still rejected
  either way, since OCR off an actual photo (vs. a flat scan) stays
  unreliable regardless of the setting. Applies to normal processing
  only, not Train, which still expects a clean file. Verified end-to-
  end for both invoice types: with the toggle on, previously-rejected
  scans of both PART and Service invoices now correctly extract and
  match their trained formats; with it off, the exact same files are
  rejected to UNSUPPORTED exactly as before.
- Fixed a routing bug this same feature exposed: a scanned invoice whose
  format DID match an already-trained one, but whose OCR misread its own
  Quantity/Rate/Amount table, was landing at NEW TEMPLATE ("needs
  training") - misleading, since retraining an already-recognized
  format doesn't fix one document's own OCR noise. `ocr_engine.read_pdf`
  now reports `IsScanned`; the mandatory-field gate only routes a
  missing PDF-sourced field to NEW TEMPLATE for a born-digital page -
  the same gap on a scanned one now correctly stays DATA MISMATCH
  instead. Verified against the exact case that surfaced it (a scanned
  "IDEAL SYSTEMS" invoice matching its already-trained format11).
- Train now also honors the toggle (originally normal processing only) -
  a scanned file sitting in New_Format is OCR'd and learned/merged like
  any other instead of being stuck there as permanently unsupported.
  This closed out the last of this session's genuinely-unrecoverable
  scans: all 11 remaining scanned files in New_Format (including
  scan1-3.pdf, unsupported since the very start of this session) trained
  successfully in one run - 9 merged into already-known formats, 2
  learned as new ones.
- Fixed a second, earlier routing bug in the same family: a scanned
  invoice whose format DID match an already-trained one, but whose
  Vendor Invoice No. itself couldn't be OCR'd off the page, was still
  landing at NEW TEMPLATE ("needs training") - same problem as the
  Quantity/Rate/Amount case above, just caught earlier in the pipeline
  where the format match hadn't been checked yet. Since the template is
  already known, retraining it fixes nothing; this is this one scan's
  own OCR noise, the same class of problem as any other unreadable
  file. Now routed to UNSUPPORTED instead (the same file-move, no-DB-row
  path every other unreadable file already takes) whenever the format
  matched, the invoice number is missing, and the page was scanned - an
  unrecognized format or a PART invoice with no item lines still route
  to NEW TEMPLATE as before. Verified against invoice 169.pdf (matched
  format53, PaddleOCR misread "Invoice No." as "Involce No." on a poor-
  quality scan) - now lands in UNSUPPORTED with no tracker row created.

### Item-table detection fix (born-digital PDFs)

- `find_table` (the scan that locates where an invoice's item table starts)
  scored keyword matches one row at a time. A layout whose column header
  wraps onto two stacked lines (e.g. "Sl. No Description Unit Qty Net Tax
  Tax Tax Total" / "Price Amount Rate Type Amount Amount") never reached
  the match threshold on either line alone, so the table was invisible to
  the pipeline end to end - a PART invoice (an Amazon marketplace invoice,
  IN-8362.pdf) landed at NEW TEMPLATE with "No item line found", even
  though every other part of its layout was already recognised (format40).
  `find_table` now also tries combining a row with the next one when
  neither alone reaches the threshold - but only when the next row
  doesn't already qualify by itself, so a genuine single-row header
  sitting just above an unrelated short label line (e.g. a "SN | CGST |
  SGST" sub-heading) isn't backdated a row early and dragged into the
  table, which as first written this fix would have quietly done for one
  sample file (`NMBK - 43.pdf`) - caught by re-running the full 290-file
  sample set before and after and diffing file-by-file, not just
  comparing aggregate counts. Note: this only fixes *detecting* the
  table for this layout - IN-8362.pdf's own item row still has its
  Quantity/Rate/Amount figures glued into one text block by a separate,
  unrelated tolerance setting in `_pdf_text_boxes` (tuned for how every
  other supported layout's phrase-level OCR-style boxes behave); fixing
  that safely needs its own careful pass, so that file still needs a
  human to complete it, it just no longer wrongly claims to need
  retraining.
- A related attempt - loosening the item-table cleaner's bare
  "igst"/"cgst"/"sgst" row filter so a real item row that happens to
  name its own tax type inline wouldn't be discarded - was tried and
  **reverted**. The first version gated on row length; that let through
  a tax sub-table's own multi-word column-header row (no real item, just
  verbose labels), corrupting item parsing for 4 other sample files. A
  second version gated on "does the row contain any digit" instead;
  that made things *worse* system-wide, since a genuine standalone tax
  line almost always contains a rate or amount (a digit) - it now kept
  rows the original code correctly dropped, spiking NEW TEMPLATE across
  57 sample files in one run. Getting this right needs the table's
  column positions (to check whether the row actually has a value under
  the Description column), which the cleaner doesn't have access to at
  the point it currently runs - left as still-open work rather than
  shipped as an unsafe heuristic. Caught before merging by rerunning the
  full 290-file sample set after every change and diffing the file-level
  result, not just trusting the aggregate pass/fail counts.
- Buyer state (`buyer_state` / the "State", "GST Order Address State",
  "Ship-to Address" Purchase Header columns) now falls back to Tamil
  Nadu when a vendor's layout prints no Buyer GSTIN and no labelled
  Buyer State field at all - this app only ever processes Precision
  Techserve's own inbound invoices, and Precision Techserve's own
  registered address never moves, so a blank buyer-side state here only
  ever means the vendor didn't print one, never that the buyer was
  actually somewhere else. A parallel idea - guessing the *seller's*
  state from free text in its (often small/unregistered vendor) address
  block when no GSTIN is printed either - was tried and **reverted**:
  for one sample vendor (SHWETMANI ENTERPRISES) the "Seller Address"
  field itself was already mis-anchored (it had captured unrelated
  invoice-body text, not the real address), and the text-search matched
  "GOA" inside "5. CAPRI, GOA, Break-Fix..." - silently writing the
  wrong state (Goa) instead of the vendor's real Maharashtra. A wrong
  GST state code is worse than a correctly-flagged NEW TEMPLATE, so this
  stays an open gap for small/unregistered vendors rather than a risky
  guess.

## 2.1 — 2026-08-13 19:48, initial release (retrospective summary)

Everything below shipped under the `2.1` version string, from the project's
first commit up through the point 2.2 branched off. Grouped by theme for
reference, not in strict chronological order.

### Core extraction / OCR / GST logic

- Address parsing: stripped landmark ("Near ..."), intercom, ISO-certification
  boilerplate, and unlabeled phone numbers out of Address 2; fixed glued PIN
  code parsing; capped address fields to 50 characters.
- Item descriptions: stripped serial-number echoes, trailing GST%, page-footer
  noise, and trailing summary-section text that had been leaking in; kept
  genuine bare dimension specs (e.g. `18.5"`) from being dropped; recognized a
  no-serial, no-own-row-HSN item line instead of merging it into the next
  charge line; recovered Quantity/Rate/Amount from a garbled scanned-image
  continuation row.
- Dates: recognized dot-separated dates and dense 4-digit HSN table layouts;
  recovered buyer block and document date on labels-optional layouts.
- Invoice No.: recognized the "Invioce No:" vendor typo; stripped a stray
  trailing date that could glue onto it.
- Buyer order number: found the buyer order serial across a two-column page's
  interleaved OCR text.
- Seller/Pay-to Name: fixed extraction when a title splits across columns.
- GST/tax: added a per-item GST % fallback; reworked freight/courier GST % to
  reconcile against the invoice's own tax total instead of inheriting the
  item tax rate; fixed GST Group Code collapsing "Service 0%" to just
  "Service"; fixed GST Group Type/Code and No. for freight/charge lines on
  PART invoices; made GST Group Code/Type/Base Amount mandatory.
- Format/status handling: renamed INCOMPLETE DATA to DATA MISMATCH; added the
  NEW TEMPLATE status, later reserved strictly for unrecognized formats (not
  Service First item-lookup misses); a blank Purchase Line No. now correctly
  moves an invoice to DATA MISMATCH instead of PENDING IN SF; a `None`-source
  field can no longer cause a false DATA MISMATCH and is hidden from the
  Fields drill-down; rejected scanned/photocopied PDFs outright instead of
  OCR-extracting garbage from them.
- Service First integration: stopped trusting unconfirmed item-code matches
  from Service First; stopped letting a Service First call blank out a good
  field when SF's own data was missing; batched Service First calls once per
  run (later chunked so one large run can't time out everything) instead of
  once per invoice; flagged Nav Part Description mismatches; refreshed the PO
  Number Format from the current template at batch download.
- Duplicate/re-upload handling: gave duplicate invoices a real tracker row;
  let a re-upload through when the file's linked invoice was Excluded;
  re-processing an Excluded invoice now updates its existing record instead
  of duplicating it.
- Unit cost: derived item unit cost from Amount / Quantity when OCR missed
  the Rate column.

### Workflow / lifecycle / Dashboard

- Reworked batch numbering and status lifecycle; added Viewer role gaps
  cleanup and assorted fixes.
- Added a Navision Document No. column and an Accounts/Admin/Super Admin
  reject action on the Post page; styled the per-row Reject button as a
  danger action.
- Ordered the Dashboard batches table by batch, not a header's CreatedAt.
- Archived Posted/Completed invoices into `ALL_INVOICES` under the Folder
  Path.
- Showed the Dashboard "Fields" drill-down button to every role (including
  Admin).
- Added the Part Description Mapping menu (screen that 2.2 later refined).

### Admin, security, and users

- Added user email notifications, forced password change on first login, and
  mail server settings; showed the account type in the welcome email; fixed
  email sign-in links.
- Turned "My password" into an admin-driven Change Password / assignment
  form.
- Added site-wide Announcements (Super Admin).
- Added a pre-login Database Configuration bootstrap screen; switched
  display queries to NOLOCK.
- Stored `config.json`'s `db_connection` as plain text instead of
  DPAPI-encrypted.
- Restored the self-lockout guard.

### UI/UX

- General UI/UX polish: modern confirm dialogs, password visibility toggle,
  friendlier error messages.
- Replaced the PIIPS logo with a new monogram mark.
- Renamed "Precision Intelligence" to "Precision Intelligent" throughout.

### Deployment / ops / repo hygiene

- Added a deploy script, `requirements.txt`, and the UAT Deployment Guide;
  later refreshed the deploy runbook (UAT/live robocopy + NSSM setup steps)
  and fixed IIS WebDAV 405 errors.
- Defaulted a fresh `config.json`'s `folder_path` to `E:\PIIPS_UPloads`.
- Fixed `.gitignore` negation for the tracked Deployment Guide PDF; kept
  `PIIPS.sql` out of git and out of Publish deployments; made Publish push
  already-committed-but-unpushed commits too; removed sample invoice PDFs
  and generated manuals from the repo.
