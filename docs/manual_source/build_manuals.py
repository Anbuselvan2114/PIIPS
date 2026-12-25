"""Build the PIIPS manual PDFs from docs/manual_source/content + screens.

    venv\\Scripts\\python.exe docs\\manual_source\\shoot.py           # 1. fresh screenshots
    venv\\Scripts\\python.exe docs\\manual_source\\build_manuals.py   # 2. PDFs -> manuals/

Content is plain HTML fragments (one per chapter / per menu):
  content/user/*.html        User Manuals (one PDF per role)
  content/developer/*.html   Developer Manual
  content/deployment/*.html  Deployment Guide
  <figure data-shot="KEY" data-caption="..."></figure>  -> screens/<role>/KEY.png
  <div class="role-note" data-roles="admin,superadmin"> -> kept only in those roles' manuals
"""
import datetime
import html
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ROOT)
CONTENT = os.path.join(HERE, "content")
SCREENS = os.path.join(HERE, "screens")
BUILD = os.path.join(HERE, "build")
OUT = os.path.join(ROOT, "manuals")

ROLES = {   # key -> (role name, output file)
    "user": ("User", "PIIPS_User_Manual_User.pdf"),
    "accounts": ("Accounts", "PIIPS_User_Manual_Accounts.pdf"),
    "admin": ("Admin", "PIIPS_User_Manual_Admin.pdf"),
    "superadmin": ("Super Admin", "PIIPS_User_Manual_Super_Admin.pdf"),
    "viewer": ("Viewer", "PIIPS_User_Manual_Viewer.pdf"),
}
ROLE_SUMMARY = {
    "user": "uploads and processes invoices, fixes Buyer Order Nos. and part descriptions, and marks invoices as Loaded",
    "accounts": "marks Loaded invoices as Posted and Completed in NAV",
    "admin": "runs the day-to-day processing and looks after folders, templates, fields and users",
    "superadmin": "has every screen, including system configuration, screen access, training and publishing",
    "viewer": "can look at every invoice-processing screen but cannot change anything",
}
missing_shots = []


def app_version():
    src = open(os.path.join(ROOT, "backend", "api", "app.py"), encoding="utf-8").read()
    m = re.search(r'^\s*version="([^"]+)"', src, re.M)
    return m.group(1) if m else ""


def role_menus(role_key):
    """Sidebar menu keys (in sidebar order) the role sees."""
    from backend.db import database
    src = open(os.path.join(ROOT, "frontend", "src", "menuConfig.js"), encoding="utf-8").read()
    menu = [k for k, _l, _g in re.findall(r'\["(\w+)", "([^"]+)", "[^"]*", "([^"]+)"\]', src)]
    menu = [k for k in menu if k != "vendorcode"]
    if role_key == "superadmin":
        return menu
    allowed = set(database.get_role_menus().get(ROLES[role_key][0].lower(), [])) | {"scheduler"}
    return [k for k in menu if k in allowed]


def shot_path(key, role_key):
    for folder in (role_key, "superadmin", "common"):
        p = os.path.join(SCREENS, folder, key + ".png")
        if os.path.isfile(p):
            return p
    return None


def resolve(fragment, role_key):
    # role notes: keep only this role's
    def keep_note(m):
        roles = {r.strip() for r in m.group(1).split(",")}
        return m.group(0) if role_key in roles or "all" in roles else ""
    fragment = re.sub(r'<div class="role-note" data-roles="([^"]*)">.*?</div>', keep_note, fragment,
                      flags=re.S)

    def figure(m):
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        key = attrs.get("data-shot", "")
        p = shot_path(key, role_key)
        if not p:
            missing_shots.append(f"{role_key}:{key}")
            return ""
        cap = attrs.get("data-caption", "")
        rel = os.path.relpath(p, BUILD).replace("\\", "/")
        return (f'<figure><img src="{rel}" alt="{html.escape(cap)}">'
                + (f"<figcaption>{cap}</figcaption>" if cap else "") + "</figure>")
    return re.sub(r"<figure([^>]*)>\s*</figure>", figure, fragment)


def chapters(folder, names=None):
    d = os.path.join(CONTENT, folder)
    files = sorted(f for f in os.listdir(d) if f.endswith(".html")) if names is None else \
        [n + ".html" for n in names if os.path.isfile(os.path.join(d, n + ".html"))]
    return [open(os.path.join(d, f), encoding="utf-8").read() for f in files]


