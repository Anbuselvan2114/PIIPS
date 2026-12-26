"""Take fresh screenshots of every PIIPS screen, per role, for the manuals.

Read-only: it signs in by minting a session token for an existing local user
(no password needed, nothing is saved), opens each sidebar menu the role can
see and saves a screenshot. It never clicks Save/Start/Delete/Upload.

    venv\\Scripts\\python.exe docs\\manual_source\\shoot.py            # all roles
    venv\\Scripts\\python.exe docs\\manual_source\\shoot.py admin user # some roles

Output: docs/manual_source/screens/<role>/<menukey>.png (+ sidebar.png,
login*.png) and progress.txt for the live progress window.
"""
import json
import os
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from playwright.sync_api import sync_playwright  # noqa: E402

from backend.api import security  # noqa: E402
from backend.db import database  # noqa: E402

BASE = os.environ.get("PIIPS_URL", "http://127.0.0.1:5000")
OUT = os.path.join(os.path.dirname(__file__), "screens")
PROGRESS = os.path.join(os.path.dirname(__file__), "progress.txt")

# Role -> (user id whose token is used, role name shown). User and Accounts
# have no local account, so the Super Admin's session is shown with that
# role's menus and screens (the screens are the same; only the menus and
# buttons differ, and those follow the role name).
ROLES = {
    "superadmin": ("Super Admin", "Sadmin"),
    "admin": ("Admin", "Admin"),
    "user": ("User", "User"),
    "accounts": ("Accounts", "Accounts"),
    "viewer": ("Viewer", "Viewer"),
}


# Manuals go to every user: server addresses, logins, mail hosts and staff
# names/emails are replaced ON THE PAGE just before a shot (nothing is saved).
HIDE_PRIVATE_JS = r"""() => {
  const ip = /\b\d{1,3}(\.\d{1,3}){3}\b/g, mail = /[\w.+-]+@[\w-]+(\.[\w-]+)+/g, url = /https?:\/\/[^\s"'<>]+/g;
  const secretName = /server|host|user|uid|login|password|pwd|url|endpoint|smtp|mail|email|sender|instance|database|catalog|connection/i;
  const setVal = (el, v) => { const d = Object.getOwnPropertyDescriptor(el.__proto__, 'value'); d.set.call(el, v); };
  document.querySelectorAll('input, textarea').forEach(el => {
    if (['checkbox', 'radio', 'file', 'button', 'submit', 'hidden', 'range', 'color'].includes(el.type)) return;
    const v = el.value || '';
    const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
                  (el.closest('label, .field, .form-row, div') || {}).textContent].join(' ').slice(0, 300);
    if (!v) return;
    if (mail.test(v)) setVal(el, v.replace(mail, 'user@example.com'));
    else if (url.test(v)) setVal(el, v.replace(url, 'https://server.example/'));
    else if (ip.test(v)) setVal(el, v.replace(ip, '10.0.0.10'));
    else if (secretName.test(hint) && !/^\d+$/.test(v)) setVal(el, el.type === 'password' ? v : 'example');
    mail.lastIndex = url.lastIndex = ip.lastIndex = 0;
  });
  document.querySelectorAll('table').forEach(t => {
    const heads = [...t.querySelectorAll('thead th')].map(h => h.textContent.trim().toLowerCase());
    const personal = heads.map(h => /(^|\s)(name|user ?name|full name|email|e-mail|mobile|phone|created by|modified by)(\s|$)/.test(h) && !/template|file|field|vendor|status|role|column|menu|type/.test(h));
    t.querySelectorAll('tbody tr').forEach((tr, r) => {
      [...tr.children].forEach((td, c) => {
        if (personal[c]) td.textContent = /mail/.test(heads[c]) ? `user${r + 1}@example.com` : /mobile|phone/.test(heads[c]) ? '90000 00000' : `User ${r + 1}`;
      });
    });
  });
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walk.nextNode());) {
    const t = n.nodeValue;
    if (mail.test(t) || ip.test(t) || url.test(t)) n.nodeValue = t.replace(mail, 'user@example.com').replace(url, 'https://server.example/').replace(ip, '10.0.0.10');
    mail.lastIndex = url.lastIndex = ip.lastIndex = 0;
  }
}"""


def _hide_private(page):
    try:
        page.evaluate(HIDE_PRIVATE_JS)
        page.wait_for_timeout(150)
    except Exception as exc:  # noqa: BLE001
        print("could not hide private details:", exc)


def _users():
    c = database.get_connection().cursor()
    c.execute("SELECT u.UserId, t.UserTypeName FROM tbl_User u JOIN tbl_UserType t "
              "ON t.UserTypeId = u.UserTypeID WHERE u.IsActive = 1")
    found = {}
    for uid, role in c.fetchall():
        found.setdefault(role, uid)
    return found


