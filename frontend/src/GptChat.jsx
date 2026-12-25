import { useState, useRef, useEffect } from "react";
import { askGpt, gptConfig } from "./api";

// PIIPS GPT chat: a round button at the bottom-left of every screen. Questions
// go to the PIIPS server, which asks the separate PIIPS GPT application with
// PIIPS's own key. Each answer carries "How I worked it out" - the steps GPT
// took (its chain of thought). The chat id lives in this browser tab, so the
// conversation (and a step-by-step guide) continues until "New chat".

const CHAT_KEY = "piips_gpt_chat";
const LOG_KEY = "piips_gpt_log";
const newId = () => Math.random().toString(36).slice(2, 12);
const SUGGEST = ["How to use PIIPS", "How do I upload invoices", "What is 15% of 200", "1+1"];

function load(key, fallback) {
  try { const v = sessionStorage.getItem(key); return v ? JSON.parse(v) : fallback; } catch { return fallback; }
}

function Answer({ m }) {
  const [open, setOpen] = useState(false);
  const lines = (m.lines || []).filter(([t]) => t && !t.startsWith("Picture: ") && !t.startsWith("Read more: "));
  return (
    <div className="gpt-msg gpt-bot">
      {lines.map(([t, s], i) => (
        <div key={i} className={`gpt-line gpt-${s || "a"}`}>{t.replace(/^Brain: /, "")}</div>
      ))}
      {m.thought && m.thought.length > 0 && (
        <div className="gpt-thought">
          <button className="gpt-thought-btn" onClick={() => setOpen(!open)}>
            {open ? "▾" : "▸"} How I worked it out
          </button>
          {open && <ol>{m.thought.map((t, i) => <li key={i}>{t}</li>)}</ol>}
        </div>
      )}
    </div>
  );
}

export default function GptChat({ collapsed }) {
  const [open, setOpen] = useState(false);
  const [chat, setChat] = useState(() => load(CHAT_KEY, null) || newId());
  const [log, setLog] = useState(() => load(LOG_KEY, []));
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const end = useRef(null);
  const box = useRef(null);

  // The button shows only when a Super Admin has switched the chat on.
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

  const send = async (q) => {
    q = (q ?? text).trim();
    if (!q || busy) return;
    setText("");
    setLog((l) => [...l, { who: "you", text: q }]);
    setBusy(true);
    try {
      const r = await askGpt(q, chat);
      setLog((l) => [...l, { who: "gpt", lines: r.lines, thought: r.thought }]);
    } catch (e) {
      setLog((l) => [...l, { who: "gpt", lines: [[e.message, "warn"]] }]);
    }
    setBusy(false);
    setTimeout(() => box.current?.focus(), 0);
  };
  const restart = () => { setChat(newId()); setLog([]); setText(""); };

  if (!enabled) return null;
  return (
    <>
      {open && (
        <div className="gpt-panel">
          <div className="gpt-head">
            <span className="gpt-title">PIIPS GPT</span>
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
            <input ref={box} value={text} placeholder="Ask PIIPS GPT…" maxLength={2000}
                   onChange={(e) => setText(e.target.value)}
                   onKeyDown={(e) => { if (e.key === "Enter") send(); }} />
            <button className="btn btn-primary btn-sm" disabled={busy || !text.trim()} onClick={() => send()}>Send</button>
          </div>
          <div className="gpt-copy">© 2026 Precision Group. All rights reserved.</div>
        </div>
      )}
      <button className={`gpt-fab${open ? " open" : ""}`} onClick={() => setOpen(!open)}
              title={open ? "Close PIIPS GPT" : "Ask PIIPS GPT"}>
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
