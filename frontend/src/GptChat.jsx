import { useState, useEffect } from "react";
import { gptConfig } from "./api";
import CortexChat from "./CortexChat";

// The round "Ask Cortex" button at the bottom of every screen, and the pop-up it
// opens. The pop-up's contents (Chat + Details, styled after the Cortex bundle's
// index.html) live in the shared CortexChat core, which the full-page Cortex menu
// screen reuses too. The button shows only when a Super Admin has entered the
// Cortex access key and switched the chat on.
export default function GptChat({ admin = false }) {
  const [open, setOpen] = useState(false);
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    let live = true;
    gptConfig().then((c) => { if (live) setEnabled(!!c.enabled); }).catch(() => {});
    const t = setInterval(() => gptConfig().then((c) => setEnabled(!!c.enabled)).catch(() => {}), 60000);
    return () => { live = false; clearInterval(t); };
  }, []);

  if (!enabled) return null;
  return (
    <>
      {open && <CortexChat variant="panel" admin={admin} onClose={() => setOpen(false)} />}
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