def _menus(role_name):
    """Menu keys and labels the role sees, from the running app's own config."""
    src = open(os.path.join(ROOT, "frontend", "src", "menuConfig.js"), encoding="utf-8").read()
    import re
    menu = re.findall(r'\["(\w+)", "([^"]+)", "[^"]*", "([^"]+)"\]', src)
    hidden = {"vendorcode"}
    if role_name == "Super Admin":
        return [(k, l) for k, l, _ in menu if k not in hidden]
    allowed = database.get_role_menus().get(role_name.lower(), [])
    extra = ["scheduler"]                       # shown to every role (read only)
    return [(k, l) for k, l, _ in menu if (k in allowed or k in extra) and k not in hidden]


def _progress(text):
    with open(PROGRESS, "w", encoding="utf-8") as fh:
        fh.write(text)


def _settle(page, ms=1800):
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001 - a polling page never goes idle
        pass
    page.wait_for_timeout(ms)


def _close_popups(page):
    for sel in ("button:has-text('Close')", "button:has-text('×')", ".modal-close"):
        try:
            for b in page.locator(sel).all()[:3]:
                if b.is_visible():
                    b.click(timeout=1000)
                    page.wait_for_timeout(300)
        except Exception:  # noqa: BLE001
            pass


def shoot(roles):
    users = _users()
    os.makedirs(OUT, exist_ok=True)
    plan = []
    for key in roles:
        role_name, shown = ROLES[key]
        uid = users.get(role_name) or users["Super Admin"]
        plan.append((key, role_name, shown, uid, _menus(role_name)))
    total = sum(len(m) + 1 for *_, m in plan) + 3
    done = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        # --- logged-out views (login, forgot password), standard theme ---
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page = ctx.new_page()
        page.add_init_script("localStorage.setItem('piips_theme','standard')")
        page.goto(BASE + "/")
        page.wait_for_selector(".auth-card", timeout=60000)
        _settle(page, 800)
        os.makedirs(os.path.join(OUT, "common"), exist_ok=True)
        page.screenshot(path=os.path.join(OUT, "common", "login.png"))
        done += 1
        for theme in ("light", "dark", "oceanblue"):
            page.evaluate(f"localStorage.setItem('piips_theme','{theme}')")
            page.reload(); page.wait_for_selector(".auth-card"); _settle(page, 600)
            page.screenshot(path=os.path.join(OUT, "common", f"login_{theme}.png"))
        done += 1
        page.evaluate("localStorage.setItem('piips_theme','standard')")
        page.reload(); page.wait_for_selector(".auth-card"); _settle(page, 500)
        try:
            page.get_by_text("Forgot password", exact=False).first.click(timeout=3000)
            _settle(page, 600)
            page.screenshot(path=os.path.join(OUT, "common", "forgot_password.png"))
        except Exception as exc:  # noqa: BLE001
            print("forgot password view not found:", exc)
        done += 1
        ctx.close()

        for key, role_name, shown, uid, menus in plan:
            folder = os.path.join(OUT, key)
            os.makedirs(folder, exist_ok=True)
            user = {"user_id": uid, "username": shown, "user_type": role_name,
                    "user_type_id": 0, "must_change_password": False}
            token = security.issue_token(uid, ttl=3600)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            page = ctx.new_page()
            page.add_init_script(
                "localStorage.setItem('piips_token', %s);"
                "localStorage.setItem('piips_user', %s);"
                "localStorage.setItem('piips_theme', 'standard');"
                "localStorage.setItem('piips_collapsed', '0');"
                % (json.dumps(token), json.dumps(json.dumps(user))))
            page.goto(BASE + "/")
            page.wait_for_selector(".sidebar", timeout=60000)
            _settle(page)
            _close_popups(page)
            _hide_private(page)
            page.locator(".sidebar").screenshot(path=os.path.join(folder, "sidebar.png"))
            done += 1
            for mkey, label in menus:
                _progress(f"{done}/{total}\n{role_name}: {label}")
                try:
                    item = page.locator(".sidebar-menu .nav-item", has_text=label).first
                    item.evaluate("e => { e.scrollIntoView({block: 'center'}); e.click(); }")
                    _settle(page)
                    _close_popups(page)
                    # The app scrolls inside its own panel, so grow the window to the
                    # page's full height (capped) for the shot, then put it back.
                    h = page.evaluate("""() => Math.max(...[document.scrollingElement,
                        ...document.querySelectorAll('.main, .content, .page, main')]
                        .filter(Boolean).map(e => e.scrollHeight))""")
                    tall = max(900, min(int(h) + 80, 2600))
                    if tall > 900:
                        page.set_viewport_size({"width": 1440, "height": tall})
                        page.wait_for_timeout(700)
                    _hide_private(page)
                    page.screenshot(path=os.path.join(folder, f"{mkey}.png"))
                    if tall > 900:
                        page.set_viewport_size({"width": 1440, "height": 900})
                    print(f"ok   {key:10s} {mkey}")
                except Exception as exc:  # noqa: BLE001
                    print(f"FAIL {key:10s} {mkey}: {exc}")
                done += 1
            ctx.close()
        browser.close()
    _progress(f"{total}/{total}\nDone")


if __name__ == "__main__":
    wanted = [a for a in sys.argv[1:] if a in ROLES] or list(ROLES)
    shoot(wanted)
