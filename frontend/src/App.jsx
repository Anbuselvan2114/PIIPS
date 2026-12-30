import { useState, useEffect } from "react";
import { Logo, AnnouncementBell, HeaderProgress, fmtPct } from "./components";
import Dashboard from "./Dashboard";
import Configuration from "./Configuration";
import DatabaseConfig from "./DatabaseConfig";
import ApiConfiguration from "./ApiConfiguration";
import Training from "./Training";
import InputFiles from "./InputFiles";
import InvoiceSearch from "./InvoiceSearch";
import CompletedInvoices from "./CompletedInvoices";
import CreateField from "./CreateField";
import Mapping from "./Mapping";
import Template from "./Template";
import UserManagement from "./UserManagement";
import BuyerOrderEntry from "./BuyerOrderEntry";
import VendorCodeEntry from "./VendorCodeEntry";
import PartDescriptionUpdate from "./PartDescriptionUpdate";
import RoleMenuAccess from "./RoleMenuAccess";
import Lifecycle from "./Lifecycle";
import Login from "./Login";
import ForgotPassword from "./ForgotPassword";
import ChangePassword from "./ChangePassword";
import MailSettings from "./MailSettings";
import Announcement from "./Announcement";
import Scheduler from "./Scheduler";
import PerformanceSettings from "./PerformanceSettings";
import Manuals from "./Manuals";
import Publish from "./Publish";
import Reports from "./Reports";
import GptChat from "./GptChat";
import CortexScreen from "./CortexScreen";
import { getConfig, getVersion, getRoleMenus, setToken, getToken, logoutSession, gptConfig } from "./api";
import { MENU, HIDDEN_MENU_KEYS, SUPER_ADMIN_ONLY_KEYS } from "./menuConfig";
import MenuIcon from "./menuIcons";

// Fallback used until /api/role-menus answers (and if it ever fails) - also
// exactly what a brand new deployment's tbl_RoleMenu is seeded with (see
// database._ROLE_MENU_DEFAULTS, which MUST be kept in sync with this).
// Super Admin/Developer are never fetched or configurable - they always see
// every menu (MENU.map below), enforced here regardless of what the Screen
// Access menu's own table might ever contain.
const DEFAULT_ROLE_MENUS = {
  admin: ["dashboard", "input", "manual", "invoicesearch", "buyerorder", "partdescupdate",
          "load", "post", "complete",
          "configuration", "apiconfig", "template", "createfield", "users"],
  // Users process invoices, fix Buyer Order Nos, and Load them. NAV Vendor
  // Code Entry and Completed Invoices are deliberately not listed for any
  // configurable role below EXCEPT Viewer (see that entry's own comment) -
  // access removed menu-wide otherwise (still reachable by Super Admin/
  // Developer, which always sees every menu regardless of this table - see
  // the comment above DEFAULT_ROLE_MENUS).
  user: ["dashboard", "input", "manual", "invoicesearch", "buyerorder", "partdescupdate", "load"],
  // Accounts run the downstream Post / Complete steps.
  accounts: ["dashboard", "input", "manual", "invoicesearch", "post", "complete"],
  // Viewer sees invoice-processing data read-only (every mutating action is
  // blocked server-side too, app.py's _require_not_viewer) but not the
  // Setup/Mapping/Admin screens - those configure the app itself rather
  // than show data, and aren't meant for this role. The whole "Super Admin"
  // sidebar group (Vendor Code Entry, Completed Invoices, Reports) IS
  // granted to Viewer though - every one of those screens is itself just a
  // list/report to look at, nothing Viewer's own read-only restriction
  // doesn't already handle, and their backend endpoints were updated
  // alongside this to allow Viewer too (see app.py's
  // _require_developer_or_viewer). Vendor Code Entry stays invisible
  // regardless, for every role including Super Admin - see HIDDEN_MENU_KEYS
  // in menuConfig.js.
  viewer: ["dashboard", "input", "invoicesearch", "buyerorder", "partdescupdate", "load", "post", "complete",
           "vendorcode", "completedinvoices", "reports"],
};

