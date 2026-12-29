import { useState, useRef, useEffect } from "react";
import { askGpt, gptConfig, newGptChat, refreshGptChat } from "./api";

// Cortex chat: a round button at the bottom-left of every screen. Questions go
// to the PIIPS server, which asks the separate Cortex application with PIIPS's
// own access key. The key is held on the server and never reaches the browser,
// so the chat works only when a Super Admin has entered the Cortex access key
// and switched the chat on. Each answer carries "How I worked it out" - the
// steps Cortex took. The chat id lives in this browser tab, so the conversation
// (and a step-by-step guide) continues until "New chat".

const CHAT_KEY = "piips_gpt_chat";
const LOG_KEY = "piips_gpt_log";
const newId = () => Math.random().toString(36).slice(2, 12);
const SUGGEST = ["How to use PIIPS", "How do I upload invoices", "What is 15% of 200", "1+1"];
// common questions used for type-ahead as the user types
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
  // group aligned table lines (they contain " | " or a "-+-" rule) into one monospace block, like the Cortex app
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
    <div className="gpt-msg gpt-bot">
      {blocks.map((b, i) =>
        b.type === "pre"
          ? <pre key={i} className="gpt-table">{b.text}</pre>
          : <div key={i} className={`gpt-line gpt-${b.s || "a"}`}>{b.text}</div>
      )}
    </div>
  );
}

export default function GptChat({ collapsed }) {
  const [open, setOpen] = useState(false);
  const [chat, setChat] = useState(() => load(CHAT_KEY, null));   // null until Cortex mints one
  const [log, setLog] = useState(() => load(LOG_KEY, []));
  const [text, setText] = useState("");
  const [sugg, setSugg] = useState([]);
  const [busy, setBusy] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const end = useRef(null);
  const box = useRef(null);

  // The button shows only when a Super Admin has entered the Cortex access key
  // and switched the chat on. (Without the key the server refuses to answer.)
  useEffect(() => {
    let live = true;
    gptConfig().then((c) => { if (live) setEnabled(!!c.enabled); }).catch(() => {});
    const t = setInterval(() => gptConfig().then((c) => setEnabled(!!c.enabled)).catch(() => {}), 60000);
    return () => { live = false; clearInterval(t); };
  }, []);

  useEffect(() => {
    try { sessionStorage.setItem(CHAT_KEY, JSON.stringify(chat)); sessionStorage.setItem(LOG_KEY, JSON.stringify(log.slice(-80))); }
    catch { /* ignore */ }
  }, [chat, log]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [log, open, busy]);
  useEffect(() => { if (open) box.current?.focus(); }, [open]);

  // Cortex mints the chat id for this user (one live chat per user, even on the same access key).
  // Fall back to a local id only if Cortex can't be reached, so the chat still opens.
  const mintChat = async () => {
    try { const r = await newGptChat(); if (r?.session) return r.session; } catch { /* fall back */ }
    return newId();
  };
  useEffect(() => {
    let live = true;
    if (open && enabled && !chat) mintChat().then((id) => { if (live) setChat(id); });
    return () => { live = false; };
  }, [open, enabled, chat]);

  const send = async (q) => {
    q = (q ?? text).trim();
    if (!q || busy) return;
    let cid = chat;
    if (!cid) { cid = await mintChat(); setChat(cid); }     // make sure we have a Cortex-minted id first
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
  // "New chat": ask Cortex (via the refresh API) to replace this user's chat id; the old one expires.
  const restart = async () => {
    setLog([]); setText("");
    let id;
    try { const r = await refreshGptChat(); id = r?.session; } catch { /* fall back */ }
    setChat(id || (await mintChat()));
  };

  if (!enabled) return null;
  return (
    <>
      {open && (
        <div className="gpt-panel">
          <div className="gpt-head">
            <span className="gpt-title">Cortex</span>
            <div style={{ flex: 1 }} />
            <button className="gpt-head-btn" onClick={restart} title="Start a new chat">New chat</button>
            <button className="gpt-head-btn" onClick={() => setOpen(false)} title="Close">✕</button>
          </div>
          <div className="gpt-body">
            {log.length === 0 && (
              <div className="gpt-welcome">
                <div>Ask me about invoices processed in PIIPS, a calculation, or how to do something in PIIPS - I'll guide you step by step.</div>
                <div className="gpt-chips">
                  {SUGGEST.map((s) => <button key={s} className="gpt-chip" onClick={() => send(s)}>{s}</button>)}
                </div>
              </div>
            )}
            {log.map((m, i) => m.who === "you"
              ? <div key={i} className="gpt-msg gpt-you">{m.text}</div>
              : <Answer key={i} m={m} />)}
            {busy && <div className="gpt-msg gpt-bot gpt-dim">Thinking…</div>}
            <div ref={end} />
          </div>
          <div className="gpt-foot">
            {sugg.length > 0 && (
              <div className="gpt-suggest">
                {sugg.map((s) => (
                  <button key={s} className="gpt-suggest-item"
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
            <button className="btn btn-primary btn-sm" disabled={busy || !text.trim()} onClick={() => { setSugg([]); send(); }}>Send</button>
          </div>
          <div className="gpt-copy">© 2026 Precision Group. All rights reserved.</div>
        </div>
      )}
      <button className={`gpt-fab${open ? " open" : ""}`} onClick={() => setOpen(!open)}
              title={open ? "Close Cortex" : "Ask Cortex"}>
        {open ? "✕" : (
          /* help-desk support agent with headset */
          <svg viewBox="0 0 24 24" width="27" height="27" fill="none" stroke="currentColor" strokeWidth="1.8"
               strokeLinecap="round" strokeLinejoin="round">
            <path d="M4 13v-1a8 8 0 0 1 16 0v1"/>
            <path d="M20 14.5a2 2 0 0 1-2 2h-1v-4h1a2 2 0 0 1 2 2z"/>
            <path d="M4 14.5a2 2 0 0 0 2 2h1v-4H6a2 2 0 0 0-2 2z"/>
            <path d="M20 16.5v.5a3 3 0 0 1-3 3h-3"/>
            <circle cx="12" cy="21" r="1.1"/></svg>
        )}
      </button>
    </>
  );
}
