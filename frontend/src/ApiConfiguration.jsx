import { useEffect, useState } from "react";
import { getApiConfig, saveApiConfig, getConfigHistory, gptConfig, setGptConfig } from "./api";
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
  const [gptUrl, setGptUrl] = useState("");
  const [gptKey, setGptKey] = useState("");

  const isSuperAdmin = ["super admin", "developer"].includes((user?.user_type || "").toLowerCase());

  useEffect(() => {
    getApiConfig()
      .then((c) => setSfApiUrl(c.sf_api_url || ""))
      .catch((e) => setMessage({ ok: false, text: e.message }));
    gptConfig().then((c) => { setGptOn(!!c.enabled); setGptReady(!!c.configured); setGptUrl(c.url || ""); }).catch(() => {});
  }, []);

  // Save the GPT address + key (key kept if left blank), then refresh the on/ready state.
  const saveGpt = async () => {
    setGptSaving(true); setMessage(null);
    try {
      const c = await setGptConfig({ url: gptUrl.trim(), key: gptKey.trim() || undefined, user_id: user?.user_id });
      setGptReady(!!c.configured); setGptOn(!!c.enabled); setGptUrl(c.url || ""); setGptKey("");
      setMessage({ ok: true, text: "PIIPS GPT connection saved." });
    } catch (e) {
      setMessage({ ok: false, text: e.message });
    } finally {
      setGptSaving(false);
    }
  };

  const toggleGpt = async () => {
    setGptSaving(true); setMessage(null);
    try {
      const c = await setGptConfig({ enabled: !gptOn, user_id: user?.user_id });
      setGptOn(!!c.enabled);
      setMessage({ ok: true, text: `PIIPS GPT chat ${c.enabled ? "enabled" : "disabled"}.` });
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
            <label className="label">PIIPS GPT chat</label>
            <div className="hint">
              The round chat button at the bottom-right of every screen, where any user can ask about invoices
              processed in PIIPS, calculations, or how to use PIIPS. Set the PIIPS GPT address and key below, then
              enable it. Turn it off to hide the button for everyone.
            </div>
            <div className="field">
              <label className="label">PIIPS GPT API URL</label>
              <div className="path-field">
                <span className="ico">🔗</span>
                <input value={gptUrl} onChange={(e) => setGptUrl(e.target.value)}
                       placeholder="http://127.0.0.1:8770" />
              </div>
            </div>
            <div className="field">
              <label className="label">PIIPS GPT access key</label>
              <div className="hint">PIIPS's own key for PIIPS GPT (from PIIPS GPT's company_keys.json). Leave blank to keep the saved key.</div>
              <div className="path-field">
                <span className="ico">🔑</span>
                <input type="password" value={gptKey} onChange={(e) => setGptKey(e.target.value)}
                       placeholder={gptReady ? "•••••••• (saved)" : "paste the key"} autoComplete="new-password" />
              </div>
            </div>
            <button className="btn btn-primary" onClick={saveGpt} disabled={gptSaving}>
              {gptSaving ? "Saving…" : "Save connection"}
            </button>
            <button className={`btn ${gptOn ? "btn-danger" : "btn-primary"}`} style={{ marginLeft: 8 }} onClick={toggleGpt}
                    disabled={gptSaving || (!gptOn && !gptReady)}>
              {gptSaving ? "Saving…" : gptOn ? "Disable chat" : "Enable chat"}
            </button>
            <span style={{ marginLeft: 10 }} className="hint">
              {gptReady ? "Connection set." : "Not set up yet."} Currently <b>{gptOn ? "enabled" : "disabled"}</b>.
            </span>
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
