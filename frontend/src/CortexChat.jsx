import { useState, useRef, useEffect } from "react";
import { askGpt, gptConfig, newGptChat, refreshGptChat } from "./api";

// Shared Cortex chat core, styled after the Cortex download bundle's index.html
// (dark app shell with a Chat screen and a Details screen). It is used two ways:
//   variant="panel"  -> inside the round pop-up button at the bottom of every screen
//   variant="page"   -> the full-page "Cortex" menu screen (left rail + main area)
// Both talk to the PIIPS server, which forwards each question to Cortex with the
// access key configured in API Configuration (the key never reaches the browser).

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

function Answer({ m }) {
  const lines = (m.lines || []).filter(
    ([t]) => t && !t.startsWith("Picture: ") && !t.startsWith("Read more: ") && !t.startsWith("Chart: ")
  );
  const isTbl = (t) => / \| /.test(t) || /-\+-/.test(t);
  const blocks = [];
  let buf = [];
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

export default function CortexChat({ variant = "panel", admin = false, onClose }) {
  const [view, setView] = useState("chat");                     // "chat" | "details"
  const [chat, setChat] = useState(() => load(CHAT_KEY, null));
  const [log, setLog] = useState(() => load(LOG_KEY, []));
  const [text, setText] = useState("");
  const [sugg, setSugg] = useState([]);
  const [busy, setBusy] = useState(false);
  const [cfg, setCfg] = useState(null);                         // {enabled, configured, ask_url, new_url, refresh_url}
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
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [log, busy, view]);
  useEffect(() => { if (view === "chat") box.current?.focus(); }, [view]);

  // Cortex mints the chat id for this user (one live chat per user). Fall back to a
  // local id only if Cortex can't be reached, so the chat still opens.
  const mintChat = async () => {
    try { const r = await newGptChat(); if (r?.session) return r.session; } catch { /* fall back */ }
    return newId();
  };
  useEffect(() => {
    let live = true;
    if (enabled && !chat && view === "chat") mintChat().then((id) => { if (live) setChat(id); });
    return () => { live = false; };
  }, [enabled, chat, view]);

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
    } catch (e) {
      setLog((l) => [...l, { who: "gpt", lines: [[e.message, "warn"]] }]);
    }
    setBusy(false);
    setTimeout(() => box.current?.focus(), 0);
  };

  // "New chat": ask Cortex (refresh API) to replace this user's chat id; the old one expires.
  const restart = async () => {
    setView("chat"); setLog([]); setText("");
    let id;
    try { const r = await refreshGptChat(); id = r?.session; } catch { /* fall back */ }
    setChat(id || (await mintChat()));
  };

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

  const Row = ({ k, v }) => (
    <div className="cx-row"><span className="cx-k">{k}</span><span className="cx-v">{v}</span></div>
  );
  const DetailsView = (
    <div className="cx-pad">
      <div className="cx-card">
        <h3>Connection</h3>
        <Row k="Status" v={enabled ? "Connected to Cortex — chat is on" : "Cortex chat is off"} />
        <Row k="Access key" v={cfg?.configured ? "Saved on the server" : "Not set"} />
        <div style={{ marginTop: 12 }}>
          <button className="cx-btn" onClick={restart}>New chat</button>
        </div>
      </div>
      {admin && (
        <div className="cx-card">
          <h3>API endpoints <span className="cx-tag">Super Admin</span></h3>
          <Row k="Ask" v={cfg?.ask_url || "—"} />
          <Row k="New chat" v={cfg?.new_url || "—"} />
          <Row k="Refresh" v={cfg?.refresh_url || "—"} />
          <p className="cx-note">Set these and the access key in API Configuration. The key is held on the
            PIIPS server and never shown here.</p>
        </div>
      )}
    </div>
  );

  const Composer = view === "chat" && (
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

  const Tabs = (
    <div className="cx-tabs">
      <button className={view === "chat" ? "active" : ""} onClick={() => setView("chat")}>Chat</button>
      <button className={view === "details" ? "active" : ""} onClick={() => setView("details")}>Details</button>
    </div>
  );

  if (variant === "page") {
    return (
      <div className="cx-shell cx-page">
        <aside className="cx-rail">
          <div className="cx-brand"><b>Cortex</b></div>
          {Tabs}
          <div style={{ flex: 1 }} />
          <button className="cx-rail-new" onClick={restart}>New chat</button>
        </aside>
        <main className="cx-main">
          {!enabled && view === "chat"
            ? <div className="cx-pad"><div className="cx-card"><h3>Cortex chat is off</h3>
                <p className="cx-note">A Super Admin can turn it on in API Configuration (enter the Cortex access key, then switch the chat on).</p></div></div>
            : (view === "chat" ? <>{ChatView}{Composer}</> : DetailsView)}
        </main>
      </div>
    );
  }

  // panel (pop-up) variant
  return (
    <div className="cx-shell cx-panel">
      <div className="cx-head">
        <span className="cx-title">Cortex</span>
        {Tabs}
        <div style={{ flex: 1 }} />
        <button className="cx-head-btn" onClick={restart} title="Start a new chat">New chat</button>
        <button className="cx-head-btn" onClick={onClose} title="Close">✕</button>
      </div>
      {view === "chat" ? <>{ChatView}{Composer}</> : DetailsView}
      <div className="cx-copy">© 2026 Precision Group. All rights reserved.</div>
    </div>
  );
}