// Load / Post / Complete are one component parameterised by stage.
const Load = (p) => <Lifecycle {...p} stage="load" />;
const Post = (p) => <Lifecycle {...p} stage="post" />;
const Complete = (p) => <Lifecycle {...p} stage="complete" />;

const PAGES = {
  dashboard: Dashboard, configuration: Configuration, input: InputFiles,
  invoicesearch: InvoiceSearch, completedinvoices: CompletedInvoices,
  training: Training, createfield: CreateField, mapping: Mapping,
  template: Template, users: UserManagement, dbconfig: DatabaseConfig,
  apiconfig: ApiConfiguration, buyerorder: BuyerOrderEntry,
  vendorcode: VendorCodeEntry,
  partdescupdate: PartDescriptionUpdate,
  load: Load, post: Post, complete: Complete, manual: Manuals,
  publish: Publish, mailsettings: MailSettings, announcement: Announcement, scheduler: Scheduler, performance: PerformanceSettings,
  rolemenus: RoleMenuAccess,
  reports: Reports,
  cortexchat: CortexScreen,
};

const loadUser = () => {
  // A "Sign in to PIIPS" link from a welcome/password-reset email carries
  // ?signout=1 - it's often opened in the same browser an admin just used
  // to create the account, so any session already active here must be
  // cleared instead of silently showing that admin's own dashboard.
  const params = new URLSearchParams(window.location.search);
  if (params.get("signout") === "1") {
    localStorage.removeItem("piips_user");
    setToken("");
    params.delete("signout");
    const rest = params.toString();
    window.history.replaceState({}, "", window.location.pathname + (rest ? `?${rest}` : ""));
    return null;
  }
  // A stored user with no session token (signed in before tokens existed,
  // or the token was cleared) can't call the API - make them sign in again.
  if (!getToken()) { localStorage.removeItem("piips_user"); return null; }
  try { return JSON.parse(localStorage.getItem("piips_user")); } catch { return null; }
};

