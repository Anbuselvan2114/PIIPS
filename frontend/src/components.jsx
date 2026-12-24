import { Fragment, useEffect, useId, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { invoicePdfUrl, getActiveAnnouncements, announcementImageUrl, getActiveJobs } from "./api";

// PIIPS logo — a monogram "P" (source: assets/logo/PIIPS-logo.svg) on an indigo-to-
// magenta gradient badge; the P's counter doubles as a precision-target dot,
// with three ledger-line notches at the base. Gradient ids are suffixed with
// useId() so multiple <Logo> instances on one page (e.g. collapsed + full
// sidebar) never collide.
export function Logo({ size = 40 }) {
  const uid = useId();
  const bg = `piips-bg-${uid}`;
  const mark = `piips-mark-${uid}`;
  return (
    <svg width={size} height={size} viewBox="0 0 512 512"
         xmlns="http://www.w3.org/2000/svg" role="img" aria-label="PIIPS">
      <defs>
        <linearGradient id={bg} x1="0" y1="0" x2="512" y2="512" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#1e1b4b" /><stop offset="0.55" stopColor="#5b21b6" />
          <stop offset="1" stopColor="#c026d3" />
        </linearGradient>
        <linearGradient id={mark} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fde68a" /><stop offset="1" stopColor="#f59e0b" />
        </linearGradient>
      </defs>
      <rect x="16" y="16" width="480" height="480" rx="112" fill={`url(#${bg})`} />
      <rect x="16" y="16" width="480" height="480" rx="112" fill="none" stroke="#ffffff" strokeOpacity="0.10" strokeWidth="2" />
      <g fill={`url(#${mark})`}>
        <rect x="176" y="132" width="56" height="248" rx="20" />
        <path fillRule="evenodd" d="M216 132 H288 A76 76 0 0 1 288 284 H216 V132 Z
              M232 176 V240 H288 A32 32 0 0 0 288 176 H232 Z" />
      </g>
      <circle cx="260" cy="208" r="9" fill="#1e1b4b" />
      <g fill="#ffffff" fillOpacity="0.85">
        <rect x="176" y="330" width="34" height="10" rx="5" />
        <rect x="176" y="350" width="50" height="10" rx="5" />
        <rect x="176" y="370" width="42" height="10" rx="5" />
      </g>
    </svg>
  );
}

// Plain stroke-based eye / eye-slash glyphs - a crisp, theme-colored SVG
// renders identically everywhere, unlike an emoji (👁️/🙈), which varies
// wildly in size/style across OS emoji sets and looked out of place next
// to the rest of the UI's clean line icons.
function _EyeIcon({ off }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
         strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7-11-7-11-7Z" />
      <circle cx="12" cy="12" r="3" />
      {off && <line x1="2" y1="2" x2="22" y2="22" />}
    </svg>
  );
}

// Password field with a show/hide toggle ("eye" button) - drop-in
// replacement for a bare <input type="password">. `icon` is optional (a
// leading glyph like Login.jsx's 🔒); omitted, it's just the input + toggle.
export function PasswordInput({
  value, onChange, placeholder, icon, onPaste, autoComplete, autoFocus, disabled,
}) {
  const [show, setShow] = useState(false);
  return (
    <div className="input-group">
      {icon && <span className="ico">{icon}</span>}
      <input type={show ? "text" : "password"} value={value} onChange={onChange}
             placeholder={placeholder} onPaste={onPaste} autoComplete={autoComplete}
             autoFocus={autoFocus} disabled={disabled} />
      <button type="button" onClick={() => setShow((s) => !s)} disabled={disabled}
              aria-label={show ? "Hide password" : "Show password"}
              title={show ? "Hide password" : "Show password"}
              style={{ background: "none", border: "none", cursor: disabled ? "not-allowed" : "pointer",
                       padding: 0, display: "flex", alignItems: "center", color: "var(--muted)",
                       flex: "0 0 auto" }}>
        <_EyeIcon off={show} />
      </button>
    </div>
  );
}

