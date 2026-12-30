import { useState, useRef, useEffect } from "react";
import { askGpt, gptConfig, newGptChat, refreshGptChat, gptPictureUrl } from "./api";

// Shared Cortex chat core, styled after the Cortex download bundle's index.html.
// Two screens: "Chat", and a "Details" drawer that shows the latest answer's PICTURE,
// a CHART (graph) and a short + long SUMMARY, plus related-topic chips - the same idea
// as the Cortex app's right-side drawer. Used two ways:
//   variant="panel"  -> inside the round pop-up button at the bottom of every screen
//   variant="page"   -> the full-page "Cortex" menu screen (left rail + main area)
// The PIIPS server forwards each question to Cortex with the access key (never in the browser).

const CHAT_KEY = "piips_gpt_chat";
const LOG_KEY = "piips_gpt_log";
const newId = () => Math.random().toString(36).slice(2, 12);
const SUGGEST = ["How to use PIIPS", "How do I upload invoices", "What is 15% of 200", "1+1"];
const COMMON = [
  "How to use PIIPS", "How do I upload invoices", "How do I load an invoice", "How do I train a format",
  "How do I add a buyer order number", "How do I reprocess an invoice", "What does UNSUPPORTED mean",
  "What does READY TO LOAD mean", "List invoices by status", "How many invoices are ready to load",
  "Total amount of invoices this month", "Highest invoice", "Total by vendor",
  "What is 15% of 200", "What is 18% GST on 1000", "How do I change my password",
];