export default function App() {
  const [user, setUser] = useState(loadUser);
  const [authView, setAuthView] = useState("login");
  // Remember the page across a browser refresh (otherwise F5 always drops
  // you back on the Dashboard). A fresh login still starts on Dashboard
  // (see onSuccess below); only a reload restores the last page.
  const [page, setPage] = useState(() => localStorage.getItem("piips_page") || "dashboard");
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("piips_collapsed") === "1");
  // How far a scheduled run has got (null = none going): the Scheduler menu
  // button fills like a progress bar, with a flash moving left to right.
  const [scheduledPct, setScheduledPct] = useState(null);
  const [theme, setTheme] = useState(() => localStorage.getItem("piips_theme") || "standard");
  // null = still checking. Logging in needs a working DB, so a fresh
  // deploy with an empty/missing config.json would otherwise strand
  // everyone on a Login screen that can never succeed, with no way to
  // reach Database Configuration (that page is normally only reachable
  // AFTER logging in). Checked before rendering Login at all - see
  // /api/config's public db_configured flag and /api/db-config's matching
  // bootstrap exception (both skip the Super-Admin gate only while this
  // is false).
  const [dbConfigured, setDbConfigured] = useState(null);

  useEffect(() => {
    getConfig()
      .then((c) => setDbConfigured(!!c.db_configured))
      // If /api/config itself can't be reached, the backend is down for
      // everyone regardless - fail open to the normal Login screen rather
      // than get stuck showing nothing.
      .catch(() => setDbConfigured(true));
  }, []);

  // Shown in the sidebar footer - fetched rather than hardcoded so it
  // never drifts out of sync with app.py's own `version=`.
  const [appVersion, setAppVersion] = useState("");
  useEffect(() => {
    getVersion().then((v) => setAppVersion(v.version)).catch(() => {});
  }, []);

  // Is the Cortex help chat switched on? When it is, the full-page "Cortex" menu
  // appears for everyone (like Scheduler) and the corner pop-up button shows; when
  // off, neither does. Re-checked periodically so a Super Admin toggling it in API
  // Configuration takes effect without a reload.
  const [gptOn, setGptOn] = useState(false);
  useEffect(() => {
    let live = true;
    const pull = () => gptConfig().then((c) => { if (live) setGptOn(!!c.enabled); }).catch(() => {});
    pull();
    const t = setInterval(pull, 60000);
    return () => { live = false; clearInterval(t); };
  }, []);

  // Which menu keys each role can see - starts at DEFAULT_ROLE_MENUS (so
  // the sidebar never flashes empty/wrong while this loads) and is
  // replaced once /api/role-menus answers. refreshRoleMenus is passed down
  // to every page as onRoleMenusSaved so the Screen Access menu's own Save
  // button can re-run it, applying a Super Admin's edit to their own
  // sidebar immediately without a full reload. Super Admin/Developer are
  // always the full MENU list, never fetched - see DEFAULT_ROLE_MENUS.
  const [roleMenus, setRoleMenus] = useState(DEFAULT_ROLE_MENUS);
  const refreshRoleMenus = () =>
    getRoleMenus()
      .then((r) => setRoleMenus((prev) => ({ ...prev, ...(r.mapping || {}) })))
      .catch(() => {});
  useEffect(() => { refreshRoleMenus(); }, []);

  // Single-tab guard: a casual convenience, not real security - a private
  // window, a different browser, or simply not supporting BroadcastChannel
  // all sail straight past this, same caveat as the DevTools deterrent
  // below. One tab's channel answers "ping" with "pong"; a tab that gets a
  // pong back knows it's a duplicate and shows a blocking screen instead
  // of the app. `retryTick` re-runs the handshake (e.g. after closing the
  // other tab) without a full page reload.
  // null = still running the handshake (nothing else renders meanwhile,
  // so a genuine duplicate tab never gets a flash of real content first).
  const [otherTabOpen, setOtherTabOpen] = useState(null);
  const [retryTick, setRetryTick] = useState(0);
  useEffect(() => {
    if (typeof BroadcastChannel === "undefined") {
      setOtherTabOpen(false);   // unsupported browser - fail open, never stay stuck on null
      return undefined;
    }
    const channel = new BroadcastChannel("piips-single-tab");
    let settled = false;
    channel.onmessage = (e) => {
      if (e.data === "ping") channel.postMessage("pong");
      else if (e.data === "pong") { settled = true; setOtherTabOpen(true); }
    };
    channel.postMessage("ping");
    const timer = setTimeout(() => {
      if (!settled) setOtherTabOpen(false);
    }, 300);
    return () => { clearTimeout(timer); channel.close(); };
  }, [retryTick]);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("piips_theme", theme);
  }, [theme]);

  // Keep the remembered page in step with where the user is, so a refresh
  // returns here instead of the Dashboard.
  useEffect(() => { localStorage.setItem("piips_page", page); }, [page]);

  // Casual deterrents only, not real security - DevTools is a feature of
  // the user's own browser and cannot be blocked from the page they're
  // viewing (a different shortcut, the browser menu, or an external tool
  // always gets there). Anything that actually matters is enforced
  // server-side regardless of what's visible here.
  // The Super Admin is exempt: they may right-click and open DevTools to
  // inspect the page. Everyone else has right-click and the DevTools
  // shortcuts blocked. Re-runs on login/logout so the exemption follows
  // whoever is signed in.
  useEffect(() => {
    const isSuperAdmin = (user?.user_type || "").toLowerCase() === "super admin";
    if (isSuperAdmin) return undefined;   // Super Admin may inspect the page
    const blockContextMenu = (e) => e.preventDefault();
    const blockDevToolsKeys = (e) => {
      const key = e.key.toUpperCase();
      if (key === "F12") { e.preventDefault(); return; }
      if (e.ctrlKey && e.shiftKey && (key === "I" || key === "J" || key === "C")) { e.preventDefault(); return; }
      if (e.ctrlKey && key === "U") { e.preventDefault(); }
    };
    document.addEventListener("contextmenu", blockContextMenu);
    document.addEventListener("keydown", blockDevToolsKeys);
    return () => {
      document.removeEventListener("contextmenu", blockContextMenu);
      document.removeEventListener("keydown", blockDevToolsKeys);
    };
  }, [user]);

  const toggleCollapsed = () => {
    setCollapsed((c) => { localStorage.setItem("piips_collapsed", c ? "0" : "1"); return !c; });
  };

  if (otherTabOpen === null) {
    // Still running the ping/pong handshake - render nothing real yet, so
    // a genuine duplicate tab is never briefly shown the app underneath.
    return <div className="page"><div className="card">Loading…</div></div>;
  }

  if (otherTabOpen) {
    return (
      <div className="page">
        <div className="card" style={{ maxWidth: 480, margin: "80px auto", textAlign: "center" }}>
          <h3>PIIPS is already open</h3>
          <p className="hint">
            This app is already open in another tab or window. Close it there,
            or switch to it, then try again here.
          </p>
          <button className="btn btn-primary" onClick={() => setRetryTick((t) => t + 1)}>
            Try Again
          </button>
        </div>
      </div>
    );
  }

  if (dbConfigured === null) {
    return <div className="page"><div className="card">Loading…</div></div>;
  }

  if (!dbConfigured) {
    return <DatabaseConfig onSaved={() => setDbConfigured(true)} />;
  }

  if (!user) {
    return authView === "forgot"
      ? <ForgotPassword onDone={() => setAuthView("login")} />
      : <Login
          onSuccess={(u) => { localStorage.setItem("piips_user", JSON.stringify(u)); setUser(u); setPage("dashboard"); }}
          onForgot={() => setAuthView("forgot")}
          onDbError={() => setDbConfigured(false)}
        />;
  }

  const logout = async () => {
    // Tell the server first (it stamps the logout time and cancels the token).
    try { await logoutSession(); } catch { /* signing out anyway */ }
    localStorage.removeItem("piips_user"); setToken(""); setUser(null); setAuthView("login");
  };

  // A freshly-created account, or one that just went through Forgot
  // password, must set its own password before doing anything else.
  if (user.must_change_password) {
    return (
      <ChangePassword
        user={user}
        onLogout={logout}
        onDone={() => {
          const updated = { ...user, must_change_password: false };
          localStorage.setItem("piips_user", JSON.stringify(updated));
          setUser(updated);
        }}
      />
    );
  }

  const roleKey = (user.user_type || "").toLowerCase();
  const allowed = ["super admin", "developer"].includes(roleKey)
    ? MENU.map(([k]) => k)
    : (roleMenus[roleKey] || DEFAULT_ROLE_MENUS.user)
        // Every user sees the Scheduler; only Super Admin + Admin can change it
        // (Scheduler.jsx hides the buttons, app.py enforces it). The full-page
        // Cortex help chat is likewise shown to everyone, but only while it is on.
        .concat(["scheduler"], gptOn ? ["cortexchat"] : []);
  // Publish stages a build from the developer's own machine, so it is only
  // meaningful on the local dev URL (http://localhost:5000). It must never
  // show on the UAT (10.0.1.210:8080) or live (…:8010) servers - gate it on
  // the browser host, on top of the existing Super Admin-only visibility.
  const isLocalDev =
    ["localhost", "127.0.0.1"].includes(window.location.hostname) &&
    window.location.port === "5000";
  const menu = MENU.filter(([k]) => allowed.includes(k)
    && (!SUPER_ADMIN_ONLY_KEYS.includes(k) || roleKey === "super admin")
    && (k !== "publish" || isLocalDev));
  const activePage = menu.some(([k]) => k === page) ? page : menu[0][0];
  const Active = PAGES[activePage];
  const title = (MENU.find(([k]) => k === activePage) || [, "PIIPS"])[1];

  // group the menu items
  const groups = [];
  menu.forEach(([k, label, ico, grp]) => {
    let g = groups.find((x) => x.name === grp);
    if (!g) { g = { name: grp, items: [] }; groups.push(g); }
    g.items.push([k, label, ico]);
  });

  return (
    <div className="app">
      <nav className={`sidebar${collapsed ? " collapsed" : ""}`}>
        <div className="brand">
          <span className="brand-mark"><Logo size={34} /></span>
          <div className="brand-text">
            <div className="brand-name">PIIPS</div>
            <div className="brand-sub">
              Invoice Processing Suite
              {appVersion && (
                <span style={{ color: "#fbbf24", fontWeight: 700 }}> · v{appVersion}</span>
              )}
            </div>
          </div>
        </div>

        <div className="sidebar-menu">
        {groups.map((g) => (
          <div key={g.name}>
            <div className="nav-group-label">{g.name}</div>
            {g.items.map(([k, label, ico]) => (
              <div key={k}
                   title={k === "scheduler" && scheduledPct != null
                     ? `${label} - scheduled run ${fmtPct(scheduledPct)}% done` : label}
                   className={`nav-item${activePage === k ? " active" : ""}${
                     HIDDEN_MENU_KEYS.includes(k) ? " nav-item-hidden" : ""}${
                     k === "scheduler" && scheduledPct != null ? " nav-progress" : ""}`}
                   style={k === "scheduler" && scheduledPct != null ? { "--pct": `${scheduledPct}%` } : undefined}
                   onClick={() => setPage(k)}>
                <span className="ico"><MenuIcon k={k} fallback={ico} /></span><span className="nav-label">{label}</span>
              </div>
            ))}
          </div>
        ))}
        </div>

        <div className="sidebar-footer">
          <div className="user-chip">
            <div className="avatar">{(user.username || "?").slice(0, 1).toUpperCase()}</div>
            <div className="user-meta">
              <div className="user-name">{user.username}</div>
              <div className="user-role">{user.user_type}</div>
            </div>
          </div>
          <div className="nav-item" onClick={logout} title="Logout" style={{ color: "#fca5a5" }}>
            <span className="ico"><MenuIcon k="logout" fallback="⏻" /></span><span className="nav-label">Logout</span>
          </div>
        </div>
      </nav>

      <div className="main">
        <header className="topbar">
          <button className="toggle" onClick={toggleCollapsed} title={collapsed ? "Expand menu" : "Collapse menu"}>☰</button>
          <h1>{title}</h1>
          <div style={{ flex: 1 }} />
          <HeaderProgress user={user} onScheduledChange={setScheduledPct} />
          <AnnouncementBell />
          <label className="theme-select" title="Theme">
            <span className="ico">🎨</span>
            <select value={theme} onChange={(e) => setTheme(e.target.value)}>
              <option value="standard">Standard</option>
              <option value="light">Light</option>
              <option value="dark">Dark</option>
              <option value="oceanblue">Ocean Blue</option>
            </select>
          </label>
        </header>
        <div className="content" style={{ flex: 1 }}>
          {Active ? <Active user={user} onRoleMenusSaved={refreshRoleMenus} /> : null}
        </div>
        {/* stays at the bottom of the screen while the page scrolls */}
        <div className="hint app-footer" style={{ textAlign: "center", padding: "10px 28px",
                                        borderTop: "1px solid var(--border)", whiteSpace: "nowrap" }}>
          © 2026 Precision Techserve Madras Pvt. Ltd. All Rights Reserved. —
          Precision Intelligent Invoice Processing Suite (PIIPS){appVersion ? ` v${appVersion}` : ""}
        </div>
      </div>
      <GptChat admin={["super admin", "developer"].includes(roleKey)} />
    </div>
  );
}