// Type-and-search <select> replacement: an input that filters `options`
// (an array of strings) as you type, with a click/keyboard-navigable
// dropdown below it. Stays a PICKER, not free text - blurring without
// landing on an exact option reverts the text to `value`, so the parent
// only ever sees one of `options` (or "") through onChange, same
// contract a plain <select> has. Built for File Explorer's Template
// dropdown (which can grow to many entries a native <select> makes
// tedious to scan) but generic enough for any string-option picker.
export function SearchableSelect({ value, onChange, options, placeholder = "Search…", disabled, emptyLabel,
                                    groupBy, renderGroupHeader }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState(value || "");
  const [activeIdx, setActiveIdx] = useState(-1);
  const blurTimer = useRef(null);

  // Reflect an externally-changed `value` into the displayed text, but
  // never fight the user while they're actively typing/filtering.
  useEffect(() => { if (!open) setQuery(value || ""); }, [value, open]);
  useEffect(() => () => clearTimeout(blurTimer.current), []);

  const q = query.trim().toLowerCase();
  const filtered = useMemo(() => {
    const base = options.filter((o) => !q || o.toLowerCase().includes(q));
    if (!groupBy) return base;
    // Stable-sort by group so same-group entries cluster together while
    // keeping each group's own original relative order.
    return base
      .map((o, i) => ({ o, i, g: groupBy(o) }))
      .sort((a, b) => (a.g === b.g ? a.i - b.i : String(a.g).localeCompare(String(b.g))))
      .map((x) => x.o);
  }, [options, q, groupBy]);

  const commit = (v) => { onChange(v); setQuery(v); setOpen(false); setActiveIdx(-1); };
  const revert = () => { setQuery(value || ""); setOpen(false); setActiveIdx(-1); };

  return (
    <div style={{ position: "relative" }}>
      <input
        className="input"
        value={query}
        placeholder={placeholder}
        disabled={disabled}
        onFocus={() => { setQuery(value || ""); setOpen(true); setActiveIdx(-1); }}
        onChange={(e) => { setQuery(e.target.value); setOpen(true); setActiveIdx(-1); }}
        onBlur={() => {
          // Delayed so a suggestion's onMouseDown (which fires first)
          // still registers before this closes/reverts the field.
          blurTimer.current = setTimeout(revert, 150);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") { revert(); e.currentTarget.blur(); }
          else if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActiveIdx((i) => Math.min(i + 1, filtered.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setActiveIdx((i) => Math.max(i - 1, 0)); }
          else if (e.key === "Enter") { e.preventDefault(); if (activeIdx >= 0 && filtered[activeIdx]) commit(filtered[activeIdx]); }
        }} />
      {open && filtered.length > 0 && (
        <div style={{
          position: "absolute", top: "100%", left: 0, right: 0, zIndex: 50,
          background: "var(--surface)", border: "1px solid var(--border)",
          borderRadius: "var(--radius-sm)", marginTop: 2, maxHeight: 320,
          overflowY: "auto", boxShadow: "0 8px 24px rgba(0,0,0,.12)",
        }}>
          {filtered.map((o, i) => {
            const g = groupBy ? groupBy(o) : null;
            const showHeader = groupBy && (i === 0 || g !== groupBy(filtered[i - 1]));
            return (
              <div key={o}>
                {showHeader && (
                  <div className="searchable-select-group-header">
                    {renderGroupHeader ? renderGroupHeader(g) : g}
                  </div>
                )}
                <div onMouseDown={() => commit(o)}
                     onMouseEnter={() => setActiveIdx(i)}
                     className={`searchable-select-option${i === activeIdx ? " active" : ""}`}>
                  {o}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {open && filtered.length === 0 && emptyLabel && (
        <div style={{
          position: "absolute", top: "100%", left: 0, right: 0, zIndex: 50,
          background: "var(--surface)", border: "1px solid var(--border)",
          borderRadius: "var(--radius-sm)", marginTop: 2, boxShadow: "0 8px 24px rgba(0,0,0,.12)",
        }}>
          <div className="searchable-select-option" style={{ color: "var(--muted)", cursor: "default" }}>
            {emptyLabel}
          </div>
        </div>
      )}
    </div>
  );
}

// Generic table: search box, click-to-sort headers, 10-row pagination.
// columns: [{ key, label, render?(row), sortable? }]
// defaultSortKey/defaultSortDir: sort applied up front (shown pre-sorted,
// with the header's arrow already lit) instead of leaving it unsorted
// until the user clicks a header - use when the rows' own incoming order
// isn't a reliable enough guarantee on its own for the caller's intent.
export function DataTable({ columns, rows, searchKeys, pageSize = 10,
                            pageSizeOptions, empty, actions,
                            defaultSortKey = null, defaultSortDir = "asc",
                            rowStyle, groupBy, renderGroupHeader, hideSearch,
                            hidePaging }) {
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState(defaultSortKey);
  const [sortDir, setSortDir] = useState(defaultSortDir);
  const [page, setPage] = useState(0);
  // When pageSizeOptions is given, the user can change rows-per-page (incl.
  // "All"); otherwise the fixed `pageSize` prop is used.
  const [size, setSize] = useState(pageSize);
  const effectiveSize = (hidePaging || size === "all") ? Math.max(rows.length, 1) : size;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return rows;
    const keys = searchKeys || columns.map((c) => c.key);
    return rows.filter((row) =>
      keys.some((k) => String(row[k] ?? "").toLowerCase().includes(q))
    );
  }, [rows, query, searchKeys, columns]);

  const sorted = useMemo(() => {
    if (!sortKey) return filtered;
    const arr = [...filtered];
    arr.sort((a, b) => {
      const av = a[sortKey], bv = b[sortKey];
      const an = Number(av), bn = Number(bv);
      let cmp;
      if (!isNaN(an) && !isNaN(bn) && av !== "" && bv !== "") cmp = an - bn;
      else cmp = String(av ?? "").localeCompare(String(bv ?? ""));
      return sortDir === "asc" ? cmp : -cmp;
    });
    return arr;
  }, [filtered, sortKey, sortDir]);

  const pageCount = Math.max(1, Math.ceil(sorted.length / effectiveSize));
  const cur = Math.min(page, pageCount - 1);
  const view = sorted.slice(cur * effectiveSize, cur * effectiveSize + effectiveSize);

  const toggleSort = (key) => {
    if (sortKey === key) setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    else { setSortKey(key); setSortDir("asc"); }
  };

  // Reset to page 1 on a new search or page-size change - NOT on every
  // `rows` prop change. A caller typically rebuilds that array fresh on
  // every render (e.g. Dashboard's batchRows = batches.map(...)), so an
  // unrelated re-render elsewhere on the page (typing into a Doc No./
  // Entry No. input, say) was giving `rows` a new reference each
  // keystroke and silently bouncing the table back to page 1 even though
  // nothing about its own data changed. If the row count genuinely
  // shrinks out from under the current page, `cur` below already clamps
  // to the last valid page instead of crashing - no separate reset needed.
  useEffect(() => { setPage(0); }, [query, size]);

  const searchRow = (hideSearch && !actions) ? null : (
    <div style={{ marginBottom: 10, display: "flex", alignItems: "center", gap: 8 }}>
      {!hideSearch && (
        <input className="input" placeholder="Search…" value={query}
               onChange={(e) => setQuery(e.target.value)} style={{ maxWidth: 260 }} />
      )}
      {actions}
    </div>
  );

  if (!rows.length) {
    return (
      <div>
        {!hideSearch && actions && searchRow}
        <div className="empty">{empty || "No rows."}</div>
      </div>
    );
  }

  return (
    <div>
      {searchRow}
      <div className="table-wrap">
        <table className="tbl">
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c.key}
                    onClick={c.sortable === false ? undefined : () => toggleSort(c.key)}
                    style={{ cursor: c.sortable === false ? "default" : "pointer", userSelect: "none" }}>
                  {c.label}{sortKey === c.key ? (sortDir === "asc" ? " ▲" : " ▼") : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {view.map((row, i) => {
              // A visible banner row whenever the group key changes from the
              // row before it - only meaningful when same-group rows are
              // actually adjacent (the caller sorts by that same key, e.g.
              // defaultSortKey matching groupBy - see PartDescriptionUpdate),
              // otherwise this still degrades gracefully into one banner per
              // occurrence rather than crashing or hiding rows.
              const groupKey = groupBy ? groupBy(row) : null;
              const prevGroupKey = groupBy && i > 0 ? groupBy(view[i - 1]) : undefined;
              const showGroupHeader = groupBy && groupKey !== prevGroupKey;
              return (
                <Fragment key={row._key ?? i}>
                  {showGroupHeader && renderGroupHeader && (
                    <tr className="tbl-group-header">
                      <td colSpan={columns.length}>{renderGroupHeader(groupKey, row)}</td>
                    </tr>
                  )}
                  <tr style={rowStyle ? rowStyle(row) : undefined}>
                    {columns.map((c) => (
                      <td key={c.key}>{c.render ? c.render(row) : (row[c.key] ?? "—")}</td>
                    ))}
                  </tr>
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 12, marginTop: 10 }}>
        <span className="muted" style={{ fontSize: 13 }}>
          {sorted.length} row{sorted.length === 1 ? "" : "s"}
          {query ? ` (filtered from ${rows.length})` : ""}
        </span>
        {pageSizeOptions && (
          <label className="muted" style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 6 }}>
            Rows
            <select className="input" style={{ width: "auto", padding: "2px 6px" }}
                    value={size}
                    onChange={(e) => setSize(e.target.value === "all" ? "all" : Number(e.target.value))}>
              {pageSizeOptions.map((o) => (
                <option key={o} value={o}>{o === "all" ? "All" : o}</option>
              ))}
            </select>
          </label>
        )}
        <div style={{ flex: 1 }} />
        {!hidePaging && (
          <>
            <button className="btn btn-subtle btn-sm" disabled={cur <= 0}
                    onClick={() => setPage(cur - 1)}>‹ Prev</button>
            <span className="muted" style={{ fontSize: 13 }}>Page {cur + 1} / {pageCount}</span>
            <button className="btn btn-subtle btn-sm" disabled={cur >= pageCount - 1}
                    onClick={() => setPage(cur + 1)}>Next ›</button>
          </>
        )}
      </div>
    </div>
  );
}

// A progress bar split into one piece per step: every file is a piece, and
// (process runs) a final extra piece is the Service First sync + save - so a
// 100-file run shows 101 pieces and only fills the last one when the run is
// really complete. `done` pieces are filled left to right; with files being
// extracted in parallel the fill advances as each one finishes. The last
// piece pulses while its step is running.
// ONE bar for the whole run, split into pieces: a first piece for "Sorting &
// preparing files" (scanning, sorting original/scanned/photo, loading invoices
// and templates, starting workers), one piece per file, and a last piece for
// the Service First sync / save. Every piece is a small 0-100% bar of its own
// and they all look the same; the first and last just get a wider slot on a
// long run so their progress is visible next to hundreds of 1-2 px file pieces.
const EDGE_SHARE = 0.05;                       // each end piece's share of a long bar
export const isPreparing = (job) => (job?.stage || "").startsWith("Preparing");

// Templates this user ticked in the Dashboard's template dropdown (kept in
// this browser by Dashboard.jsx under the same key); [] = none ticked.
export function dashboardTemplateChoice(user) {
  try {
    const keys = JSON.parse(localStorage.getItem(`piips.dashboard.templates.${user?.user_id || ""}`) || "[]");
    return Array.isArray(keys) ? keys : [];
  } catch { return []; }
}

// A percentage with up to 2 decimals: 14.27, 2.5, 100.
export function fmtPct(value) {
  return String(Math.round((Number(value) || 0) * 100) / 100);
}

// Elapsed run time: "45s", "3m 07s", "1h 02m 05s".
export function fmtElapsed(seconds) {
  const t = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  const two = (n) => String(n).padStart(2, "0");
  if (h) return `${h}h ${two(m)}m ${two(s)}s`;
  if (m) return `${m}m ${two(s)}s`;
  return `${s}s`;
}

export function runPercent(job) {
  const segs = job?.segments || [];
  if (segs.length < 3) return job?.percent ?? 0;
  const mid = segs.slice(1, -1);
  const w = segs.length > 22 ? EDGE_SHARE : 1 / segs.length;
  const avg = mid.reduce((s, v) => s + v, 0) / mid.length;
  const pct = Math.round((w * segs[0] + (1 - 2 * w) * avg + w * segs[segs.length - 1]) * 100) / 100;
  return job?.status === "completed" ? 100 : Math.min(pct, 99);
}

// Soft, natural tones along one smooth path (sage green -> teal -> blue ->
// slate -> muted violet -> dusty rose): the templates of a run are spread
// evenly along it, so each colour flows gently into the next instead of
// contrasting with it.
const TEMPLATE_PATH = [[110, 159, 134], [94, 158, 158], [91, 141, 184], [112, 128, 184], [140, 120, 170], [168, 118, 140]];
export function templateColour(i, count) {
  if (!count || count < 2) return undefined;
  const t = (i / (count - 1)) * (TEMPLATE_PATH.length - 1) * Math.min(1, (count - 1) / 5);
  const k = Math.min(Math.floor(t), TEMPLATE_PATH.length - 2);
  const f = t - k;
  const [a, b] = [TEMPLATE_PATH[k], TEMPLATE_PATH[k + 1]];
  return `rgb(${a.map((v, j) => Math.round(v + (b[j] - v) * f)).join(",")})`;
}

export function RunBar({ job }) {
  const segs = job?.segments || [];
  const n = segs.length;
  return (
    <div className="run-bars">
      {n >= 3
        ? <SegmentedProgress total={n} done={job.processed} segments={segs}
                             kinds={job.segment_kinds} syncStep
                             templates={job.templates} segmentTemplates={job.segment_templates} />
        : <SegmentedProgress total={1} done={0} segments={[segs[0] ?? 0]} syncStep={false} />}
      {n >= 3 && (job.templates || []).length > 1 && (
        <div className="hint" style={{ display: "flex", flexWrap: "wrap", gap: "4px 14px", marginTop: 6 }}>
          {job.templates.map((t, i) => (
            <span key={t} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: 2, background: templateColour(i, job.templates.length) }} />
              {t.replace(/\\/g, " / ")}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// One small bar per piece: 0..100% each. Files extracted in parallel fill side
// by side; the whole bar fills left to right. Pieces all look identical.
export function SegmentedProgress({ total, done, segments, kinds, syncStep = false, failed = false,
                                   templates, segmentTemplates }) {
  const n = Math.max(0, total || 0);
  if (!n) return <div className="progress"><div className="progress-bar" style={{ width: "0%" }} /></div>;
  const pct = (i) => (segments && segments.length === n ? segments[i] : 0);
  const cells = [];
  for (let i = 0; i < n; i++) {
    const p = Math.max(0, Math.min(100, pct(i)));
    const kindName = kinds && kinds.length === n ? ["original PDF", "scanned", "photographed"][kinds[i]] : "";
    const tIndex = segmentTemplates && segmentTemplates.length === n ? segmentTemplates[i] : null;
    const tName = tIndex != null && templates ? (templates[tIndex] || "").replace(/\\/g, " / ") : "";
    // A colour per template only when the run has more than one.
    const colour = !failed && tIndex != null && templates ? templateColour(tIndex, templates.length) : undefined;
    const what = !syncStep ? "Sorting & preparing files"
      : i === 0 ? "Sorting & preparing files"
      : i === n - 1 ? "Service First sync & save"
      : `File ${i} of ${n - 2}${kindName ? ` (${kindName})` : ""}${tName ? ` · ${tName}` : ""}`;
    cells.push(
      <span key={i} className="seg" title={`${what} — ${p}%`}>
        <span className={`seg-fill${failed ? " seg-failed" : ""}`}
              style={{ width: `${p}%`, ...(colour ? { background: colour } : {}) }} />
      </span>
    );
  }
  const edge = syncStep && n > 22 ? `${EDGE_SHARE * 100}% ` : "";
  const cols = edge
    ? `${edge}repeat(${n - 2}, minmax(0, 1fr)) ${edge.trim()}`
    : `repeat(${n}, minmax(0, 1fr))`;
  const gap = n > 250 ? 0 : n > 110 ? 1 : 2;
  return (
    <div className={`seg-progress${n > 250 ? " seg-dense" : ""}`}
         style={{ gridTemplateColumns: cols, gap }}
         role="progressbar" aria-valuemin={0} aria-valuemax={100}>
      {cells}
    </div>
  );
}


// Processing progress in the top bar, on every screen - no panel of its
// own. A slim light strip along the bottom edge of the bar fills as the run
// goes (each template in its own soft colour, with a gentle moving glow),
// and a small label says how far it is. Each user sees their own run; a
// Super Admin sees every user's (one strip each).
export function HeaderProgress({ user, onScheduledChange }) {
  const [jobs, setJobs] = useState([]);
  // Tell the app shell how far a scheduled run has got (null = none going),
  // so the Scheduler menu button can fill like a progress bar.
  const sched = jobs.find((j) => j.scheduled);
  const scheduledPct = sched ? Math.max(0, Math.min(100, Number(runPercent(sched)) || 0)) : null;
  useEffect(() => { onScheduledChange?.(scheduledPct); }, [scheduledPct, onScheduledChange]);
  useEffect(() => {
    let stop = false;
    let timer = null;
    const tick = async () => {
      let next = null;
      try {
        const r = await getActiveJobs(user?.user_id);
        next = (r.jobs || []).filter((j) => j.status === "running" || j.status === "pending");
      } catch { /* server briefly unreachable - keep the last view */ next = undefined; }
      if (stop) return;
      if (next !== undefined) setJobs(next);
      timer = setTimeout(tick, next && next.length ? 1000 : 3000);
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [user?.user_id]);
  // A scheduled run shows only on the Scheduler menu button, not in the top bar.
  const shown = jobs.filter((j) => !j.scheduled);
  if (!shown.length) return null;
  const label = (job) => {
    const files = job.file_total ?? job.total;
    const mine = job.started_by === user?.user_id;
    const who = job.scheduled ? "Scheduled run" : mine ? "Processing" : (job.started_by_name || "Processing");
    // Files finished, and files being read right now: the percent counts the
    // part-read files too, so "0 done" can sit beside 21%.
    const segs = job.segments || [];
    const reading = segs.length >= 3 ? segs.slice(1, -1).filter((v) => v > 0 && v < 100).length : 0;
    const count = files && !isPreparing(job)
      ? ` · ${Math.min(job.processed, files)} of ${files} done${reading ? `, ${reading} reading` : ""}` : "";
    // The page each file being read is on, just before the percent:
    // "file 780: page 2 of 22" (first 3 files, then "+N more").
    const rp = isPreparing(job) ? [] : (job.reading_pages || []);
    const pages = rp.length
      ? ` · ${rp.slice(0, 3).map((r) => `${files > 1 ? `file ${r.file_no}: ` : ""}page ${r.page} of ${r.pages}`).join(", ")}`
        + (rp.length > 3 ? ` +${rp.length - 3} more` : "")
      : "";
    const elapsed = job.elapsed_seconds != null ? ` · ${fmtElapsed(job.elapsed_seconds)}` : "";
    return `${who}${count}${pages} · ${fmtPct(runPercent(job))}%${elapsed}`;
  };
  return (
    <>
      <div className="header-progress-labels">
        {shown.map((job) => (
          <span key={job.job_id} className="header-progress-label"
                title={`${job.started_by_name ? `Started by ${job.started_by_name} · ` : ""}${job.stage || "working"}`}>
            <span className="header-progress-dot" />{label(job)}
            {(job.taken_by_others || []).length > 0 && (() => {
              const note = job.taken_by_others.map((t) =>
                `${(t.template || "Other").replace(/\\/g, " / ")}: ${t.count} file${t.count === 1 ? " is" : "s are"} being read by ${t.by}`).join("; ");
              return <span className="header-progress-note" title={note}>({note})</span>;
            })()}
          </span>
        ))}
      </div>
      <div className="header-progress-strips">
        {shown.map((job) => {
          // One continuous strip: the run's overall progress, shading
          // smoothly through its templates' colours.
          const count = (job.templates || []).length;
          const colours = count > 1 ? job.templates.map((_t, i) => templateColour(i, count)) : [];
          const pct = Math.max(0, Math.min(100, runPercent(job)));
          return (
            <div key={job.job_id} className="header-progress-strip">
              <span className="header-progress-fill"
                    style={{ width: `${pct}%`,
                             ...(colours.length ? { "--glow": colours[0],
                                                     "--strip": `linear-gradient(90deg, ${colours.join(", ")})` } : {}) }} />
            </div>
          );
        })}
      </div>
    </>
  );
}


export function Modal({ title, onClose, children, width = 1000 }) {
  return (
    <div onClick={onClose}
         style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,.5)", zIndex: 1000,
                  display: "flex", alignItems: "flex-start", justifyContent: "center",
                  padding: "48px 16px", overflow: "auto" }}>
      <div onClick={(e) => e.stopPropagation()} className="card"
           style={{ width: `min(${width}px, 100%)`, maxWidth: width, margin: 0 }}>
        <div className="card-title-row">
          <h3>{title}</h3>
          <div style={{ flex: 1 }} />
          <button className="btn btn-subtle btn-sm" onClick={onClose}>✕ Close</button>
        </div>
        {children}
      </div>
    </div>
  );
}

// PDF/image viewer pop-up (opened by clicking an invoice number).
export function PdfModal({ file, page, pageEnd, onClose }) {
  // A vendor can print more than one invoice in a single PDF (e.g. 2
  // invoices, 1 per page, all sharing one uploaded file), or one invoice
  // can itself span several pages - every row for the SAME file_name
  // otherwise looks identical, so without a page (range) the viewer would
  // always open at page 1 (and a save/download from it would include
  // every page, or miss the invoice's own later pages) regardless of
  // which invoice's row was actually clicked. Passing `page`/`pageEnd`
  // through to invoicePdfUrl has the backend extract and serve just that
  // page range instead of the whole file (see app.py's invoice_pdf) - so
  // both viewing and downloading are already scoped to the right
  // invoice, no client-side page-jump needed.
  const url = invoicePdfUrl(file, page, pageEnd);
  // Check the file is there before showing it, so a deleted/moved PDF gets
  // a proper message instead of the server's raw {"detail": ...} text.
  const [state, setState] = useState("checking");      // checking | ok | missing | error
  useEffect(() => {
    const ctrl = new AbortController();
    setState("checking");
    fetch(url, { signal: ctrl.signal })
      .then((r) => { setState(r.ok ? "ok" : r.status === 404 ? "missing" : "error"); ctrl.abort(); })
      .catch((e) => { if (e.name !== "AbortError") setState("error"); });
    return () => ctrl.abort();
  }, [url]);
  return (
    <Modal title={file} onClose={onClose} width={1100}>
      <div style={{ height: "75vh" }}>
        {state === "ok" ? (
          <iframe title={file} src={url}
                  style={{ width: "100%", height: "100%", border: "none", borderRadius: 8 }} />
        ) : state === "checking" ? (
          <div className="empty" style={{ paddingTop: 80 }}>Opening the PDF…</div>
        ) : (
          <div style={{ height: "100%", display: "flex", alignItems: "center", justifyContent: "center" }}>
            <div className="card" style={{ maxWidth: 470, textAlign: "center", margin: 0 }}>
              <div style={{ fontSize: 36, lineHeight: 1, marginBottom: 8 }}>{state === "missing" ? "📄" : "⚠️"}</div>
              <h3 style={{ margin: "0 0 8px" }}>
                {state === "missing" ? "This PDF is no longer available" : "The PDF could not be opened"}
              </h3>
              <div className="mono" style={{ fontSize: 12.5, background: "var(--surface-2, #f1f5f9)", padding: "3px 8px",
                                             borderRadius: 6, display: "inline-block", margin: "2px 0 10px",
                                             wordBreak: "break-all" }}>{file}</div>
              {state === "missing" ? (
                <>
                  <p className="muted" style={{ margin: "4px 0" }}>
                    The file has been deleted or moved out of the PIIPS folders, so it cannot be shown.
                    The invoice details saved in PIIPS are not affected.
                  </p>
                  <p className="muted" style={{ margin: "4px 0" }}>
                    To view it again, ask your administrator to put the file back, or upload the PDF again.
                  </p>
                </>
              ) : (
                <p className="muted" style={{ margin: "4px 0" }}>
                  PIIPS could not reach the file just now. Please try again in a moment.
                </p>
              )}
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}

// The dialog UI behind confirmDialog() below - a small themed card, not the
// browser's native confirm() box.
function ConfirmDialog({ message, confirmLabel, cancelLabel, danger, onResolve }) {
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onResolve(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onResolve]);

  return (
    <div onClick={() => onResolve(false)}
         style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,.55)", zIndex: 2000,
                  display: "flex", alignItems: "center", justifyContent: "center",
                  padding: 16, animation: "piips-fade-in .15s ease-out" }}>
      <div onClick={(e) => e.stopPropagation()} className="card"
           style={{ width: "min(380px, 100%)", margin: 0, textAlign: "center",
                    animation: "piips-pop-in .15s ease-out" }}>
        <div style={{ fontSize: 34, lineHeight: 1, marginBottom: 4 }}>
          {danger ? "⚠️" : "❓"}
        </div>
        <div style={{ color: "var(--text)", fontSize: 15, lineHeight: 1.5, margin: "10px 0 18px" }}>
          {String(message).split("\n").map((line, i) => <div key={i}>{line}</div>)}
        </div>
        <div style={{ display: "flex", gap: 10, justifyContent: "center" }}>
          <button className="btn btn-subtle" onClick={() => onResolve(false)} autoFocus>
            {cancelLabel}
          </button>
          <button className={`btn ${danger ? "btn-danger" : "btn-primary"}`} onClick={() => onResolve(true)}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

// Promise-based replacement for window.confirm(message) - same call shape
// (await it, treat the result as a boolean) but renders the app's own
// themed dialog instead of the browser's native box. Mounts itself into a
// throwaway DOM node and cleans up after resolving.
// Sample: if (!(await confirmDialog("Delete this template?"))) return;
export function confirmDialog(message, { confirmLabel = "Confirm", cancelLabel = "Cancel", danger = false } = {}) {
  return new Promise((resolve) => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    const cleanup = (result) => {
      root.unmount();
      host.remove();
      resolve(result);
    };
    root.render(
      <ConfirmDialog message={message} confirmLabel={confirmLabel} cancelLabel={cancelLabel}
                     danger={danger} onResolve={cleanup} />
    );
  });
}

const READ_KEY = "piips_read_announcements";

function loadRead() {
  try { return new Set(JSON.parse(localStorage.getItem(READ_KEY)) || []); }
  catch { return new Set(); }
}

// Dispatched by Announcement.jsx right after a successful publish/stop, so
// the Super Admin who just acted sees the bell update immediately instead
// of waiting out the poll interval below.
export const ANNOUNCEMENT_CHANGED_EVENT = "piips:announcements-changed";

// Bell icon (topbar, next to the theme dropdown) - every logged-in user
// gets a red dot when a new site-wide announcement (Super Admin >
// Announcement) is active. Clicking it opens a pop-up with the content;
// it never disturbs the page layout the way an inline banner would.
// Announcements stay visible in the pop-up (re-openable) until their end
// date/time passes or a Super Admin stops them - the dot just tracks
// whether THIS browser has opened the bell since the announcement went up.
// There's no push/realtime channel, so a short poll is what makes it show
// up for everyone ELSE without them refreshing.
export function AnnouncementBell() {
  const [items, setItems] = useState([]);
  const [read, setRead] = useState(loadRead);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const load = () => getActiveAnnouncements().then((r) => setItems(r.announcements || [])).catch(() => {});
    load();
    const id = setInterval(load, 15_000);
    window.addEventListener(ANNOUNCEMENT_CHANGED_EVENT, load);
    return () => {
      clearInterval(id);
      window.removeEventListener(ANNOUNCEMENT_CHANGED_EVENT, load);
    };
  }, []);

  const unread = items.filter((a) => !read.has(a.Id));

  const openPopup = () => {
    setOpen(true);
    const next = new Set(read);
    items.forEach((a) => next.add(a.Id));
    setRead(next);
    localStorage.setItem(READ_KEY, JSON.stringify([...next]));
  };

  return (
    <>
      <button onClick={openPopup} title="Announcements"
              style={{ position: "relative", background: "none", border: "none", cursor: "pointer",
                       fontSize: 19, lineHeight: 1, padding: 6, color: "var(--text)" }}>
        <span style={{
          display: "inline-block", transformOrigin: "50% 0%",
          animation: unread.length > 0 ? "piips-bell-ring 2.4s ease-in-out infinite" : "none",
        }}>
          🔔
        </span>
        {unread.length > 0 && (
          <span style={{
            position: "absolute", top: 0, right: 0, minWidth: 15, height: 15, padding: "0 3px",
            borderRadius: 8, background: "var(--danger)", border: "2px solid var(--surface)",
            color: "#fff", fontSize: 10, fontWeight: 700, lineHeight: "11px", textAlign: "center",
            animation: "piips-badge-pulse 1.6s ease-in-out infinite",
          }}>
            {unread.length > 9 ? "9+" : unread.length}
          </span>
        )}
      </button>

      {open && (
        <Modal title="📣 Announcements" onClose={() => setOpen(false)} width={520}>
          {items.length === 0 ? (
            <div className="empty">No active announcements.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              {items.map((a) => (
                <div key={a.Id} style={{ borderLeft: "4px solid #7c3aed", paddingLeft: 14 }}>
                  <div style={{ fontWeight: 700 }}>{a.Title}</div>
                  {a.BodyText && (
                    <div style={{ color: "var(--muted)", fontSize: 13.5, whiteSpace: "pre-wrap", marginTop: 4 }}>
                      {a.BodyText}
                    </div>
                  )}
                  {a.ImagePath && (
                    <img src={announcementImageUrl(a.ImagePath)} alt=""
                         style={{ maxWidth: "100%", maxHeight: 260, marginTop: 8, borderRadius: 8, display: "block" }} />
                  )}
                  {a.VideoUrl && (
                    <div style={{ marginTop: 8 }}>
                      <a href={a.VideoUrl} target="_blank" rel="noreferrer" className="btn-link">▶ Watch video</a>
                    </div>
                  )}
                  <div className="hint" style={{ marginTop: 6 }}>Until {a.EndDateTime}</div>
                </div>
              ))}
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