function load(key, fallback) {
  try { const v = sessionStorage.getItem(key); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
}

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
const COLORS = ["#4f8cff", "#30c08a", "#e0a106", "#e2585e", "#9b7bff", "#36b3c2", "#d98b43", "#7aa0c4"];
const colOf = (i) => COLORS[i % COLORS.length];
const fmtNum = (v) => { v = +v || 0; return Math.abs(v) >= 1000 ? v.toLocaleString() : String(v); };

// Compact chart -> SVG string (the "graph" in the drawer). Supports bar / grouped bar / line / pie.
function chartSVG(c) {
  if (!c || !c.labels || !c.series) return "";
  const labels = c.labels;
  const series = Array.isArray(c.series) ? c.series : [{ name: "", values: c.series }];
  const title = c.title ? `<div style="font-size:13px;margin-bottom:4px">${esc(c.title)}</div>` : "";
  if (c.type === "pie") {
    const vals = (series[0].values || []).map((v) => +v || 0), total = vals.reduce((a, b) => a + b, 0) || 1;
    const cx = 90, cy = 90, R = 70; let acc = -Math.PI / 2, paths = "";
    vals.forEach((v, i) => {
      const a0 = acc, a1 = acc + (v / total) * 2 * Math.PI; acc = a1;
      const big = (a1 - a0) > Math.PI ? 1 : 0;
      const x0 = cx + R * Math.cos(a0), y0 = cy + R * Math.sin(a0), x1 = cx + R * Math.cos(a1), y1 = cy + R * Math.sin(a1);
      paths += `<path d="M${cx} ${cy} L${x0.toFixed(1)} ${y0.toFixed(1)} A${R} ${R} 0 ${big} 1 ${x1.toFixed(1)} ${y1.toFixed(1)} Z" fill="${colOf(i)}"></path>`;
    });
    const legend = labels.map((lb, i) => `<div style="font-size:11px"><span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${colOf(i)};margin-right:5px"></span>${esc(String(lb))} - ${Math.round(vals[i] / total * 100)}%</div>`).join("");
    return title + `<svg viewBox="0 0 180 180">${paths}</svg>${legend}`;
  }
  const n = labels.length, W = 320, H = 190, padL = 40, padR = 12, padB = 26, padT = 10;
  const plotW = W - padL - padR, plotH = H - padB - padT, baseY = padT + plotH;
  let max = 0; for (const s of series) max = Math.max(max, ...(s.values || []).map((v) => +v || 0)); max = max || 1;
  const yOf = (v) => baseY - (v / max) * plotH, slotW = plotW / (n || 1);
  const axis = `<line x1="${padL}" y1="${baseY}" x2="${W - padR}" y2="${baseY}" stroke="#333a46"></line>`;
  const ymax = `<text x="${padL - 4}" y="${padT + 8}" text-anchor="end" font-size="8" fill="#9aa4b2">${fmtNum(max)}</text>`;
  const xlab = labels.map((lb, i) => `<text x="${(padL + i * slotW + slotW / 2).toFixed(1)}" y="${baseY + 12}" text-anchor="middle" font-size="9" fill="#9aa4b2">${esc(String(lb).slice(0, 8))}</text>`).join("");
  let marks = "";
  if (c.type === "line") {
    marks = series.map((s, si) => {
      const pts = (s.values || []).map((v, i) => [padL + (n <= 1 ? plotW / 2 : i * plotW / (n - 1)), yOf(+v || 0)]);
      const path = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
      const dots = pts.map((p) => `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="2.6" fill="${colOf(si)}"></circle>`).join("");
      return `<path d="${path}" fill="none" stroke="${colOf(si)}" stroke-width="2"></path>${dots}`;
    }).join("");
  } else {
    const groupW = slotW * 0.8, bw = Math.max(3, groupW / series.length);
    marks = labels.map((lb, i) => series.map((s, si) => {
      const v = +s.values[i] || 0, h = (v / max) * plotH, x = padL + i * slotW + (slotW - groupW) / 2 + si * bw, y = baseY - h;
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="${colOf(si)}"></rect>`;
    }).join("")).join("");
  }
  return title + `<svg viewBox="0 0 ${W} ${H}">${axis}${ymax}${marks}${xlab}</svg>`;
}

// Split one answer's lines into chat text + the drawer's picture / chart / links / related topics.
function parseAnswer(lines) {
  const main = [], pics = [], charts = [], links = [], related = [], similar = []; let head = "";
  for (const [text, style] of (lines || [])) {
    if (text.startsWith("Picture: ")) { pics.push(text.slice(9).replace(/^\/api\/picture\//, "").replace(/^\//, "")); continue; }
    if (text.startsWith("Chart: ")) { try { charts.push(JSON.parse(text.slice(7))); } catch { /* ignore */ } continue; }
    if (text.startsWith("Read more: ")) { links.push(text.slice(11)); continue; }
    if (/^Related to /.test(text)) { related.push(text); continue; }
    if (/^Similar:\s/.test(text)) { text.replace(/^Similar:\s*/, "").replace(/\.\s*$/, "").split(/,\s*/).forEach((x) => { x = x.trim(); if (x) similar.push(x); }); continue; }
    if (style === "head" && !head) head = text.replace(/[:\s]+$/, "");
    main.push([text.replace(/^Brain: /, ""), style]);
  }
  const prose = main.filter(([t, s]) => s !== "dim" && s !== "head").map(([t]) => t).join(" ").replace(/\s+/g, " ").trim();
  const has = pics.length > 0 || charts.length > 0 || related.length > 0 || similar.length > 0
    || (prose && !/^(I don.t know|Sorry|Please ask|I know the word)/i.test(prose));
  return { main, pics, charts, links, related, similar, head, prose, has };
}

function Answer({ m }) {
  const lines = (m.lines || []).filter(
    ([t]) => t && !t.startsWith("Picture: ") && !t.startsWith("Read more: ") && !t.startsWith("Chart: ")
      && !/^Related to /.test(t) && !/^Similar:\s/.test(t)
  );
  const isTbl = (t) => / \| /.test(t) || /-\+-/.test(t);
  const blocks = []; let buf = [];
  const flush = () => { if (buf.length) { blocks.push({ type: "pre", text: buf.join("\n") }); buf = []; } };
  for (const [t, s] of lines) {
    const txt = t.replace(/^Brain: /, "");
    if (isTbl(txt)) buf.push(txt.replace(/^\s{2}/, ""));
    else { flush(); blocks.push({ type: "line", text: txt, s }); }
  }
  flush();
  return (
    <div className="cx-msg cx-bot">
      {blocks.map((b, i) =>
        b.type === "pre"
          ? <pre key={i} className="cx-table">{b.text}</pre>
          : <div key={i} className={`cx-line cx-${b.s || "a"}`}>{b.text}</div>
      )}
    </div>
  );
}

// The details drawer content for one answer: picture(s), chart(s), short + long summary, links, chips.
function Details({ d, admin, cfg, onChip, onRestart }) {
  if (!d || !d.has) {
    return (
      <div className="cx-pad">
        <div className="cx-card"><h3>Details</h3>
          <p className="cx-note">Ask a question — its picture, graph and summary appear here.</p></div>
      </div>
    );
  }
  const sentences = (d.prose || "").split(/(?<=[.!?])\s+/).filter(Boolean);
  const chipsFrom = [];
  if (d.similar.length) chipsFrom.push(["Similar topics", d.similar]);
  for (const rel of d.related) {
    const m = rel.match(/^Related to (.+?): (.+?)\./);
    if (m) chipsFrom.push(["Related to " + m[1], m[2].split(", ")]);
  }
  return (
    <div className="cx-pad">
      {d.pics.map((name, i) => (
        <img key={i} className="cx-pic" src={gptPictureUrl(name)} alt=""
             onError={(e) => { e.currentTarget.style.display = "none"; }} />
      ))}
      {d.charts.map((c, i) => <div key={"c" + i} className="cx-chart" dangerouslySetInnerHTML={{ __html: chartSVG(c) }} />)}
      {sentences.length > 0 && (
        <div className="cx-card">
          <h3>Short answer</h3><p>{sentences[0]}</p>
          {sentences.length > 1 && <><h3>Summary</h3><p>{sentences.slice(1).join(" ")}</p></>}
        </div>
      )}
      {d.links.length > 0 && (
        <div className="cx-card"><h3>Links</h3>
          {d.links.map((l, i) => <p key={i}><a href={l} target="_blank" rel="noopener noreferrer">{l}</a></p>)}</div>
      )}
      {chipsFrom.map(([title, names], i) => (
        <div key={i} className="cx-card"><h3>{title}</h3>
          <div>{names.map((nm) => <span key={nm} className="cx-chip2" onClick={() => onChip(nm)}>{nm}</span>)}</div></div>
      ))}
      <div style={{ marginTop: 10 }}><button className="cx-btn" onClick={onRestart}>New chat</button></div>
    </div>
  );
}

function ConnBlock({ cfg }) {
  const Row = ({ k, v }) => <div className="cx-row"><span className="cx-k">{k}</span><span className="cx-v">{v}</span></div>;
  return (
    <div className="cx-card">
      <h3>Connection <span className="cx-tag">Super Admin</span></h3>
      <Row k="Status" v={cfg?.enabled ? "Chat is on" : "Chat is off"} />
      <Row k="Access key" v={cfg?.configured ? "Saved on the server" : "Not set"} />
      <Row k="Ask" v={cfg?.ask_url || "—"} />
      <Row k="New chat" v={cfg?.new_url || "—"} />
      <Row k="Refresh" v={cfg?.refresh_url || "—"} />
      <p className="cx-note">Set these and the access key in API Configuration. The key is held on the PIIPS server.</p>
    </div>
  );
}

export default function CortexChat({ variant = "panel", admin = false, onClose }) {
  const [chat, setChat] = useState(() => load(CHAT_KEY, null));
  const [log, setLog] = useState(() => load(LOG_KEY, []));
  const [text, setText] = useState("");
  const [sugg, setSugg] = useState([]);
  const [busy, setBusy] = useState(false);
  const [cfg, setCfg] = useState(null);                         // {enabled, configured, ask_url, new_url, refresh_url}
  const [details, setDetails] = useState(null);                 // the latest answer's drawer content
  const [drawer, setDrawer] = useState(false);                  // right-side details drawer slid in?
  const [hasNew, setHasNew] = useState(false);                  // a fresh answer has details not yet seen
  const end = useRef(null);
  const box = useRef(null);
  const enabled = !!cfg?.enabled;

  useEffect(() => {
    let live = true;
    const pull = () => gptConfig().then((c) => { if (live) setCfg(c); }).catch(() => {});
    pull();
    const t = setInterval(pull, 60000);
    return () => { live = false; clearInterval(t); };
  }, []);

  useEffect(() => {
    try {
      sessionStorage.setItem(CHAT_KEY, JSON.stringify(chat));
      sessionStorage.setItem(LOG_KEY, JSON.stringify(log.slice(-80)));
    } catch { /* ignore */ }
  }, [chat, log]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [log, busy]);
  useEffect(() => { if (!drawer) box.current?.focus(); }, [drawer]);
  useEffect(() => { if (drawer) setHasNew(false); }, [drawer]);   // opening the drawer clears the "new" dot

  const mintChat = async () => {
    try { const r = await newGptChat(); if (r?.session) return r.session; } catch { /* fall back */ }
    return newId();
  };
  useEffect(() => {
    let live = true;
    if (enabled && !chat) mintChat().then((id) => { if (live) setChat(id); });
    return () => { live = false; };
  }, [enabled, chat]);

  const send = async (q) => {
    q = (q ?? text).trim();
    if (!q || busy) return;
    let cid = chat;
    if (!cid) { cid = await mintChat(); setChat(cid); }
    setText("");
    setLog((l) => [...l, { who: "you", text: q }]);
    setBusy(true);
    try {
      const r = await askGpt(q, cid);
      setLog((l) => [...l, { who: "gpt", lines: r.lines, thought: r.thought }]);
      const d = parseAnswer(r.lines || []);
      if (d.has) { setDetails(d); if (!drawer) setHasNew(true); }   // drawer already open? just refresh it
    } catch (e) {
      setLog((l) => [...l, { who: "gpt", lines: [[e.message, "warn"]] }]);
    }
    setBusy(false);
    setTimeout(() => box.current?.focus(), 0);
  };

  const restart = async () => {
    setDrawer(false); setLog([]); setText(""); setDetails(null); setHasNew(false);
    let id;
    try { const r = await refreshGptChat(); id = r?.session; } catch { /* fall back */ }
    setChat(id || (await mintChat()));
  };
  const onChip = (name) => { send("tell me about " + name); };   // keep the drawer open; it refreshes with the new answer

  const ChatView = (
    <div className="cx-body">
      {log.length === 0 && (
        <div className="cx-welcome">
          <div>Ask me about invoices processed in PIIPS, a calculation, or how to do something in PIIPS — I'll guide you step by step.</div>
          <div className="cx-chips">
            {SUGGEST.map((s) => <button key={s} className="cx-chip" onClick={() => send(s)}>{s}</button>)}
          </div>
        </div>
      )}
      {log.map((m, i) => m.who === "you"
        ? <div key={i} className="cx-msg cx-you">{m.text}</div>
        : <Answer key={i} m={m} />)}
      {busy && <div className="cx-msg cx-bot cx-dim">Thinking…</div>}
      <div ref={end} />
    </div>
  );

  const Composer = (
    <div className="cx-foot">
      {sugg.length > 0 && (
        <div className="cx-suggest">
          {sugg.map((s) => (
            <button key={s} className="cx-suggest-item"
                    onMouseDown={(e) => { e.preventDefault(); setText(s); setSugg([]); box.current?.focus(); }}>{s}</button>
          ))}
        </div>
      )}
      <input ref={box} value={text} placeholder="Ask Cortex…" maxLength={2000}
             onChange={(e) => {
               const v = e.target.value;
               setText(v);
               const q = v.trim().toLowerCase();
               setSugg(q.length >= 2 ? COMMON.filter((s) => s.toLowerCase().includes(q) && s.toLowerCase() !== q).slice(0, 6) : []);
             }}
             onKeyDown={(e) => { if (e.key === "Enter") { setSugg([]); send(); } else if (e.key === "Escape") setSugg([]); }} />
      <button className="cx-btn" disabled={busy || !text.trim()} onClick={() => { setSugg([]); send(); }}>Send</button>
    </div>
  );

  // The button that slides the right-side details drawer in / out ("draw in / draw out").
  const DrawerToggle = (
    <button className={"cx-detbtn" + (drawer ? " active" : "")} onClick={() => setDrawer((o) => !o)}
            title={drawer ? "Hide details" : "Show the picture, graph & summary for the last answer"}>
      Details{hasNew && !drawer ? <span className="cx-dot" /> : null}
    </button>
  );

  // Chat stays on the left; the details drawer slides in from the right over it.
  const Stage = (
    <div className="cx-stage">
      <div className="cx-chatcol">
        {ChatView}
        {Composer}
      </div>
      <aside className={"cx-drawer" + (drawer ? " open" : "")} aria-hidden={!drawer}>
        <div className="cx-drawer-head">
          <span>Details</span>
          <button className="cx-head-btn" onClick={() => setDrawer(false)} title="Close details">Close ›</button>
        </div>
        <div className="cx-drawer-body">
          <Details d={details} admin={admin} cfg={cfg} onChip={onChip} onRestart={restart} />
        </div>
      </aside>
    </div>
  );

  if (variant === "page") {
    return (
      <div className="cx-shell cx-page">
        <aside className="cx-rail">
          <div className="cx-brand"><b>Cortex</b></div>
          {DrawerToggle}
          <div style={{ flex: 1 }} />
          <button className="cx-rail-new" onClick={restart}>New chat</button>
        </aside>
        <main className="cx-main">
          {!enabled
            ? <div className="cx-pad"><div className="cx-card"><h3>Cortex chat is off</h3>
                <p className="cx-note">A Super Admin can turn it on in API Configuration (enter the Cortex access key, then switch the chat on).</p></div></div>
            : Stage}
        </main>
      </div>
    );
  }

  return (
    <div className="cx-shell cx-panel">
      <div className="cx-head">
        <span className="cx-title">Cortex</span>
        <div style={{ flex: 1 }} />
        {DrawerToggle}
        <button className="cx-head-btn" onClick={restart} title="Start a new chat">New chat</button>
        <button className="cx-head-btn" onClick={onClose} title="Close">✕</button>
      </div>
      {Stage}
      <div className="cx-copy">© 2026 Precision Group. All rights reserved.</div>
    </div>
  );
}
