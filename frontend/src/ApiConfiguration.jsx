import { useEffect, useState } from "react";
import { getApiConfig, saveApiConfig, getConfigHistory, gptConfig, setGptConfig, askGpt } from "./api";
import { Modal } from "./components";

export default function ApiConfiguration({ user }) {
  const [sfApiUrl, setSfApiUrl] = useState("");
  const [message, setMessage] = useState(null);
  const [loading, setLoading] = useState(false);
  const [history, setHistory] = useState(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [gptOn, setGptOn] = useState(false);
  const [gptReady, setGptReady] = useState(false);
  const [gptSaving, setGptSaving] = useState(false);
  const [gptAskUrl, setGptAskUrl] = useState("");
  const [gptNewUrl, setGptNewUrl] = useState("");
  const [gptRefreshUrl, setGptRefreshUrl] = useState("");
  const [gptKey, setGptKey] = useState("");
  const [testMsg, setTestMsg] = useState(null);

  const isSuperAdmin = ["super admin", "developer"].includes((user?.user_type || "").toLowerCase());

  const applyGptCfg = (c) => {
    setGptOn(!!c.enabled); setGptReady(!!c.configured);
    setGptAskUrl(c.ask_url || ""); setGptNewUrl(c.new_url || ""); setGptRefreshUrl(c.refresh_url || "");
  };

  useEffect(() => {
    getApiConfig()
      .then((c) => setSfApiUrl(c.sf_api_url || ""))
      .catch((e) => setMessage({ ok: false, text: e.message }));
    gptConfig().then(applyGptCfg).catch(() => {});
  }, []);

  // Save the three Cortex API addresses + access key (key kept if left blank), then refresh state.
  const saveGpt = async () => {
    setGptSaving(true); setMessage(null); setTestMsg(null);
    try {
      const c = await setGptConfig({
        ask_url: gptAskUrl.trim(), new_url: gptNewUrl.trim(), refresh_url: gptRefreshUrl.trim(),
        key: gptKey.trim() || undefined, user_id: user?.user_id,
      });
      // Re-read the saved config from the GET (the authoritative source the initial load uses) rather than
      // trusting the POST reply - an older backend whose save response omits the URLs would otherwise blank
      // the three address boxes right after a successful save.
      let fresh = c;
      try { fresh = await gptConfig(); } catch { /* keep the POST reply */ }
      applyGptCfg(fresh); setGptKey("");
      setMessage({ ok: true, text: "Cortex connection saved." });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setGptSaving(false);
    }
  };

  // Ask Cortex a tiny question through the PIIPS server to prove the key works.
  const testGpt = async () => {
    setTestMsg({ ok: true, text: "Testing…" });
    try {
      await askGpt("hello", "connection-test");
      setTestMsg({ ok: true, text: "Cortex answered. The connection works." });
    } catch (e) {
      setTestMsg({ ok: false, text: `No reply from Cortex: ${e.message}` });
    }
  };

  const toggleGpt = async () => {
    setGptSaving(true); setMessage(null);
    try {
      const c = await setGptConfig({ enabled: !gptOn, user_id: user?.user_id });
      setGptOn(!!c.enabled);
      setMessage({ ok: true, text: `Cortex chat ${c.enabled ? "turned on" : "turned off"}.` });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setGptSaving(false);
    }
  };

  const onSave = async () => {
    setLoading(true); setMessage(null);
    try {
      await saveApiConfig(sfApiUrl.trim(), user?.user_id);
      setMessage({ ok: true, text: "API configuration saved." });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setLoading(false);
    }
  };

  const openHistory = async () => {
    setHistoryLoading(true);
    try {
      const r = await getConfigHistory("API_CONFIG_CHANGED", user?.user_id);
      setHistory(r.events || []);
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setHistoryLoading(false);
    }
  };

  return (
    <div className="page">
      <div className="card">
        <div className="card-title-row">
          <h3>API configuration</h3>
          <div style={{ flex: 1 }} />
          {isSuperAdmin && (
            <button className="btn btn-subtle btn-sm" disabled={historyLoading} onClick={openHistory}>
              {historyLoading ? "Loading…" : "History"}
            </button>
          )}
        </div>

        <div className="field">
          <label className="label">Service First API URL</label>
          <div className="hint">
            Base URL of the Service First / NAV backend used to fetch reservation
            (spare-purchase) and HSN details, e.g. <code>http://10.0.1.10:8080</code>.
            Leave blank to skip the lookup (invoices process without reservation).
          </div>
          <div className="path-field">
            <span className="ico">🔗</span>
            <input value={sfApiUrl} onChange={(e) => setSfApiUrl(e.target.value)}
                   placeholder="http://sfuat.precisionit.co.in/sft" />
          </div>
        </div>

        <button className="btn btn-primary" onClick={onSave} disabled={loading}>
          {loading ? "Saving…" : "Save"}
        </button>

        {isSuperAdmin && (
          <div style={{ marginTop: 22, paddingTop: 18, borderTop: "1px solid var(--border)" }}>
            <label className="label">Cortex integration (the help chat)</label>
            <div className="hint">
              This connects PIIPS to Cortex — the round chat button at the bottom-left of every screen, where any
              user can ask about invoices processed in PIIPS, do a calculation, or ask how to use PIIPS. Paste the
              Cortex access key your Cortex licence email gives you, save it, test the connection, then turn the chat
              on. Without a valid key the chat will not answer. Turn it off to hide the button for everyone.
            </div>
            <div className="hint" style={{ marginBottom: 10 }}>
              These are the <b>Cortex server</b> addresses PIIPS forwards to — the Cortex brain (default
              <code>127.0.0.1:8770</code>). Do not point them at PIIPS itself (<code>localhost:5000</code>), or
              the request loops back and fails.
            </div>
            <div className="field">
              <label className="label">Ask API</label>
              <div className="hint">Where PIIPS sends each question, with the access key. e.g. <code>http://127.0.0.1:8770/api/gpt/ask</code></div>
              <div className="path-field">
                <span className="ico">🔗</span>
                <input value={gptAskUrl} onChange={(e) => setGptAskUrl(e.target.value)}
                       placeholder="http://127.0.0.1:8770/api/gpt/ask" />
              </div>
            </div>
            <div className="field">
              <label className="label">New-chat API</label>
              <div className="hint">Called when a user opens the chat, to get a fresh chat id for that user. e.g. <code>http://127.0.0.1:8770/api/gpt/new</code></div>
              <div className="path-field">
                <span className="ico">🔗</span>
                <input value={gptNewUrl} onChange={(e) => setGptNewUrl(e.target.value)}
                       placeholder="http://127.0.0.1:8770/api/gpt/new" />
              </div>
            </div>
            <div className="field">
              <label className="label">Refresh API</label>
              <div className="hint">Called when a user clicks “New chat”, to replace their chat id (the old one expires). e.g. <code>http://127.0.0.1:8770/api/gpt/refresh</code></div>
              <div className="path-field">
                <span className="ico">🔗</span>
                <input value={gptRefreshUrl} onChange={(e) => setGptRefreshUrl(e.target.value)}
                       placeholder="http://127.0.0.1:8770/api/gpt/refresh" />
              </div>
            </div>
            <div className="field">
              <label className="label">Cortex access key</label>
              <div className="hint">The access key from your Cortex licence email. It stays on this server and is never shown to users. Leave blank to keep the saved key.</div>
              <div className="path-field">
                <span className="ico">🔑</span>
                <input type="password" value={gptKey} onChange={(e) => setGptKey(e.target.value)}
                       placeholder={gptReady ? "•••••••• (saved)" : "paste the access key"} autoComplete="new-password" />
              </div>
            </div>
            <button className="btn btn-primary" onClick={saveGpt} disabled={gptSaving}>
              {gptSaving ? "Saving…" : "Save connection"}
            </button>
            <button className="btn" style={{ marginLeft: 8 }} onClick={testGpt} disabled={gptSaving || !gptReady}>
              Test connection
            </button>
            <button className={`btn ${gptOn ? "btn-danger" : "btn-primary"}`} style={{ marginLeft: 8 }} onClick={toggleGpt}
                    disabled={gptSaving || (!gptOn && !gptReady)}>
              {gptSaving ? "Saving…" : gptOn ? "Turn chat off" : "Turn chat on"}
            </button>
            <span style={{ marginLeft: 10 }} className="hint">
              {gptReady ? "Key saved." : "Not set up yet."} Chat is currently <b>{gptOn ? "on" : "off"}</b>.
            </span>
            {testMsg && (
              <div className={`alert ${testMsg.ok ? "alert-success" : "alert-danger"}`} style={{ marginTop: 10 }}>
                {testMsg.text}
              </div>
            )}
          </div>
        )}

        {message && (
          <div className={`alert ${message.ok ? "alert-success" : "alert-danger"}`}>
            {message.text}
          </div>
        )}
      </div>

      {history && (
        <Modal title="API Configuration History" onClose={() => setHistory(null)} width={640}>
          {history.length === 0 ? (
            <div className="empty">No changes recorded yet.</div>
          ) : (
            <div className="timeline">
              {history.map((ev) => (
                <div key={ev.Id} className="timeline-item">
                  <div className="timeline-dot" />
                  <div className="timeline-content">
                    <div className="timeline-header">
                      <span className="timeline-action">{ev.Action}</span>
                      <span className="timeline-time">{ev.EventDatetime}</span>
                    </div>
                    <div className="timeline-who">{ev.UserName || "Unknown"}</div>
                    {ev.Detail && <div className="timeline-detail">{ev.Detail}</div>}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