CSS = """
@page { size: A4; margin: 16mm 14mm 18mm 14mm; }
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 10.5pt; color: #1f2937; line-height: 1.5; }
h1 { font-size: 26pt; margin: 0; color: #0f172a; font-weight: 300; letter-spacing: 3px; }
h2 { font-size: 17pt; color: #0e7490; border-bottom: 2px solid #0e7490; padding-bottom: 4px;
     margin-top: 0; page-break-before: always; }
h3 { font-size: 12.5pt; color: #0f172a; margin: 18px 0 6px; }
h4 { font-size: 11pt; margin: 12px 0 4px; }
p, li { orphans: 3; widows: 3; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9.5pt; page-break-inside: auto; }
th, td { border: 1px solid #d1d5db; padding: 5px 7px; text-align: left; vertical-align: top; }
th { background: #ecfeff; color: #0b6079; }
tr { page-break-inside: avoid; }
figure { margin: 10px 0 14px; page-break-inside: avoid; text-align: center; }
figure img { max-width: 100%; max-height: 225mm; border: 1px solid #cbd5e1; border-radius: 6px;
             box-shadow: 0 1px 4px rgba(0,0,0,.12); }
figcaption { font-size: 9pt; color: #64748b; margin-top: 4px; font-style: italic; }
pre { background: #0f172a; color: #e2e8f0; padding: 8px 10px; border-radius: 6px; font-size: 8.5pt;
      white-space: pre-wrap; word-break: break-all; page-break-inside: avoid; }
code { font-family: Consolas, monospace; font-size: 9pt; }
p code, li code, td code { background: #f1f5f9; padding: 0 3px; border-radius: 3px; color: #0b6079; }
.role-note { background: #f0f9ff; border-left: 4px solid #0e7490; padding: 6px 10px; margin: 8px 0; }
.cover { height: 250mm; display: flex; flex-direction: column; justify-content: center; align-items: center;
         text-align: center; }
.cover img { width: 120px; margin-bottom: 22px; }
.cover .by { font-weight: 700; letter-spacing: 2px; color: #6b7280; font-size: 10pt; margin-top: 4px; }
.cover .title { font-size: 20pt; color: #0e7490; margin-top: 34px; font-weight: 600; }
.cover .meta { margin-top: 18px; color: #475569; font-size: 10.5pt; line-height: 1.8; }
.toc h2 { page-break-before: always; }
.toc ol { columns: 1; font-size: 11pt; line-height: 1.9; }
.toc a { color: #0f172a; text-decoration: none; }
"""


def page_html(title, subtitle, meta_lines, body_fragments):
    # anchors + table of contents from the <h2>s
    toc, out = [], []
    for i, frag in enumerate(body_fragments):
        def anchor(m, i=i):
            text = re.sub("<[^>]+>", "", m.group(1)).strip()
            toc.append((f"c{i}", text))
            return f'<h2 id="c{i}">{m.group(1)}</h2>'
        out.append(re.sub(r"<h2>(.*?)</h2>", anchor, frag, count=1, flags=re.S))
    logo = os.path.relpath(os.path.join(ROOT, "assets", "logo", "PIIPS-gem.svg"), BUILD).replace("\\", "/")
    cover = (f'<div class="cover"><img src="{logo}"><h1>PIIPS</h1><div class="by">BY PRECISION GROUP</div>'
             f'<div>Precision Intelligent Invoice Processing Suite</div>'
             f'<div class="title">{html.escape(title)}</div>'
             + (f"<div>{html.escape(subtitle)}</div>" if subtitle else "")
             + '<div class="meta">' + "<br>".join(html.escape(x) for x in meta_lines) + "</div></div>")
    toc_html = ('<div class="toc"><h2>Contents</h2><ol>'
                + "".join(f'<li><a href="#{a}">{html.escape(t)}</a></li>' for a, t in toc) + "</ol></div>")
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{CSS}</style></head><body>{cover}{toc_html}{''.join(out)}</body></html>")


def build():
    from playwright.sync_api import sync_playwright
    os.makedirs(BUILD, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    ver = app_version()
    today = datetime.date.today().strftime("%d %B %Y")
    meta = [f"Version {ver}", f"Updated {today}", "Screenshots taken from the current application"]
    docs = []
    for key, (role, fname) in ROLES.items():
        menus = role_menus(key)
        frags = chapters("user", ["00_intro", "01_signin", "02_workflow", "03_statuses", "05_gpt_chat"]) + chapters("user", menus)
        body = [resolve(f, key) for f in frags]
        docs.append((fname, page_html("User Manual", f"Role: {role} - {ROLE_SUMMARY[key]}", meta, body)))
    if os.path.isdir(os.path.join(CONTENT, "developer")):
        docs.append(("PIIPS_Developer_Manual.pdf",
                     page_html("Developer Manual", "Architecture, code, data and how to extend PIIPS", meta,
                               [resolve(f, "superadmin") for f in chapters("developer")])))
    if os.path.isdir(os.path.join(CONTENT, "deployment")):
        docs.append(("PIIPS_UAT_Deployment_Guide.pdf",
                     page_html("Deployment Guide", "Installing and upgrading PIIPS on a UAT or production server",
                               meta, [resolve(f, "superadmin") for f in chapters("deployment")])))
    footer = ('<div style="font-size:8px;width:100%;padding:0 14mm;color:#94a3b8;display:flex;'
              'justify-content:space-between"><span>PIIPS by Precision Group - {t}</span>'
              '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page()
        for fname, doc in docs:
            src = os.path.join(BUILD, fname.replace(".pdf", ".html"))
            open(src, "w", encoding="utf-8").write(doc)
            page.goto("file:///" + src.replace("\\", "/"))
            page.wait_for_timeout(500)
            title = fname.replace(".pdf", "").replace("PIIPS_", "").replace("_", " ")
            page.pdf(path=os.path.join(OUT, fname), format="A4", print_background=True,
                     display_header_footer=True, header_template="<span></span>",
                     footer_template=footer.replace("{t}", title),
                     margin={"top": "16mm", "bottom": "18mm", "left": "14mm", "right": "14mm"})
            print("built", fname)
        browser.close()
    if missing_shots:
        print("missing screenshots:", ", ".join(sorted(set(missing_shots))))


if __name__ == "__main__":
    build()
